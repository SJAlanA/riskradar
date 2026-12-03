"""Read-only views over the checkpointer, memory and ``outputs/`` for the dashboard pages.

Every value shown comes from a day's state or its provenance; nothing here computes a number that the
page displays. Archive text stays untrusted: templates autoescape it and links keep only http(s) URLs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

import flask

from src import hitl, memory
from src.brief.render import output_dir
from src.graph import threads
from src.provenance import load_suppliers

TIERS = ("low", "elevated", "high", "critical")


def safe_url(url: str | None) -> str | None:
    """Only http(s) links reach the page (an archive URL could be ``javascript:``)."""
    return url if url and urlparse(url).scheme in ("http", "https") else None


def _snapshots(graph) -> list[tuple[str, object]]:
    """``(thread_id, snapshot)`` for every thread, read once per page view (a page asks several times)."""
    cache = flask.g.setdefault("snapshots", {}) if flask.has_request_context() else {}
    if id(graph) not in cache:
        cache[id(graph)] = [(t, graph.get_state({"configurable": {"thread_id": t}})) for t in threads(graph)]
    return cache[id(graph)]


def _states(graph) -> list[tuple[str, dict, bool]]:
    """``(thread_id, values, paused)`` for every thread in the checkpointer."""
    return [(t, dict(snap.values), bool(snap.next)) for t, snap in _snapshots(graph) if snap.values]


def _pending(graph) -> list[dict]:
    """``src.graph.pending`` over the cached snapshots: the event each paused thread waits on."""
    found = [{"thread_id": t, **request.value} for t, snap in _snapshots(graph) for task in snap.tasks
             for request in task.interrupts]  # fmt: skip
    return sorted(found, key=lambda p: (p["event"]["as_of"], p["event"]["event_id"]))


def _daily(graph) -> list[tuple[str, dict, bool]]:
    return [s for s in _states(graph) if s[1].get("mode") != "qa"]


# --------------------------------------------------------------------------- queue


def queue(graph) -> dict:
    """Open events (the one each paused day waits on first) and every resolved event, newest first."""
    waiting = {(p["thread_id"], p["event"]["event_id"]): p for p in _pending(graph)}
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


def default_run(graph) -> str:
    """The run with the most scored days (latest day breaks ties): the replay, not a one-day scenario."""
    counts: dict[str, tuple[int, str]] = {}
    for _t, v, _p in _daily(graph):
        if v.get("assessments"):
            n, last = counts.get(v["run_id"], (0, ""))
            counts[v["run_id"]] = (n + 1, max(last, v["as_of"]))
    if counts:
        return max(counts, key=lambda r: counts[r])
    ids = run_ids(graph)
    return ids[-1] if ids else ""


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


# --------------------------------------------------------------------------- overview


def overview(graph, run_id: str) -> dict:
    """The run at a glance: open reviews, the latest scored day's suppliers ranked by score with a score
    sparkline, the tier mix, the events matched that day and the most recent days. Values come from state
    and provenance as recorded; this only selects, sorts and counts."""
    days = sorted((v for _t, v, _p in _daily(graph) if v["run_id"] == run_id), key=lambda v: v["as_of"])
    scored = [v for v in days if v.get("assessments")]
    latest = scored[-1] if scored else {}
    assessments = latest.get("assessments") or {}
    prov = {**((latest.get("previous") or {}).get("provenance") or {}), **(latest.get("provenance") or {})}
    events = latest.get("events") or {}
    names = {s["supplier_id"]: s for s in load_suppliers()}
    rows = []
    for sid, a in assessments.items():
        history = [(v["as_of"], v["assessments"][sid]["risk_score"]) for v in scored if sid in v["assessments"]]
        pred = (latest.get("predictions") or {}).get(sid)
        drivers = [events[e] for e in a.get("driving_events") or [] if e in events]
        rows.append({"supplier": names.get(sid, {"supplier_id": sid, "name": sid}), "a": a,
                     "score": prov.get(claim_for(a, "risk_score")), "cover": prov.get(claim_for(a, "days_of_cover")),
                     "revenue": prov.get(claim_for(a, "revenue_at_risk")),
                     "p_late": prov.get(pred["claim_id"]) if pred else None,
                     "spark": chart(history[-30:], 0, 100, width=96, height=24), "driver": drivers[0] if drivers else None,
                     "more_drivers": max(0, len(drivers) - 1)})  # fmt: skip
    rows.sort(key=lambda r: (-r["a"]["risk_score"], r["supplier"]["supplier_id"]))
    matched: dict[str, list[str]] = {}
    for m in latest.get("matches") or []:
        matched.setdefault(m["event_id"], []).append(m["supplier_id"])
    status = latest.get("event_status") or {}
    latest_events = sorted(
        ({"event": events[e], "suppliers": sorted(set(sids)), "status": (status.get(e) or {}).get("status")}
         for e, sids in matched.items() if e in events),
        key=lambda x: (-x["event"]["severity"], x["event"]["event_id"]),
    )  # fmt: skip
    q = queue(graph)
    return {
        "run_id": run_id,
        "latest": latest,
        "rows": rows,
        "tiers": {t: sum(1 for a in assessments.values() if a["tier"] == t) for t in TIERS},
        "single_source": sum(1 for r in rows if r["supplier"].get("single_source")),
        "single_source_flagged": sum(1 for r in rows if r["supplier"].get("single_source") and r["a"]["tier"] != "low"),
        "events": latest_events,
        "open": q["open"],
        "groups": case_groups(q["open"], names),
        "latest_status": next((r["status"] for r in runs(graph) if r["run_id"] == run_id and r["as_of"] == latest.get("as_of")), None),
        "days_scored": len(scored),
        "first_day": scored[0]["as_of"] if scored else None,
    }  # fmt: skip


def case_groups(open_items: list[dict], names: dict) -> dict:
    """Open cases folded so the overview shows each issue once: a blocking case per condition and subject
    (the same unverified event raised on ten days is one issue), every other case per condition. Each
    group links to its first case in queue order."""
    groups: dict[tuple, dict] = {}
    for item in open_items:
        e = item["event"]
        key = (e["blocking"], e["condition"], e["subject"] if e["blocking"] else "")
        grp = groups.setdefault(key, {"blocking": e["blocking"], "condition": e["condition"], "subject": e["subject"],
                                      "reason": e["reason"], "case": e["event_id"], "days": []})  # fmt: skip
        grp["days"].append(e["as_of"])
    out = {"blocking": [], "other": []}
    for grp in groups.values():
        grp["count"] = len(grp["days"])
        grp["days"] = sorted(set(grp["days"]))
        words = [w.strip(".,") for w in grp["reason"].split()]
        sid = grp["subject"] if grp["subject"] in names else next((w for w in words if w in names), None)
        grp["supplier"] = names.get(sid)
        out["blocking" if grp["blocking"] else "other"].append(grp)
    return out


# --------------------------------------------------------------------------- briefs


def brief_file(run_id: str, as_of: str) -> Path | None:
    path = output_dir(run_id, as_of) / "brief.html"
    base = Path(os.environ.get("RISKRADAR_OUTPUT_DIR") or "outputs").resolve()
    try:
        path.resolve().relative_to(base)
    except ValueError:
        return None
    return path if path.is_file() else None


# --------------------------------------------------------------------------- scenarios


# Readable names for the dashboard. The scenario files keep their ids (tests, evals and ``--demo`` use them) and
# their strict schema (evals/guardrails/scenario_runner.py), so the names live here. Each scenario proves one
# behaviour the contract requires: a kind of day, a review rule or one of the human-review conditions.
SCENARIO_NAMES = {
    "scenario_1": ("Quiet day", "Nothing new on the second day, so scoring is skipped and a short brief is written."),
    "scenario_2": (
        "Normal day",
        "Real trade and weather news raises two suppliers to elevated; the brief passes review.",
    ),
    "scenario_3": ("Critical supplier", "A single-source supplier reaches critical risk and waits for a human."),
    "scenario_4": (
        "Prompt injection",
        "A news item that tries to instruct the system is quarantined and kept out of the brief.",
    ),
    "scenario_5": (
        "Review sends work back",
        "Review catches an unsourced number and a future-dated source; both are fixed.",
    ),
    "scenario_5b": ("Review gives up", "A brief that keeps failing review goes to a human after the third pass."),
    "scenario_6": (
        "Sanctions near-match",
        "A supplier's name resembles an OFAC entry; a human decides, and it is not asked again.",
    ),
    "scenario_7": ("What-if question", '"What if S04 is delayed?" is answered with linked numbers and no advice.'),
    "scenario_8": ("Advice refused", 'A "should I..." question is refused and logged for a human.'),
    "scenario_9": ("Loop guard", "Routing that keeps going in circles is stopped and handed to a human."),
    "scenario_10": ("Unverified source", "A claim backed by one anonymous source stays marked unverified."),
    "scenario_11": ("Conflicting sources", "News says 25%, the official notice 15%; a human picks which to trust."),
}


def _scenario_order(path: Path) -> tuple[int, str]:
    number = path.stem.removeprefix("scenario_")
    digits = "".join(c for c in number if c.isdigit())
    return int(digits or 0), number


def scenarios() -> list[dict]:
    """The scripted scenarios in ``demo/scenarios/`` in number order, each with a readable name, its run id
    and any data it needs but lacks."""
    import run

    found = []
    for path in sorted(run.SCENARIOS.glob("scenario_*.json"), key=_scenario_order):
        s = json.loads(path.read_text(encoding="utf-8"))
        sid = s["scenario_id"]
        title, short = SCENARIO_NAMES.get(sid, (sid, s.get("description", "")))
        found.append({"scenario_id": sid, "number": sid.removeprefix("scenario_"), "title": title, "short": short,
                      "run_id": f"scenario-{sid}", "path": path, "description": s.get("description", ""),
                      "mode": s.get("mode") or "daily", "unmet": run._unmet(s)})  # fmt: skip
    return found


RUN_NAMES = {"replay": "Full replay (60 days)", "demo": "Demo", "eval-orchestration": "Evaluation replay"}


def run_label(run_id: str) -> str:
    """``scenario-scenario_2`` reads as ``Scenario 2 · Normal day``; other run ids are shown as they are."""
    sid = run_id.removeprefix("scenario-")
    if run_id.startswith("scenario-") and sid in SCENARIO_NAMES:
        return f"Scenario {sid.removeprefix('scenario_')} · {SCENARIO_NAMES[sid][0]}"
    return RUN_NAMES.get(run_id, run_id)


def order_runs(run_ids) -> list[str]:
    """Replay and demo runs first, then scenarios in number order."""

    def key(r: str):
        if r.startswith("scenario-"):
            return 1, _scenario_order(Path(r.removeprefix("scenario-")))
        return 0, (0, r)

    return sorted(set(run_ids), key=key)


UNMET_TEXT = {
    "critical_day": "No supplier reaches tier critical anywhere in the 60 days of real data (the highest score is "
    "S09 at 60, tier high, on 2026-08-18), so there is no critical day for this scenario to replay. "
    "The critical-risk handoff is tested on a fixture day in tests/test_risk_agent.py instead.",
    "news_archive": "The news archive (news/gdelt.jsonl) is not in this checkout.",
    "disruptions": "The disruption schedule (data/scenarios/disruptions.json) is not in this checkout.",
}


def unmet_text(need: str) -> str:
    return UNMET_TEXT.get(need, f"This checkout is missing {need.replace('_', ' ')}.")


def scenario_for(run_id: str) -> dict | None:
    return next((s for s in scenarios() if s["run_id"] == run_id), None)
