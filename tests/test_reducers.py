"""Reducers are order-independent: every permutation of the writes gives the same state.

This is the evidence that parallel branches (intel_one x4 and prediction in one superstep) cannot race.
"""

import copy
import json
from functools import reduce
from itertools import permutations

import pytest

from src.state import (
    AGENT_OUTPUT_KEYS,
    SHARED_KEYS,
    RiskRadarState,
    initial_state,
    merge_assessments,
    merge_events,
    merge_hitl,
    merge_predictions,
    merge_provenance,
)

DAY = "2026-08-03"
FR_URL = "https://www.federalregister.gov/d/2026-1"


def apply_all(reducer, writes):
    """Fold the writes in every order; assert one result and return it."""
    results = {json.dumps(reduce(reducer, copy.deepcopy(list(p)), None), sort_keys=True) for p in permutations(writes)}
    assert len(results) == 1, f"{len(results)} different results across orders"
    return json.loads(results.pop())


def cite(kind, ref, url):
    return {"kind": kind, "ref_id": ref, "url": url, "published_at": DAY, "quote": "tariff", "field": None}


def event(ref, kind="news", url="https://news-a.com/x", revision=0, **fields):
    base = {
        "event_id": "E-1a2b3c4d",
        "event_key": "tariff|CN|8534|2026-08-15",
        "as_of": DAY,
        "source": kind,
        "title": f"Tariff report {ref}",
        "category": "tariff",
        "countries": ["CN"],
        "hs_codes": ["8534"],
        "entities": [],
        "location": None,
        "effective_date": None,
        "rate_pct": None,
        "severity": 3,
        "verified": False,
        "confidence": 0.6,
        "citations": [cite(kind, ref, url)],
        "classifier": "rules",
        "quarantined": False,
        "injection_flags": [],
        "revision": revision,
    }
    return {"E-1a2b3c4d": {**base, **fields}}


# --------------------------------------------------------------------------- events


def test_same_event_from_three_sources_becomes_one_event():
    writes = [
        event("fr-1", "federal_register", FR_URL, rate_pct=25.0, effective_date="2026-08-15", severity=4),
        event("news-1", rate_pct=10.0, effective_date="2026-08-15", confidence=0.8, countries=["CN", "HK"]),
        event("news-2", url="https://news-b.com/y", entities=["Lantern Bay Circuitworks Co., Ltd."]),
    ]
    merged = apply_all(merge_events, writes)["E-1a2b3c4d"]
    assert [c["ref_id"] for c in merged["citations"]] == ["fr-1", "news-1", "news-2"]
    assert merged["source"] == "federal_register" and merged["title"] == "Tariff report fr-1"
    assert merged["countries"] == ["CN", "HK"] and merged["entities"] == ["Lantern Bay Circuitworks Co., Ltd."]
    assert merged["severity"] == 4 and merged["confidence"] == 0.8 and merged["verified"] is True
    assert merged["rate_pct"] == 25.0, "the official source's value is shown"
    assert merged["conflicts"] == [
        {"field": "rate_pct", "values": [{"value": 25.0, "ref_id": "fr-1"}, {"value": 10.0, "ref_id": "news-1"}]}
    ]
    assert merged["effective_date"] == "2026-08-15"


def test_agreeing_sources_record_no_conflict():
    writes = [event("a", rate_pct=25.0), event("b", url="https://news-b.com/y", rate_pct=25.0), event("c")]
    merged = apply_all(merge_events, writes)["E-1a2b3c4d"]
    assert "conflicts" not in merged and merged["rate_pct"] == 25.0
    assert merged["verified"] is True, "two distinct domains verify a news event"


def test_single_news_domain_stays_unverified():
    merged = apply_all(merge_events, [event("a"), event("b")])["E-1a2b3c4d"]
    assert merged["verified"] is False


def test_effective_date_disagreement_is_recorded():
    writes = [event("a", effective_date="2026-08-15"), event("b", effective_date="2026-09-01"), event("c")]
    merged = apply_all(merge_events, writes)["E-1a2b3c4d"]
    assert [c["field"] for c in merged["conflicts"]] == ["effective_date"]


def test_revision_one_rewrite_replaces_merged_event():
    writes = [
        event("fr-1", "federal_register", FR_URL, rate_pct=25.0),
        event("news-1", rate_pct=10.0),
        event("news-1", revision=1, rate_pct=25.0, title="Re-classified"),
    ]
    merged = apply_all(merge_events, writes)["E-1a2b3c4d"]
    assert merged["revision"] == 1 and merged["title"] == "Re-classified" and "conflicts" not in merged
    assert [c["ref_id"] for c in merged["citations"]] == ["news-1"]


def test_newer_day_wins_over_older_day():
    old = event("a", as_of="2026-08-01", revision=3)
    new = event("b", as_of=DAY)
    assert apply_all(merge_events, [old, new])["E-1a2b3c4d"]["citations"][0]["ref_id"] == "b"


def test_different_events_are_all_kept():
    writes = [event("a"), {"E-ffff0000": {**event("b")["E-1a2b3c4d"], "event_id": "E-ffff0000"}}]
    assert sorted(apply_all(merge_events, writes)) == ["E-1a2b3c4d", "E-ffff0000"]


# --------------------------------------------------------------------------- keyed records


