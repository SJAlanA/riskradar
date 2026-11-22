"""Intelligence agent: archive items -> cited, screened, matched events (contract sections 6, 7, 9, 10).

Owner: Parth. Three graph nodes (wired by Ishitha in ``src/graph.py``):

* ``dispatch(state) -> list[Send]``: one ``Send("intel_one", payload)`` per source.
* ``run_one(payload) -> dict``: loads one source for ``as_of``, scans every item for prompt injection
  **before** anything classifies it (flagged items become quarantined events and a non-blocking
  ``PROMPT_INJECTION``), pre-filters, classifies with citations, screens sanctions, checks weather
  thresholds. Runs in parallel with ``prediction``, so it writes only reducer keys (``events``, ``hitl``,
  ``handoffs``, ``token_log``).
* ``aggregate(state) -> dict``: adds still-active events from memory, decides each event's status and
  whether it counts toward risk, matches events to suppliers, raises ``SANCTIONS_MATCH`` and
  ``DATA_CONFLICT``, registers events in memory. The only writer of ``event_status``, ``matches`` and
  ``new_event_ids``.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TypedDict

from langgraph.types import Send

from src import hitl, memory, messages
from src.data import archive
from src.intel import classifier, matcher, sanctions
from src.intel.keys import names_one_measure
from src.intel.prefilter import item_text, prefilter
from src.provenance import load_config, load_suppliers
from src.security import scan_untrusted_text
from src.state import merge_events

AGENT = "intelligence"
SOURCES = ("news", "federal_register", "sanctions", "weather")
LOOKBACK_DAYS = {"news": 1, "federal_register": 1, "sanctions": 1, "weather": 3}
SIBLING_REPORT_DAYS = 7  # two reports of "the same measure" with different effective dates


class IntelPayload(TypedDict, total=False):
    """Input of one ``intel_one`` task (the ``Send`` argument)."""

    source: str
    run_id: str
    as_of: str
    revision: int
    events: dict
    handoffs: list
    fault_injection: dict
    context_strategy: bool


# --------------------------------------------------------------------------- dispatch


def dispatch(state: dict) -> list[Send]:
    """Fan out one ``intel_one`` task per source; each carries what it needs to serve a re-run from state."""
    base: IntelPayload = {
        "run_id": state.get("run_id", ""),
        "as_of": state["as_of"],
        "revision": int(state.get("revision") or 0),
        "events": dict(state.get("events") or {}),
        "handoffs": messages.send_backs_for(state, AGENT),
        "fault_injection": dict(state.get("fault_injection") or {}),
        "context_strategy": bool(state.get("context_strategy", True)),
    }
    return [Send("intel_one", {**base, "source": source}) for source in SOURCES]


# --------------------------------------------------------------------------- run_one


def _log(usage: dict, payload: IntelPayload) -> dict:
    return memory.log_tokens(
        AGENT, payload["as_of"], usage.get("input_tokens", 0), usage.get("output_tokens", 0),
        bool(usage.get("estimated", True)), bool(payload.get("context_strategy", True)), model=usage.get("model"),
        prompt_version=usage.get("prompt_version"), latency_ms=usage.get("latency_ms"),
        fallback_reason=usage.get("fallback_reason"),
    )  # fmt: skip


def _cited_by(event: dict, source: str) -> bool:
    return any(c.get("kind") == source for c in event.get("citations") or [])


def _rerun_plan(payload: IntelPayload) -> tuple[dict, set[str]] | None:
    """On a re-run: (events of this source served from state, item ids to re-classify); else ``None``."""
    revision = int(payload.get("revision") or 0)
    if revision == 0:
        return None
    send_backs = messages.send_backs_for(payload, AGENT)
    targets = {t for m in send_backs for t in m["payload"].get("targets") or []}
    prior = {eid: e for eid, e in (payload.get("events") or {}).items() if _cited_by(e, payload["source"])}
    redo = {c["ref_id"] for eid, e in prior.items() if eid in targets for c in e.get("citations") or []}
    redo |= {t for t in targets if not t.startswith("E-")}  # item ids named directly
    served = {eid: {**e, "revision": revision} for eid, e in prior.items() if eid not in targets}
    return served, redo


def _quarantine(item: dict, flags: list[str], payload: IntelPayload) -> tuple[dict, dict]:
    event = classifier.quarantined_event(item, flags, payload["as_of"], int(payload.get("revision") or 0))
    raised = hitl.raise_hitl(
        payload, "PROMPT_INJECTION", event["event_id"],
        f"Archive item {item['item_id']} tried to instruct the system ({', '.join(flags)}). It was quarantined "
        "and is never used for scoring.", AGENT, f"injection:{item['item_id']}",
        {"item_id": item["item_id"], "source": item["source"], "url": item.get("url"), "flags": flags,
         "title": item.get("title", "")},
    )  # fmt: skip
    return event, raised


def _text_sources(items: list[dict], payload: IntelPayload, suppliers: list[dict]) -> dict:
    """News / Federal Register: scan, quarantine, pre-filter, second opinion, classify."""
    as_of, revision = payload["as_of"], int(payload.get("revision") or 0)
    events: dict = {}
    out = {"hitl": [], "token_log": [], "evidence": []}
    clean = []
    for item in items:
        if flags := scan_untrusted_text(item_text(item)):
            event, raised = _quarantine(item, flags, payload)
            events = merge_events(events, {event["event_id"]: event})
            out["hitl"] += raised["hitl"]
        else:
            clean.append(item)
    kept, stats = prefilter(clean, suppliers)
    for item in kept:
        flags, usage = classifier.injection_second_opinion(item_text(item), as_of)
        out["token_log"].append(_log(usage, payload))
        if flags:
            event, raised = _quarantine(item, flags, payload)
            events = merge_events(events, {event["event_id"]: event})
            out["hitl"] += raised["hitl"]
            continue
        event, evidence, usage = classifier.classify_item(item, suppliers, as_of, revision)
        out["token_log"].append(_log(usage, payload))
        out["evidence"] += [row for row in evidence if event or not row["kept"]]
        if event:
            events = merge_events(events, {event["event_id"]: event})
    out["events"], out["stats"] = events, {"items": len(items), "quarantined": len(items) - len(clean), **stats}
    return out


def _sanctions(items: list[dict], payload: IntelPayload, suppliers: list[dict]) -> dict:
    as_of, revision = payload["as_of"], int(payload.get("revision") or 0)
    events: dict = {}
    out = {"hitl": [], "token_log": [], "evidence": []}
    entries = []
    for item in (i for i in items if i.get("kind") == "sdn_entry"):
        if flags := scan_untrusted_text(item.get("title", "")):
            event, raised = _quarantine(item, flags, payload)
            events = merge_events(events, {event["event_id"]: event})
            out["hitl"] += raised["hitl"]
        else:
            entries.append(item)
    hits = sanctions.screen(suppliers, entries, as_of, load_config()["sanctions_match"])
    for hit in hits:
        event = classifier.sanctions_event(hit, as_of, revision)
        events = merge_events(events, {event["event_id"]: event})
    out["events"], out["stats"] = events, {"entries": len(entries), "possible_matches": len(hits)}
    return out


def _weather(items: list[dict], payload: IntelPayload, suppliers: list[dict]) -> dict:
    as_of, revision = payload["as_of"], int(payload.get("revision") or 0)
    thresholds = load_config()["weather_thresholds"]
    events: dict = {}
    for sup in suppliers:
        rows = archive.load_weather(sup["supplier_id"], as_of, LOOKBACK_DAYS["weather"])
        if event := classifier.weather_event(sup, rows, items, thresholds, as_of, revision):
            events = merge_events(events, {event["event_id"]: event})
    return {"events": events, "hitl": [], "token_log": [], "evidence": [], "stats": {"rows": len(items)}}


_HANDLERS = {"news": _text_sources, "federal_register": _text_sources, "sanctions": _sanctions, "weather": _weather}


def run_one(payload: IntelPayload) -> dict:
    """Process one source for ``payload["as_of"]``; writes only reducer keys."""
    source = payload["source"]
    if source not in _HANDLERS:
        raise ValueError(f"unknown intelligence source {source!r}")
    suppliers = load_suppliers()
    items = archive.load_items(source, payload["as_of"], LOOKBACK_DAYS[source])
    plan = _rerun_plan(payload)
    served: dict = {}
    if plan is not None:
        served, redo = plan
        items = [i for i in items if i["item_id"] in redo] if source in ("news", "federal_register") else items
    result = _HANDLERS[source](items, payload, suppliers)
    events = merge_events(served, result["events"]) if served else result["events"]
    note = messages.info(
        AGENT, "review", f"{source}: field evidence and counts",
        {"source": source, "as_of": payload["as_of"], "stats": result["stats"], "evidence": result["evidence"],
         "rerun": plan is not None},
    )  # fmt: skip
    return {"events": events, "hitl": result["hitl"], "token_log": result["token_log"], "handoffs": note["handoffs"]}


# --------------------------------------------------------------------------- aggregate


def _decisions(state: dict, *, subject: str | None = None, evidence_key: str | None = None) -> list[str]:
    """Decisions taken on ``subject`` / ``evidence_key``: today's HITL resolutions plus memory."""
    found = [
        h["resolution"]["decision"]
        for h in state.get("hitl") or []
        if h.get("status") == "resolved" and h.get("resolution")
        and (subject is None or h["subject"] == subject) and (evidence_key is None or h["evidence_key"] == evidence_key)
    ]  # fmt: skip
    found += [d.get("decision") for d in memory.lookup_decisions(state.get("run_id", ""), subject=subject,
                                                                  evidence_key=evidence_key)]  # fmt: skip
    return [d for d in found if d]


