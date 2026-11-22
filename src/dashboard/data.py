"""Read-only views over the checkpointer, memory and ``outputs/`` for the dashboard pages.

Every value shown comes from a day's state or its provenance; nothing here computes a number that the
page displays. Archive text stays untrusted: templates autoescape it and links keep only http(s) URLs.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

from src import hitl, memory
from src.brief.render import output_dir
from src.graph import pending, threads
from src.provenance import load_suppliers

TIERS = ("low", "elevated", "high", "critical")


def safe_url(url: str | None) -> str | None:
    """Only http(s) links reach the page (an archive URL could be ``javascript:``)."""
    return url if url and urlparse(url).scheme in ("http", "https") else None


def _states(graph) -> list[tuple[str, dict, bool]]:
    """``(thread_id, values, paused)`` for every thread in the checkpointer."""
    out = []
    for thread in threads(graph):
        snapshot = graph.get_state({"configurable": {"thread_id": thread}})
        if snapshot.values:
            out.append((thread, dict(snapshot.values), bool(snapshot.next)))
    return out


def _daily(graph) -> list[tuple[str, dict, bool]]:
    return [s for s in _states(graph) if s[1].get("mode") != "qa"]


# --------------------------------------------------------------------------- queue


def queue(graph) -> dict:
    """Open events (the one each paused day waits on first) and every resolved event, newest first."""
    waiting = {(p["thread_id"], p["event"]["event_id"]): p for p in pending(graph)}
    open_items, resolved = [], []
    for thread, values, _paused in _states(graph):
        for event in values.get("hitl") or []:
            item = {"thread_id": thread, "event": event, "state": values,
                    "waiting": (thread, event["event_id"]) in waiting}  # fmt: skip
            if event["status"] == "open":
                item["error"] = (waiting.get((thread, event["event_id"])) or {}).get("error")
                open_items.append(item)
            else:
                resolved.append(item)
    open_items.sort(key=lambda i: (not i["waiting"], not i["event"]["blocking"], i["event"]["as_of"]))
    resolved.sort(key=lambda i: (i["event"]["resolution"] or {}).get("at") or "", reverse=True)
    return {"open": open_items, "resolved": resolved}


def evidence(item: dict) -> dict:
    """What the analyst needs to decide: related events (with citations) and the supplier's claims."""
    event, state = item["event"], item["state"]
    details = event.get("details") or {}
    events = state.get("events") or {}
    ids = {i for i in (event["subject"], details.get("event_id")) if i and str(i).startswith("E-")}
    supplier = event["subject"] if event["subject"] in supplier_ids() else details.get("supplier_id")
    if supplier:
        ids |= set(((state.get("assessments") or {}).get(supplier) or {}).get("driving_events") or [])
    related = [events[i] for i in sorted(ids) if i in events]
    claims = []
    if supplier:
        prefix = f"C-{event['as_of']}-{supplier}-"
        claims = [r for cid, r in sorted((state.get("provenance") or {}).items()) if cid.startswith(prefix)]
    plain = {k: v for k, v in details.items() if isinstance(v, str | int | float | bool) or v is None}
    return {"events": related, "claims": claims, "supplier": supplier, "details": plain,
            "status": state.get("event_status") or {}}  # fmt: skip


def decision_options(event: dict) -> list[dict]:
    help_text = hitl.DECISION_HELP.get(event["condition"], {})
    return [{"value": d, "label": label(d), "help": help_text.get(d, ""), "note": d in hitl.NOTE_REQUIRED}
            for d in event["allowed_decisions"]]  # fmt: skip


def label(decision: str) -> str:
    """Button and option text: ``send_back:risk`` reads "Send back to Risk"."""
    if decision.startswith("send_back:"):
        return f"Send back to {decision.split(':', 1)[1].capitalize()}"
    return decision.capitalize()


# --------------------------------------------------------------------------- runs


