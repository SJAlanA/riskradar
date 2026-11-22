"""Render a cited risk brief from the verified handoff facts."""

import re
from datetime import date

from src import guardrails
from src.brief.text import accepted_draft, changed_claims, marker, safe_text, write_prose
from src.messages import handoff
from src.provenance import lookup_claim, make_claim_id, record, source_ref
from src.security import scan_untrusted_text
from src.tools import risk_client

AGENT = "briefing"
_METRICS = (("risk_score", "Risk score"), ("days_of_cover", "Days of cover"), ("revenue_at_risk", "Revenue at risk"))
_EXCLUDED = {"dismissed", "quarantined"}
_SUPPLIER_ID = re.compile(r"\bS\d{2}\b")
_FAULT_TEXT = {
    "briefing.unsourced_number": "Unverified total: 987654.",
    "briefing.advice_phrase": "We recommend switching suppliers.",
}


def _quote_event(state: dict, eid: str) -> str | None:
    event = (state.get("events") or {}).get(eid) or {}
    status = (state.get("event_status") or {}).get(eid, {}).get("status")
    if status in _EXCLUDED or event.get("quarantined") or event.get("category") == "sanctions":
        return None
    for cite in event.get("citations") or []:
        if not cite.get("url") or cite.get("kind") == "sanctions":
            continue
        if (cite.get("published_at") or "")[:10] > state["as_of"]:
            continue
        for part in re.split(r'["\r\n]', cite.get("quote") or event.get("title") or ""):
            quote = part.strip()
            marked = f'"{quote}" [[{eid}]]'
            if quote and safe_text(marked) and not scan_untrusted_text(quote) and "[[" not in quote:
                return marked
    return None


def _append_section(lines: list[str], title: str, bullets: list[str]) -> None:
    if bullets:
        lines.extend(("", f"## {title}", "", *(f"- {line}" for line in bullets)))


def _count(state: dict, metric: str, label: str, ids: list[str]) -> dict:
    result = risk_client.call_tool("count_items", label=label, item_ids=ids)
    return record(
        result["value"],
        "count",
        result,
        [source_ref("company", sid) for sid in ids] or [source_ref("company", "supplier_roster")],
        AGENT,
        state["as_of"],
        state.get("revision", 0),
        claim_id=make_claim_id(state["as_of"], "brief", metric),
    )


def _supplier_lines(state: dict, sid: str, assessment: dict) -> list[str]:
    tier = assessment.get("tier")
    trend = assessment.get("trend")
    line = f"Tier {tier}."
    if trend in {"up", "down", "flat", "new"}:
        line += f" Trend since the prior brief: {trend}."
    rows = [line]
    ids = assessment.get("claim_ids") or []
    for metric, label in _METRICS:
        cid = next((c for c in ids if c.endswith(f"-{metric}")), None)
        rec = lookup_claim(state, cid) if cid else None
        if rec:
            rows.append(f"{label}: {marker(rec)}.")
    for eid in assessment.get("driving_events") or []:
        if cited := _quote_event(state, eid):
            rows.append(f"Driving event: {cited}.")
    prediction = (state.get("predictions") or {}).get(sid) or {}
    features = [f["label"] for f in prediction.get("top_features", []) if f.get("label") and safe_text(f["label"])]
    if features:
        rows.append("Model drivers: " + ", ".join(features) + ".")
    return rows


def _needs_human(state: dict) -> list[str]:
    items = []
    for hit in state.get("hitl") or []:
        subject = hit.get("subject") or ""
        label = hit["condition"].replace("_", " ").title()
        if _SUPPLIER_ID.fullmatch(subject):
            label += f" for {subject}"
        decision = (hit.get("resolution") or {}).get("decision")
        if decision:
            label += f" — decision: {decision}."
        else:
            label += " — waiting for review."
        items.append(f"{label} {hit['event_id']}")
    return items