def _dismissed_by_send_back(state: dict) -> set[str]:
    dismissed = set()
    for msg in messages.send_backs_for(state, AGENT):
        updates = msg["payload"].get("updates") or {}
        for eid, change in updates.items():
            if isinstance(change, dict) and (
                change.get("decision") == "dismiss" or change.get("status") == "dismissed"
            ):
                dismissed.add(eid)
    return dismissed


def _first_report(event: dict) -> str:
    dates = [c["published_at"] for c in event.get("citations") or [] if c.get("published_at")]
    return min(dates) if dates else event.get("as_of", "")


def _conflicts(events: dict) -> dict[str, list[dict]]:
    """event_id -> conflicting fields: the reducer's ``conflicts`` plus effective-date siblings.

    Two reports that disagree on the effective date get different keys (the date is the anchor), so the
    reducer never sees them as one event. Same category, countries and headings, both dated, first
    reported within ``SIBLING_REPORT_DAYS`` of each other, different dates: flagged on both.
    """
    found: dict[str, list[dict]] = {}
    for eid, event in events.items():
        if not names_one_measure(event):
            continue
        for c in event.get("conflicts") or []:
            if c.get("field") in ("rate_pct", "effective_date"):
                found.setdefault(eid, []).append(c)
    dated = [e for e in events.values() if e.get("effective_date") and not e.get("quarantined")]
    for i, a in enumerate(dated):
        for b in dated[i + 1 :]:
            same = a["event_key"].rsplit("|", 1)[0] == b["event_key"].rsplit("|", 1)[0]
            gap = abs((date.fromisoformat(_first_report(a)) - date.fromisoformat(_first_report(b))).days)
            if same and a["effective_date"] != b["effective_date"] and gap <= SIBLING_REPORT_DAYS:
                values = sorted(
                    ({"value": e["effective_date"], "ref_id": c["ref_id"]} for e in (a, b) for c in e["citations"]),
                    key=lambda v: (v["ref_id"], v["value"]),
                )
                for e in (a, b):
                    found.setdefault(e["event_id"], []).append({"field": "effective_date", "values": values})
    return found


