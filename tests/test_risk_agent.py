"""Risk & Impact agent: 20 assessments, provenance on every number, HITL triggers, send-backs, no arithmetic."""

import json

import pytest

from src import memory
from src.agents import risk
from src.messages import send_back
from src.state import initial_state, merge_assessments, merge_provenance
from src.tools import risk_client

DAY = "2026-08-03"
SUPPLIERS = [f"S{i:02d}" for i in range(1, 21)]


def cite(ref, kind="news", url="https://example-news.com/a"):
    return {"kind": kind, "ref_id": ref, "url": url, "published_at": DAY, "quote": "q", "field": None}


def event(eid, category, severity, confidence, verified, citations):
    return {
        "event_id": eid,
        "as_of": DAY,
        "category": category,
        "severity": severity,
        "confidence": confidence,
        "verified": verified,
        "citations": citations,
        "quarantined": False,
        "revision": 0,
    }


def match(eid, sid, conf):
    return {"event_id": eid, "supplier_id": sid, "basis": "country", "confidence": conf}


@pytest.fixture(autouse=True)
def tools(monkeypatch):
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")
    monkeypatch.setenv("RISKRADAR_INVENTORY_CSV", "tests/fixtures/inventory_day.csv")


@pytest.fixture
def state():
    p_late = {sid: 0.1 for sid in SUPPLIERS} | {"S04": 0.62}
    events = {
        "E-tariff01": event("E-tariff01", "tariff", 4, 0.9, True, [cite("fr-1", "federal_register")]),
        "E-storm001": event("E-storm001", "weather", 5, 0.9, True, [cite("wx-S04", "weather")]),
        "E-rumour01": event("E-rumour01", "export_control", 5, 0.5, False, [cite("news-9")]),
        "E-dismiss1": event("E-dismiss1", "labor", 5, 0.9, True, [cite("fr-2", "federal_register")]),
    }
    return initial_state(
        "run-test",
        DAY,
        events=events,
        event_status={
            "E-tariff01": {"status": "in_effect", "counts_toward_risk": True, "reason": ""},
            "E-storm001": {"status": "in_effect", "counts_toward_risk": True, "reason": ""},
            "E-rumour01": {"status": "unverified", "counts_toward_risk": True, "reason": ""},
            "E-dismiss1": {"status": "dismissed", "counts_toward_risk": False, "reason": "analyst"},
        },
        matches=[
            match("E-tariff01", "S01", 0.9),
            match("E-tariff01", "S02", 0.9),
            match("E-storm001", "S04", 1.0),
            match("E-rumour01", "S12", 1.0),
            match("E-dismiss1", "S09", 1.0),
        ],
        predictions={
            sid: {
                "supplier_id": sid,
                "as_of": DAY,
                "p_late": p,
                "p_baseline": 0.1,
                "model_version": "m1",
                "top_features": [],
                "max_data_date": DAY,
                "claim_id": f"C-{DAY}-{sid}-p_late",
                "revision": 0,
            }
            for sid, p in p_late.items()
        },
    )


def conditions(out):
    return sorted((h["condition"], h["subject"]) for h in out["hitl"])


def test_scores_all_twenty_with_plain_types(state):
    out = risk.run(state)
    assert sorted(out["assessments"]) == SUPPLIERS
    json.dumps(out)
    s04 = out["assessments"]["S04"]
    assert (s04["risk_score"], s04["tier"], s04["days_of_cover"], s04["revenue_at_risk_usd"]) == (
        85,
        "critical",
        4.0,
        426082,
    )
    assert s04["driving_events"] == ["E-storm001"] and s04["trend"] == "new"
    assert out["assessments"]["S01"]["tier"] == "elevated" and out["assessments"]["S01"]["risk_score"] == 47


def test_every_number_has_provenance_that_recomputes(state):
    out = risk.run(state)
    fields = {
        "days_of_cover": "days_of_cover",
        "risk_score": "risk_score",
        "risk_tier": "tier",
        "revenue_at_risk": "revenue_at_risk_usd",
    }
    for sid, assessment in out["assessments"].items():
        assert len(assessment["claim_ids"]) == 4
        for claim_id in assessment["claim_ids"]:
            rec = out["provenance"][claim_id]
            assert rec["value"] == assessment[fields[claim_id.split(f"-{sid}-")[1]]]
            assert rec["revision"] == 0 and rec["sources"]
            assert risk_client.call_tool(rec["tool"], **rec["inputs"])["value"] == rec["value"]


def test_dismissed_events_do_not_drive_scores(state):
    s09 = risk.run(state)["assessments"]["S09"]
    assert s09["driving_events"] == [] and s09["risk_score"] == 17