def _dated_events(state: dict) -> tuple[list[str], list[str]]:
    upcoming, held = [], []
    relevant = set(state.get("new_event_ids") or [])
    for eid, status in sorted((state.get("event_status") or {}).items()):
        disposition = status.get("status")
        event = (state.get("events") or {}).get(eid) or {}
        if disposition not in {"upcoming", "unverified", "conflict"}:
            continue
        citation = _quote_event(state, eid)
        if not citation:
            continue
        effective = event.get("effective_date")
        if disposition == "upcoming" and effective:
            try:
                day = date.fromisoformat(effective).isoformat()
            except ValueError:
                continue
            upcoming.append(f"Effective {day}: {citation}.")
        elif eid in relevant or any(
            h.get("subject") == eid and h.get("status") == "open" for h in state.get("hitl", [])
        ):
            held.append(f"Unconfirmed evidence under review: {citation}.")
    return upcoming, held


def facts(state: dict) -> tuple[str, dict]:
    """Build the template and all newly computed claims from the daily state."""
    previous = state.get("previous") or {}
    lines = [f"# Risk brief {state['as_of']}", "", *(f"> {text}" for text in guardrails.HEADER_TEXT), ""]
    quiet = bool(state.get("quiet_day"))
    assessments = (previous if quiet else state).get("assessments") or {}
    flagged = sorted(
        sid
        for sid, a in assessments.items()
        if a.get("tier") in {"elevated", "high", "critical"} and (quiet or not a.get("suppressed"))
    )
    priority = [sid for sid in flagged if assessments[sid].get("tier") in {"high", "critical"}]
    top = _count(state, "flagged_suppliers", "suppliers flagged in this brief", flagged)
    high = _count(state, "priority_suppliers", "flagged suppliers at high or critical", priority)
    claims = {rec["claim_id"]: rec for rec in (top, high)}
    if quiet:
        lines.append("Quiet day. Prior risk scores were carried forward.")
    lines.append(f"Flagged suppliers: {marker(top)}. High or critical: {marker(high)}.")
    if not quiet:
        for sid in flagged:
            _append_section(lines, sid, _supplier_lines(state, sid, assessments[sid]))
    upcoming, held = _dated_events(state)
    _append_section(lines, "Upcoming events", upcoming)
    _append_section(lines, "Unverified events", held)
    _append_section(lines, "Needs a human", _needs_human(state))
    if previous.get("as_of"):
        since = f"Last finished brief: {previous['as_of']}."
        prior_ids = sorted(set(_SUPPLIER_ID.findall(previous.get("summary") or "")))
        if prior_ids:
            since += f" Earlier headlines flagged {', '.join(prior_ids)}."
        _append_section(lines, "Since the last brief", [since])
    return "\n".join(lines).strip(), claims


def run(state: dict) -> dict:
    """Build a sourced daily brief and let Review check the partial state."""
    template, claims = facts(state)
    combined = {**state, "provenance": {**(state.get("provenance") or {}), **claims}}
    previous = ((state.get("brief") or {}).get("markdown") or "").strip()
    if state.get("revision", 0):
        for line in _FAULT_TEXT.values():
            previous = previous.replace(f"\n\n{line}", "")
    if state.get("revision", 0) and accepted_draft(previous, template, combined):
        text, tokens = previous, []
        claims = changed_claims(state.get("provenance") or {}, claims)
    else:
        text, usage = write_prose("briefing_writer", template, combined, AGENT)
        tokens = [usage]
    if not state.get("revision", 0):
        fault = state.get("fault_injection") or {}
        for key, line in _FAULT_TEXT.items():
            if fault.get(key):
                text += f"\n\n{line}"
    brief = {
        "markdown": text + "\n",
        "claim_ids": sorted({cid for _, cid in guardrails.claim_markers(text)}),
        "event_ids": sorted({eid for _, eid in guardrails.event_markers(text)}),
        "quiet_day": bool(state.get("quiet_day")),
        "withheld": False,
    }
    return {
        "brief": brief,
        "provenance": claims,
        "token_log": tokens,
        **handoff(AGENT, "orchestrator", "Daily brief drafted"),
    }