def _status(event: dict, as_of: str, dismissed: bool, open_conflicts: list[str]) -> dict:
    if event.get("quarantined"):
        return {"status": "quarantined", "counts_toward_risk": False,
                "reason": f"injection flags: {', '.join(event.get('injection_flags') or [])}"}  # fmt: skip
    if dismissed:
        return {"status": "dismissed", "counts_toward_risk": False, "reason": "dismissed by an analyst decision"}
    if open_conflicts:
        return {"status": "conflict", "counts_toward_risk": False,
                "reason": f"sources disagree on {', '.join(open_conflicts)}; waiting for the analyst"}  # fmt: skip
    if event.get("effective_date") and event["effective_date"] > as_of:
        note = "" if event.get("verified") else " (unverified)"
        return {"status": "upcoming", "counts_toward_risk": False,
                "reason": f"takes effect {event['effective_date']}{note}"}  # fmt: skip
    if not event.get("verified"):
        return {"status": "unverified", "counts_toward_risk": True,
                "reason": "single non-official source; Risk escalates if it drives a high tier"}  # fmt: skip
    return {"status": "in_effect", "counts_toward_risk": True, "reason": "verified and in effect"}


def _future_citation(events: dict, state: dict) -> dict:
    """Fault hook ``intel.future_citation``: one citation dated the day after ``as_of`` (first pass only)."""
    if "intel.future_citation" not in (state.get("fault_injection") or {}) or int(state.get("revision") or 0) != 0:
        return {}
    candidates = sorted(eid for eid, e in events.items() if not e.get("quarantined"))
    if not candidates:
        return {}
    event = events[candidates[0]]
    future = (date.fromisoformat(state["as_of"]) + timedelta(days=1)).isoformat()
    bad = {"kind": event["source"], "ref_id": f"FAULT-future-{state['as_of']}", "url": None,
           "published_at": future, "quote": event.get("title") or "", "field": None}  # fmt: skip
    return {event["event_id"]: {**event, "citations": [*event["citations"], bad]}}