def test_hitl_conditions(state):
    assert conditions(risk.run(state)) == [
        ("CRITICAL_RISK", "S04"),
        ("DATA_CONFLICT", "S05"),  # stale inventory (5 days old)
        ("DATA_CONFLICT", "S07"),  # negative on hand
        ("LOW_CONFIDENCE", "S12"),
        ("UNVERIFIED_SOURCE", "E-rumour01"),
    ]
    critical = next(h for h in risk.run(state)["hitl"] if h["condition"] == "CRITICAL_RISK")
    assert critical["evidence_key"] == "critical:S04:17" and critical["blocking"]
    assert f"C-{DAY}-S04-risk_score" in critical["details"]["claim_ids"]


def test_missing_inventory_uses_conservative_zero_cover(state):
    s05 = risk.run(state)["assessments"]["S05"]
    assert s05["days_of_cover"] == 0.0


def test_no_python_arithmetic(state, monkeypatch):
    calls = []
    real = risk_client.call_tool

    def recording(name, **kwargs):
        result = real(name, **kwargs)
        calls.append(result)
        return result

    monkeypatch.setattr(risk_client, "call_tool", recording)
    out = risk.run(state)
    produced = [(c["tool"], json.dumps(c["inputs"], sort_keys=True), c["value"]) for c in calls]
    for rec in out["provenance"].values():
        assert (rec["tool"], json.dumps(rec["inputs"], sort_keys=True), rec["value"]) in produced, rec["claim_id"]


def test_trend_against_previous_day(state):
    state["previous"] = {
        "assessments": {"S04": {"tier": "high"}, "S01": {"tier": "elevated"}, "S02": {"tier": "critical"}}
    }
    a = risk.run(state)["assessments"]
    assert (a["S04"]["previous_tier"], a["S04"]["trend"]) == ("high", "up")
    assert a["S01"]["trend"] == "flat" and a["S02"]["trend"] == "down" and a["S03"]["trend"] == "new"


def test_suppressed_follows_memory(state, monkeypatch):
    monkeypatch.setattr(memory, "should_alert", lambda run_id, sid, tier, as_of: sid != "S01")
    a = risk.run(state)["assessments"]
    assert a["S01"]["suppressed"] is True and a["S02"]["suppressed"] is False


def test_send_back_redoes_only_flagged_supplier_and_applies_override(state):
    first = risk.run(state)
    state["assessments"], state["provenance"] = first["assessments"], first["provenance"]
    state["revision"], state["rerun"] = 1, ["risk"]
    state["handoffs"] = send_back(
        "human_review",
        "risk",
        "analyst override",
        issue_codes=["OVERRIDE"],
        targets=[f"C-{DAY}-S04-risk_tier"],
        updates={"S04": {"tier": "high", "event_id": "H-1234abcd", "note": "known storm"}},
    )["handoffs"]
    out = risk.run(state)
    assert sorted(out["assessments"]) == ["S04"]
    s04 = out["assessments"]["S04"]
    assert s04["tier"] == "high" and s04["revision"] == 1 and s04["risk_score"] == 85
    tier_rec = out["provenance"][f"C-{DAY}-S04-risk_tier"]
    assert tier_rec["tool"] == "analyst" and tier_rec["sources"][0]["kind"] == "analyst"
    assert "CRITICAL_RISK" not in [h["condition"] for h in out["hitl"]]
    merged = merge_assessments(state["assessments"], out["assessments"])
    assert merged["S04"]["tier"] == "high" and merged["S01"]["revision"] == 0
    assert merge_provenance(state["provenance"], out["provenance"])[f"C-{DAY}-S04-risk_tier"]["revision"] == 1


def test_upstream_rerun_rescores_everyone(state):
    state["revision"], state["rerun"] = 1, ["intelligence", "risk"]
    state["handoffs"] = send_back("review", "risk", "x", issue_codes=["X"], targets=["S04"])["handoffs"]
    assert len(risk.run(state)["assessments"]) == 20


def test_fault_hook_drops_one_record_on_first_pass_only(state):
    state["fault_injection"] = {"risk.drop_provenance": True}
    out = risk.run(state)
    missing = [c for a in out["assessments"].values() for c in a["claim_ids"] if c not in out["provenance"]]
    assert missing == [f"C-{DAY}-S01-revenue_at_risk"]
    state["revision"] = 1
    out = risk.run(state)
    assert all(c in out["provenance"] for a in out["assessments"].values() for c in a["claim_ids"])


def test_missing_prediction_fails_loudly(state):
    del state["predictions"]["S07"]
    with pytest.raises(KeyError, match="S07"):
        risk.run(state)
