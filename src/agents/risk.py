"""Risk & Impact agent: scores all 20 suppliers every non-quiet day (contract sections 6, 8, 9).

Deliberately deterministic: every number (days of cover, risk score, tier, revenue at risk) comes from
a risk_tools call, and every number gets a ``Provenance`` record. This module only *selects* inputs
(which inventory row, which driving event, which probability). It never adds, divides or rounds a
value that can reach a brief.
"""

import re
from datetime import date

from src import hitl, memory
from src.messages import handoff, send_backs_for
from src.provenance import load_config, load_suppliers, make_claim_id, record, source_ref
from src.tools import inventory, risk_client
from src.tools.formulas import NOTE_NEGATIVE

AGENT = "risk"
TIER_ORDER = ("low", "elevated", "high", "critical")
HIGH_OR_ABOVE = ("high", "critical")
MAX_INVENTORY_AGE_DAYS = 3
FAULT_DROP_PROVENANCE = "risk.drop_provenance"
_CLAIM_SUPPLIER = re.compile(r"^C-\d{4}-\d{2}-\d{2}-(S\d{2})-")


def run(state: dict) -> dict:
    """Score every supplier (or, on a risk-only send-back, just the flagged ones)."""
    cfg = load_config()
    updates = _analyst_updates(state)
    todo = _suppliers_to_score(state, updates)
    out: dict = {"assessments": {}, "provenance": {}, "hitl": []}
    for supplier in load_suppliers():
        if supplier["supplier_id"] not in todo:
            continue
        assessment, records, raised = _score_supplier(state, supplier, cfg, updates.get(supplier["supplier_id"]))
        out["assessments"][supplier["supplier_id"]] = assessment
        out["provenance"].update(records)
        out["hitl"].extend(raised)
    _apply_fault_hook(state, out)
    critical = sorted(sid for sid, a in out["assessments"].items() if a["tier"] == "critical")
    out.update(
        handoff(AGENT, "orchestrator", "suppliers scored", {"scored": sorted(out["assessments"]), "critical": critical})
    )
    return out


# --------------------------------------------------------------------------- selection


def _analyst_updates(state: dict) -> dict[str, dict]:
    """Supplier-level analyst corrections from send-backs, later ones overriding earlier ones."""
    merged: dict[str, dict] = {}
    for msg in send_backs_for(state, AGENT):
        for sid, change in (msg["payload"].get("updates") or {}).items():
            merged.setdefault(sid, {}).update(change)
    return merged


def _suppliers_to_score(state: dict, updates: dict[str, dict]) -> set[str]:
    """All 20, unless this is a risk-only re-run: then only suppliers named in send-backs."""
    everyone = {s["supplier_id"] for s in load_suppliers()}
    if list(state.get("rerun") or []) != [AGENT]:
        return everyone
    flagged = set(updates)
    for msg in send_backs_for(state, AGENT):
        for target in msg["payload"].get("targets") or []:
            match = _CLAIM_SUPPLIER.match(target)
            flagged.add(match.group(1) if match else target)
    return (flagged & everyone) or everyone


def _inventory_row(supplier_id: str, as_of: str) -> dict | None:
    """The latest row dated <= as_of, or None if there is none within MAX_INVENTORY_AGE_DAYS."""
    row = inventory.latest_row(supplier_id, as_of)
    if row is None or (date.fromisoformat(as_of) - date.fromisoformat(row["date"])).days > MAX_INVENTORY_AGE_DAYS:
        return None
    return row


def _driving_event(state: dict, supplier_id: str) -> tuple[dict, dict] | None:
    """The matched event that counts toward risk with the highest severity x match confidence."""
    events, status = state.get("events") or {}, state.get("event_status") or {}
    best = None
    for match in state.get("matches") or []:
        event = events.get(match["event_id"])
        if match["supplier_id"] != supplier_id or event is None or event.get("quarantined"):
            continue
        if not (status.get(match["event_id"]) or {}).get("counts_toward_risk"):
            continue
        rank = (event["severity"] * match["confidence"], event["event_id"])
        if best is None or rank > best[0]:
            best = (rank, event, match)
    return (best[1], best[2]) if best else None