def runs(graph) -> list[dict]:
    """Every replay day (memory.list_runs plus days still waiting on a human), newest first."""
    rows = {}
    for row in memory.list_runs():
        rows[(row["run_id"], row["as_of"])] = {**row, "review_iterations": None, "model_version": None,
                                               "loop_guard": False, "brief": None}  # fmt: skip
    for thread, values, paused in _daily(graph):
        key = (values["run_id"], values["as_of"])
        hitl_events = values.get("hitl") or []
        open_count = sum(1 for h in hitl_events if h["status"] == "open")
        preds = values.get("predictions") or {}
        brief = output_dir(*key) / "brief.html"
        rows[key] = {**rows.get(key, {}), "run_id": key[0], "as_of": key[1], "thread_id": thread,
                     "status": "awaiting_human" if paused else values.get("status"), "open_hitl": open_count,
                     "review_iterations": values.get("review_iterations"),
                     "model_version": next((p.get("model_version") for p in preds.values()), None),
                     "loop_guard": any(h["condition"] == "LOOP_GUARD" for h in hitl_events),
                     "brief": brief.is_file()}  # fmt: skip
    return sorted(rows.values(), key=lambda r: (r["as_of"], r["run_id"]), reverse=True)


def run_ids(graph) -> list[str]:
    return sorted({r["run_id"] for r in runs(graph)})


def day_state(graph, run_id: str, as_of: str) -> dict:
    snapshot = graph.get_state({"configurable": {"thread_id": f"{run_id}:{as_of}"}})
    return dict(snapshot.values or {})


# --------------------------------------------------------------------------- suppliers


def claim_for(assessment: dict | None, metric: str) -> str | None:
    """The assessment's claim id for ``metric`` (a carried-forward day keeps yesterday's ids)."""
    return next((c for c in (assessment or {}).get("claim_ids") or [] if c.endswith(f"-{metric}")), None)


def supplier_ids() -> list[str]:
    return [s["supplier_id"] for s in load_suppliers()]


def suppliers() -> list[dict]:
    return load_suppliers()


def latest_assessments(graph, run_id: str) -> tuple[str | None, dict]:
    days = sorted((v for _t, v, _p in _daily(graph) if v["run_id"] == run_id and v.get("assessments")),
                  key=lambda v: v["as_of"])  # fmt: skip
    return (days[-1]["as_of"], days[-1]) if days else (None, {})


def supplier_history(graph, run_id: str, supplier_id: str) -> dict:
    """Day-by-day score, tier and p_late for one supplier, with the claims and events behind each day."""
    days, decisions, pending_events = [], [], []
    for _thread, values, _paused in sorted(_daily(graph), key=lambda s: s[1]["as_of"]):
        if values["run_id"] != run_id:
            continue
        a = (values.get("assessments") or {}).get(supplier_id)
        p = (values.get("predictions") or {}).get(supplier_id)
        prov = values.get("provenance") or {}
        prev_prov = (values.get("previous") or {}).get("provenance") or {}
        if a or p:
            claims = {cid: prov.get(cid) or prev_prov.get(cid) for cid in (a or {}).get("claim_ids") or []}
            if p:
                claims[p["claim_id"]] = prov.get(p["claim_id"])
            events = [(values.get("events") or {}).get(e) for e in (a or {}).get("driving_events") or []]
            days.append({"as_of": values["as_of"], "assessment": a, "prediction": p, "claims": claims,
                         "events": [e for e in events if e], "status": values.get("event_status") or {}})  # fmt: skip
        for event in values.get("hitl") or []:
            details = event.get("details") or {}
            if supplier_id in (event["subject"], details.get("supplier_id")):
                (pending_events if event["status"] == "open" else decisions).append(event)
    return {"days": days, "decisions": decisions, "pending": pending_events}


def chart(points: list[tuple[str, float]], low: float, high: float, width: int = 640, height: int = 120) -> dict:
    """Coordinates for an inline SVG line (layout only; the plotted values come straight from state)."""
    if not points:
        return {"path": "", "dots": [], "width": width, "height": height}
    step = width / max(1, len(points) - 1)
    dots = []
    for i, (day, value) in enumerate(points):
        y = height - (value - low) / ((high - low) or 1) * height
        dots.append({"x": round(i * step, 1), "y": round(y, 1), "day": day, "value": value})
    path = " ".join(f"{'M' if i == 0 else 'L'}{d['x']},{d['y']}" for i, d in enumerate(dots))
    return {"path": path, "dots": dots, "width": width, "height": height}


# --------------------------------------------------------------------------- briefs


def brief_file(run_id: str, as_of: str) -> Path | None:
    path = output_dir(run_id, as_of) / "brief.html"
    base = Path(os.environ.get("RISKRADAR_OUTPUT_DIR") or "outputs").resolve()
    try:
        path.resolve().relative_to(base)
    except ValueError:
        return None
    return path if path.is_file() else None