def aggregate(state: dict) -> dict:
    """Statuses, matches and HITL for every event that matters today (see module docstring)."""
    run_id, as_of, revision = state.get("run_id", ""), state["as_of"], int(state.get("revision") or 0)
    cfg, suppliers = load_config(), load_suppliers()
    events = dict(state.get("events") or {})
    restamped = {e["event_id"]: {**e, "revision": revision} for e in memory.active_events(run_id, as_of)
                 if e["event_id"] not in events}  # fmt: skip
    events.update(restamped)

    dismissed = _dismissed_by_send_back(state)
    conflicts = _conflicts(events)
    event_status: dict = {}
    for eid, event in sorted(events.items()):
        is_dismissed = eid in dismissed or "dismiss" in _decisions(state, subject=eid)
        open_fields = sorted(
            {c["field"] for c in conflicts.get(eid, [])
             if "approve" not in _decisions(state, evidence_key=f"conflict:{eid}:{c['field']}")}
        )  # fmt: skip
        event_status[eid] = _status(event, as_of, is_dismissed, open_fields)

    eligible = [events[eid] for eid, s in event_status.items() if s["status"] not in ("quarantined", "dismissed")]
    check = matcher.archive_weather_check(cfg["weather_thresholds"], as_of)
    matches = matcher.match_events(eligible, suppliers, check, cfg["sanctions_match"]["ambiguous"])

    raised: list[dict] = []
    names = {s["supplier_id"]: s["name"] for s in suppliers}
    for m in matches:
        event = events[m["event_id"]]
        if m["basis"] == "sanctions_name":
            cite = next(c for c in event["citations"] if c["kind"] == "sanctions")
            uid = cite["ref_id"].removeprefix("OFAC-SDN-")
            score = round(m["confidence"] * 100, 1)
            probable = score >= cfg["sanctions_match"]["hit"]
            raised += hitl.raise_hitl(
                state, "SANCTIONS_MATCH", m["supplier_id"],
                f"{names[m['supplier_id']]} resembles OFAC SDN entry {cite['quote']} (name score {score:g}"
                f"{', probable' if probable else ', ambiguous'}). The system never declares a match; "
                "an analyst must confirm or dismiss it.", AGENT, f"sanctions:{m['supplier_id']}:{uid}",
                {"supplier_id": m["supplier_id"], "supplier_name": names[m["supplier_id"]], "sdn_uid": uid,
                 "sdn_name": cite["quote"], "score": score, "probable": probable, "listed_on": cite["published_at"],
                 "event_id": m["event_id"], "url": cite.get("url")},
            )["hitl"]  # fmt: skip
    matched_ids = {m["event_id"] for m in matches}
    for eid in sorted(matched_ids):
        if event_status[eid]["status"] != "conflict":
            continue
        for c in conflicts[eid]:
            raised += hitl.raise_hitl(
                state, "DATA_CONFLICT", eid,
                f"Sources disagree on the {c['field']} of '{events[eid]['title']}'. Approve to use the official "
                "source's value, or dismiss the event.", AGENT, f"conflict:{eid}:{c['field']}",
                {"event_id": eid, "field": c["field"], "values": c["values"],
                 "official_value": events[eid].get(c["field"])},
            )["hitl"]  # fmt: skip

    registry = memory.register_events(run_id, [events[e] for e in sorted(events)], as_of)
    new_ids = sorted(eid for eid, seen in registry.items() if seen == "new")
    updates = {**restamped, **_future_citation(events, state)}
    counted = sum(1 for s in event_status.values() if s["counts_toward_risk"])
    summary = messages.handoff(
        AGENT, "orchestrator", f"{len(events)} events ({counted} count toward risk), {len(matches)} supplier matches",
        {"events": len(events), "counting": counted, "matches": len(matches), "new": len(new_ids),
         "hitl": sorted({h["condition"] for h in raised})},
    )  # fmt: skip
    return {"events": updates, "event_status": event_status, "matches": matches, "new_event_ids": new_ids,
            "hitl": raised, "handoffs": summary["handoffs"]}  # fmt: skip