def _trend(previous_tier: str | None, tier: str) -> str:
    if previous_tier is None:
        return "new"
    old, new = TIER_ORDER.index(previous_tier), TIER_ORDER.index(tier)
    return "up" if new > old else "down" if new < old else "flat"


# --------------------------------------------------------------------------- scoring


def _score_supplier(state: dict, supplier: dict, cfg: dict, override: dict | None) -> tuple[dict, dict, list]:
    sid, as_of, revision = supplier["supplier_id"], state["as_of"], int(state.get("revision") or 0)
    prediction = (state.get("predictions") or {}).get(sid)
    if prediction is None:
        raise KeyError(f"risk: no prediction for {sid} on {as_of}")
    raised: list[dict] = []

    def claim(metric: str) -> str:
        return make_claim_id(as_of, sid, metric)

    def company(field: str) -> dict:
        return source_ref("company", sid, field=field)

    # days of cover: latest inventory row, or the conservative 0 stock when it is missing or stale
    row = _inventory_row(sid, as_of)
    if row is None:
        cover = risk_client.call_tool(
            "days_of_cover", on_hand_units=0, in_transit_units=0, daily_usage_units=supplier["daily_usage_units"]
        )
        cover_sources = [company("daily_usage_units")]
        raised += _raise(
            state,
            "DATA_CONFLICT",
            sid,
            f"conflict:{sid}:inventory",
            f"No inventory row for {sid} in the {MAX_INVENTORY_AGE_DAYS} days up to {as_of}; "
            "scored with zero stock (the conservative value).",
            {"claim_ids": [claim("days_of_cover")]},
        )
    else:
        cover = risk_client.call_tool(
            "days_of_cover",
            on_hand_units=row["on_hand_units"],
            in_transit_units=row["in_transit_units"],
            daily_usage_units=row["daily_usage_units"],
        )
        cover_sources = [source_ref("inventory", f"{sid}:{row['date']}", published_at=row["date"])]
        if cover["method_note"] == NOTE_NEGATIVE:
            raised += _raise(
                state,
                "DATA_CONFLICT",
                sid,
                f"conflict:{sid}:inventory",
                f"Inventory for {sid} on {row['date']} is negative; days of cover set to zero.",
                {"claim_ids": [claim("days_of_cover")], "inventory": row},
            )

    # driving event and probability (selection only, no arithmetic)
    model_ref = source_ref("model", prediction["claim_id"], field="p_late")
    driver = _driving_event(state, sid)
    if driver:
        event, match = driver
        category, severity, match_conf = event["category"], event["severity"], match["confidence"]
        event_refs = list(event.get("citations") or [])
        use_event = event["confidence"] > prediction["p_late"]
        probability = event["confidence"] if use_event else prediction["p_late"]
        prob_refs = event_refs if use_event else [model_ref]
    else:
        event, category, severity, match_conf, event_refs = None, "other", 0, 0.0, []
        probability, prob_refs = prediction["p_late"], [model_ref]
    delay_ref = source_ref("company", "config.expected_delay_days", field=category)

    score = risk_client.call_tool(
        "risk_score",
        p_late=prediction["p_late"],
        event_severity=severity,
        match_confidence=match_conf,
        days_of_cover=cover["value"],
        single_source=supplier["single_source"],
    )
    tier = risk_client.call_tool("risk_tier", score=score["value"])
    rar = risk_client.call_tool(
        "revenue_at_risk",
        revenue_dependency_usd=supplier["revenue_dependency_usd"],
        expected_delay_days=cfg["expected_delay_days"][category],
        days_of_cover=cover["value"],
        probability=probability,
    )

    score_sources = [model_ref, *event_refs, *cover_sources, company("single_source")]
    records = {
        claim("days_of_cover"): record(
            cover["value"], "days", cover, cover_sources, AGENT, as_of, revision, claim_id=claim("days_of_cover")
        ),
        claim("risk_score"): record(
            score["value"], "score", score, score_sources, AGENT, as_of, revision, claim_id=claim("risk_score")
        ),
        claim("risk_tier"): record(
            tier["value"], "tier", tier, score_sources, AGENT, as_of, revision, claim_id=claim("risk_tier")
        ),
        claim("revenue_at_risk"): record(
            rar["value"],
            "usd",
            rar,
            [company("revenue_dependency_usd"), *cover_sources, *prob_refs, delay_ref],
            AGENT,
            as_of,
            revision,
            claim_id=claim("revenue_at_risk"),
        ),
    }

    final_tier = tier["value"]
    if override and override.get("tier") in TIER_ORDER:
        final_tier = override["tier"]
        records[claim("risk_tier")] = record(
            final_tier,
            "tier",
            {
                "tool": "analyst",
                "inputs": {"tier": final_tier, "computed_tier": tier["value"]},
                "formula": f"analyst override: {final_tier} (computed {tier['value']})",
            },
            [source_ref("analyst", override.get("event_id") or "analyst", quote=override.get("note"))],
            "analyst",
            as_of,
            revision,
            claim_id=claim("risk_tier"),
        )

    claim_ids = sorted(records)
    raised += _escalations(state, sid, final_tier, score["value"], event, cfg, claim_ids)
    previous = ((state.get("previous") or {}).get("assessments") or {}).get(sid)
    previous_tier = previous["tier"] if previous else None
    assessment = {
        "supplier_id": sid,
        "as_of": as_of,
        "risk_score": score["value"],
        "tier": final_tier,
        "previous_tier": previous_tier,
        "trend": _trend(previous_tier, final_tier),
        "days_of_cover": cover["value"],
        "revenue_at_risk_usd": rar["value"],
        "driving_events": [event["event_id"]] if event else [],
        "claim_ids": claim_ids,
        "suppressed": not memory.should_alert(state["run_id"], sid, final_tier, as_of),
        "carried_forward_from": None,
        "revision": revision,
    }
    return assessment, records, raised