def prediction(p_late, revision=0):
    return {
        "S04": {
            "supplier_id": "S04",
            "as_of": DAY,
            "p_late": p_late,
            "p_baseline": 0.2,
            "model_version": "v1",
            "top_features": [],
            "max_data_date": DAY,
            "claim_id": f"C-{DAY}-S04-p_late",
            "revision": revision,
        }
    }


def test_identical_predictions_have_no_conflict():
    assert "conflicts" not in apply_all(merge_predictions, [prediction(0.4)] * 3)["S04"]


def test_disagreeing_predictions_keep_a_winner_and_list_losers():
    merged = apply_all(merge_predictions, [prediction(0.4), prediction(0.7), prediction(0.4)])["S04"]
    assert merged["p_late"] == 0.7
    assert [c["value"]["p_late"] for c in merged["conflicts"]] == [0.4]


def test_prediction_rewrite_at_higher_revision_replaces_and_clears_conflicts():
    merged = apply_all(merge_predictions, [prediction(0.4), prediction(0.7), prediction(0.5, revision=1)])["S04"]
    assert merged["p_late"] == 0.5 and "conflicts" not in merged


def provenance(value, at, revision=0):
    cid = f"C-{DAY}-S04-days_of_cover"
    return {
        cid: {
            "claim_id": cid,
            "value": value,
            "unit": "days",
            "tool": "days_of_cover",
            "inputs": {"on_hand_units": 1200, "in_transit_units": 300, "daily_usage_units": 80},
            "formula": "(1,200 + 300) / 80 = 18.8 days",
            "sources": [],
            "computed_by": "risk",
            "as_of": DAY,
            "at": at,
            "revision": revision,
        }
    }


def test_provenance_ignores_timestamp_when_comparing():
    writes = [provenance(18.8, "2026-11-19T10:00:00+00:00"), provenance(18.8, "2026-11-19T10:00:05+00:00")]
    merged = apply_all(merge_provenance, writes)[f"C-{DAY}-S04-days_of_cover"]
    assert "conflicts" not in merged


def test_provenance_conflict_is_recorded_for_review():
    writes = [provenance(18.8, "t1"), provenance(19.0, "t2"), provenance(18.8, "t3"), provenance(17.0, "t4")]
    merged = apply_all(merge_provenance, writes)[f"C-{DAY}-S04-days_of_cover"]
    assert merged["value"] == 19.0
    assert sorted(c["value"]["value"] for c in merged["conflicts"]) == [17.0, 18.8]


def assessment(score, revision=0, as_of=DAY):
    return {
        "S04": {
            "supplier_id": "S04",
            "as_of": as_of,
            "risk_score": score,
            "tier": "high",
            "previous_tier": None,
            "trend": "new",
            "days_of_cover": 4.0,
            "revenue_at_risk_usd": 1000,
            "driving_events": [],
            "claim_ids": [],
            "suppressed": False,
            "carried_forward_from": None,
            "revision": revision,
        }
    }


def test_assessments_highest_revision_wins_in_any_order():
    merged = apply_all(
        merge_assessments,
        [assessment(70), assessment(65, revision=1), assessment(90), assessment(10, as_of="2026-08-02", revision=5)],
    )["S04"]
    assert merged["risk_score"] == 65 and merged["revision"] == 1


# --------------------------------------------------------------------------- hitl


def hitl(event_id, status="open", as_of=DAY, note=None):
    return [
        {
            "event_id": event_id,
            "run_id": "r1",
            "as_of": as_of,
            "condition": "CRITICAL_RISK",
            "subject": "S04",
            "reason": "critical",
            "raised_by": "risk",
            "evidence_key": "critical:S04:17",
            "allowed_decisions": ["approve"],
            "blocking": True,
            "details": {},
            "status": status,
            "resolution": {"decision": "approve", "note": note} if status == "resolved" else None,
        }
    ]


def test_hitl_resolved_beats_open_and_nothing_is_dropped():
    writes = [hitl("H-1"), hitl("H-1", "resolved", note="ok"), hitl("H-2"), hitl("H-0", as_of="2026-08-01")]
    merged = apply_all(merge_hitl, writes)
    assert [(h["event_id"], h["status"]) for h in merged] == [("H-0", "open"), ("H-1", "resolved"), ("H-2", "open")]


def test_hitl_reraise_after_resolution_stays_resolved():
    merged = apply_all(merge_hitl, [hitl("H-1", "resolved", note="ok"), hitl("H-1"), hitl("H-1")])
    assert len(merged) == 1 and merged[0]["status"] == "resolved"


# --------------------------------------------------------------------------- state helpers


def test_initial_state_is_complete_and_empty():
    state = initial_state("run1", DAY)
    assert set(state) == set(RiskRadarState.__annotations__)
    assert state["revision"] == 0 and state["review_iterations"] == 0 and state["mode"] == "daily"
    assert state["events"] == {} and state["hitl"] == [] and state["handoffs"] == []
    json.dumps(state)


def test_initial_state_extra_and_unknown_keys():
    state = initial_state("run1", DAY, "qa", qa={"question": "What if S04 is late?"}, fault_injection={"x": 1})
    assert state["mode"] == "qa" and state["qa"]["question"] and state["fault_injection"] == {"x": 1}
    with pytest.raises(KeyError):
        initial_state("run1", DAY, eventz={})


def test_agent_output_keys_are_state_keys():
    keys = set(RiskRadarState.__annotations__)
    for agent, written in AGENT_OUTPUT_KEYS.items():
        assert set(written) <= keys, agent
    assert set(SHARED_KEYS) <= keys
