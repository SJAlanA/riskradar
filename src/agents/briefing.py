# STUB: owned by Iris
"""Minimal stand-in for Iris's Briefing agent (contract sections 6, 12, 16); her real agent replaces it.

It writes a marker-compliant brief so the whole day runs end to end: the riskiest suppliers with every
number as a claim marker and every driving event quoted verbatim. On a quiet day it writes the short
variant from ``previous``. The fixed header ("Decision support only...") is added by ``render_outputs``,
not here, so the brief text itself never contains the word "recommend".
"""

from src.messages import handoff
from src.provenance import format_value, lookup_claim, make_claim_id

AGENT = "briefing"
TOP_N = 5
METRICS = ("risk_tier", "risk_score", "revenue_at_risk", "days_of_cover")


def _marker(state: dict, claim_id: str) -> str:
    return f"[[{format_value(lookup_claim(state, claim_id))}|{claim_id}]]"


def _supplier_line(state: dict, assessment: dict) -> tuple[str, list[str], list[str]]:
    sid, day = assessment["supplier_id"], assessment["as_of"]
    cids = {m: make_claim_id(day, sid, m) for m in METRICS}
    line = (
        f"- {sid}: tier {_marker(state, cids['risk_tier'])}, risk score {_marker(state, cids['risk_score'])}, "
        f"revenue at risk {_marker(state, cids['revenue_at_risk'])}, days of cover {_marker(state, cids['days_of_cover'])}."
    )
    event_ids = []
    for event_id in assessment.get("driving_events") or []:
        event = (state.get("events") or {}).get(event_id) or {}
        quote = ((event.get("citations") or [{}])[0].get("quote") or event.get("title") or "").replace('"', "'")
        if quote:
            line += f' Driving event: "{quote}" [[{event_id}]].'
            event_ids.append(event_id)
    return line, list(cids.values()), event_ids


def run(state: dict) -> dict:
    """``brief`` (and a handoff to the orchestrator)."""
    as_of = state["as_of"]
    if state.get("quiet_day"):
        since = (state.get("previous") or {}).get("as_of")
        markdown = (
            f"# Risk brief {as_of}\n\nQuiet day. No supplier's inputs changed enough since {since} to re-score.\n"
        )
        brief = {"markdown": markdown, "claim_ids": [], "event_ids": [], "quiet_day": True, "withheld": False}
        return {"brief": brief, **handoff(AGENT, "orchestrator", "quiet-day brief written")}
    ranked = sorted((state.get("assessments") or {}).values(), key=lambda a: (-a["risk_score"], a["supplier_id"]))
    lines, claim_ids, event_ids = [f"# Risk brief {as_of}", "", "## Suppliers to watch", ""], [], []
    for assessment in ranked[:TOP_N]:
        line, cids, eids = _supplier_line(state, assessment)
        lines.append(line)
        claim_ids += cids
        event_ids += eids
    brief = {"markdown": "\n".join(lines) + "\n", "claim_ids": sorted(set(claim_ids)),
             "event_ids": sorted(set(event_ids)), "quiet_day": False, "withheld": False}  # fmt: skip
    return {"brief": brief, **handoff(AGENT, "orchestrator", "brief written")}