def _escalations(
    state: dict, sid: str, tier: str, score: int, event: dict | None, cfg: dict, claim_ids: list[str]
) -> list[dict]:
    """CRITICAL_RISK, UNVERIFIED_SOURCE and LOW_CONFIDENCE (contract section 9)."""
    details = {
        "supplier_id": sid,
        "tier": tier,
        "claim_ids": claim_ids,
        "event_id": event["event_id"] if event else None,
    }
    raised: list[dict] = []
    if tier == "critical":
        raised += _raise(
            state,
            "CRITICAL_RISK",
            sid,
            f"critical:{sid}:{score // 5}",
            f"{sid} reached tier critical before the brief goes out.",
            details,
        )
    if event and tier in HIGH_OR_ABOVE:
        if not event.get("verified"):
            raised += _raise(
                state,
                "UNVERIFIED_SOURCE",
                event["event_id"],
                f"unverified:{event['event_id']}",
                f"An unverified source drives {sid} to tier {tier}.",
                details,
            )
        if event["confidence"] < cfg["low_confidence"]:
            raised += _raise(
                state,
                "LOW_CONFIDENCE",
                sid,
                f"lowconf:{event['event_id']}:{sid}",
                f"The event driving {sid} to tier {tier} has low classifier confidence.",
                details,
            )
    return raised


def _raise(state: dict, condition: str, subject: str, evidence_key: str, reason: str, details: dict) -> list[dict]:
    return hitl.raise_hitl(state, condition, subject, reason, AGENT, evidence_key, details)["hitl"]


def _apply_fault_hook(state: dict, out: dict) -> None:
    """Fault ``risk.drop_provenance`` (evaluation only, first pass only): one number loses its record."""
    if not (state.get("fault_injection") or {}).get(FAULT_DROP_PROVENANCE) or int(state.get("revision") or 0) > 0:
        return
    first = min(out["assessments"], default=None)
    if first:
        out["provenance"].pop(make_claim_id(state["as_of"], first, "revenue_at_risk"), None)
