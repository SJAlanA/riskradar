"""HITL (src/hitl.py): every condition, every decision type, rejection rules, memory reuse, stable ids."""

import json

import pytest

from src import hitl, memory
from src.state import initial_state, merge_hitl

DAY = "2026-08-03"
SUBJECTS = {
    "CRITICAL_RISK": ("S04", "critical:S04:17", {"supplier_id": "S04", "tier": "critical"}),
    "SANCTIONS_MATCH": ("S15", "sanctions:S15:PL-SDN-01", {"event_id": "E-5a0c1e11", "supplier_id": "S15"}),
    "UNVERIFIED_SOURCE": ("E-1a2b3c4d", "unverified:E-1a2b3c4d", {"supplier_id": "S10", "event_id": "E-1a2b3c4d"}),
    "DATA_CONFLICT": ("E-08a2d512", "conflict:E-08a2d512:rate_pct", {"event_id": "E-08a2d512", "field": "rate_pct"}),
    "LOW_CONFIDENCE": ("S12", "lowconf:E-77aa88bb:S12", {"supplier_id": "S12", "event_id": "E-77aa88bb"}),
    "REVIEW_LIMIT": ("brief", f"review:{DAY}:advice,unsourced_number", {"iterations": 3}),
    "LOOP_GUARD": ("orchestrator", f"loop:{DAY}", {}),
    "PROMPT_INJECTION": ("E-06c52070", "injection:PL-INJ-01", {"flags": ["instruction_override"]}),
    "ADVICE_REQUEST": ("qa", "advice:1a2b3c4d", {"question": "Should I stockpile chips?"}),
}


@pytest.fixture
def no_memory(monkeypatch):
    recorded = []
    monkeypatch.setattr(memory, "lookup_decisions", lambda *a, **k: [])
    monkeypatch.setattr(memory, "record_decision", lambda run_id, event: recorded.append((run_id, event)))
    return recorded


def raise_one(condition, state=None):
    subject, key, details = SUBJECTS[condition]
    state = state or initial_state("run-h", DAY)
    return hitl.raise_hitl(state, condition, subject, f"{condition} test", "test", key, details)["hitl"][0]


def with_event(event):
    return {**initial_state("run-h", DAY), "hitl": [event], "revision": 1}


def test_conditions_match_the_contract():
    assert hitl.CONDITIONS == [
        "CRITICAL_RISK", "SANCTIONS_MATCH", "UNVERIFIED_SOURCE", "DATA_CONFLICT", "LOW_CONFIDENCE",
        "REVIEW_LIMIT", "LOOP_GUARD", "PROMPT_INJECTION", "ADVICE_REQUEST",
    ]  # fmt: skip
    assert set(hitl.ALLOWED_DECISIONS) == set(hitl.CONDITIONS) == set(hitl.DECISION_HELP)
    for condition, decisions in hitl.ALLOWED_DECISIONS.items():
        assert set(hitl.DECISION_HELP[condition]) == set(decisions)
        assert all(line and not any(ch.isdigit() for ch in line) for line in hitl.DECISION_HELP[condition].values())
    assert [hitl.RULE_IDS[c] for c in hitl.CONDITIONS] == [f"R-ESC-{i:02d}" for i in range(1, 10)]


@pytest.mark.parametrize("condition", hitl.CONDITIONS)
def test_every_condition_can_be_raised(condition, no_memory):
    out = hitl.raise_hitl(initial_state("run-h", DAY), condition, *SUBJECTS[condition][:1], "why", "test",
                          SUBJECTS[condition][1], SUBJECTS[condition][2])  # fmt: skip
    assert list(out) == ["hitl"]  # parallel-safe: never touches status
    event = out["hitl"][0]
    assert event["status"] == "open" and event["resolution"] is None
    assert event["allowed_decisions"] == hitl.ALLOWED_DECISIONS[condition]
    assert event["blocking"] is (condition not in ("PROMPT_INJECTION", "ADVICE_REQUEST"))
    assert event["event_id"].startswith("H-") and len(event["event_id"]) == 10
    json.dumps(event)


def test_event_id_is_stable_and_reraising_never_duplicates(no_memory):
    first, second = raise_one("CRITICAL_RISK"), raise_one("CRITICAL_RISK")
    assert first["event_id"] == second["event_id"] == hitl.hitl_event_id("run-h", DAY, "critical:S04:17")
    assert len(merge_hitl([first], [second])) == 1
    other_day = hitl.raise_hitl(initial_state("run-h", "2026-08-04"), "CRITICAL_RISK", "S04", "r", "risk",
                                "critical:S04:17")["hitl"][0]  # fmt: skip
    assert other_day["event_id"] != first["event_id"]


def test_unknown_condition_is_rejected(no_memory):
    with pytest.raises(hitl.HITLError):
        hitl.raise_hitl(initial_state("r", DAY), "SOMETHING_ELSE", "S04", "r", "risk", "k")
    with pytest.raises(hitl.HITLError):
        hitl.is_blocking("SOMETHING_ELSE")


@pytest.mark.parametrize("decision", ["approve", "dismiss", "acknowledge"])
def test_same_evidence_key_comes_back_resolved_by_memory(decision, monkeypatch):
    condition = "PROMPT_INJECTION" if decision == "acknowledge" else "SANCTIONS_MATCH"
    key = SUBJECTS[condition][1]
    monkeypatch.setattr(
        memory,
        "lookup_decisions",
        lambda run_id, condition=None, subject=None, evidence_key=None: (
            [{"decision": decision, "note": "same entity checked", "as_of": "2026-08-02"}]
            if evidence_key == key
            else []
        ),
    )
    event = raise_one(condition)
    assert event["status"] == "resolved"
    assert event["resolution"]["resolved_by"] == "memory" and event["resolution"]["decision"] == decision
    assert event["resolution"]["remembered_from"] == "2026-08-02"


@pytest.mark.parametrize("decision", ["override", "send_back:risk", "stop"])
def test_day_specific_decisions_are_never_reused(decision, monkeypatch):
    monkeypatch.setattr(memory, "lookup_decisions", lambda *a, **k: [{"decision": decision, "note": "x"}])
    assert raise_one("CRITICAL_RISK")["status"] == "open"


def test_memory_rows_in_resolution_shape_are_understood(monkeypatch):
    rows = [{"condition": "SANCTIONS_MATCH", "resolution": {"decision": "dismiss", "note": "different entity"}}]
    monkeypatch.setattr(memory, "lookup_decisions", lambda *a, **k: rows)
    assert raise_one("SANCTIONS_MATCH")["resolution"]["decision"] == "dismiss"


# --------------------------------------------------------------------------- apply_resolution


def resolve(event, decision, note="", updates=None, by="alan"):
    payload = {"event_id": event["event_id"], "decision": decision, "note": note, "resolved_by": by,
               "updates": updates or {}}  # fmt: skip
    return hitl.apply_resolution(with_event(event), payload)


def test_approve_and_acknowledge_resolve_without_send_back(no_memory):
    for condition, decision in (("CRITICAL_RISK", "approve"), ("PROMPT_INJECTION", "acknowledge")):
        out = resolve(raise_one(condition), decision)
        assert set(out) == {"hitl", "handoffs", "provenance"}
        assert out["handoffs"] == [] and out["provenance"] == {}
        resolved = out["hitl"][0]
        assert resolved["status"] == "resolved" and resolved["resolution"]["decision"] == decision
        assert resolved["resolution"]["resolved_by"] == "alan" and resolved["resolution"]["at"]
    assert [e["condition"] for _, e in no_memory] == ["CRITICAL_RISK", "PROMPT_INJECTION"]


def test_dismiss_of_an_event_level_item_goes_to_intelligence(no_memory):
    for condition in ("UNVERIFIED_SOURCE", "SANCTIONS_MATCH", "DATA_CONFLICT", "LOW_CONFIDENCE"):
        event = raise_one(condition)
        out = resolve(event, "dismiss", note="not relevant")
        (msg,) = out["handoffs"]
        event_id = event["subject"] if event["subject"].startswith("E-") else event["details"]["event_id"]
        assert (msg["kind"], msg["to_agent"], msg["from_agent"]) == ("send_back", "intelligence", "human_review")
        assert msg["payload"]["targets"] == [event_id]
        assert msg["payload"]["updates"][event_id]["decision"] == "dismiss"
        assert msg["payload"]["updates"][event_id]["status"] == "dismissed"


def test_dismiss_of_a_supplier_level_item_goes_to_risk(no_memory):
    event = hitl.raise_hitl(initial_state("run-h", DAY), "DATA_CONFLICT", "S04", "negative inventory", "risk",
                            "conflict:S04:inventory", {"claim_ids": []})["hitl"][0]  # fmt: skip
    (msg,) = resolve(event, "dismiss", note="row is a typo")["handoffs"]
    assert msg["to_agent"] == "risk" and msg["payload"]["updates"]["S04"]["decision"] == "dismiss"


def test_override_sends_the_tier_to_risk_and_records_analyst_provenance(no_memory):
    event = raise_one("CRITICAL_RISK")
    out = resolve(event, "override", note="storm has passed", updates={"tier": "high"})
    (msg,) = out["handoffs"]
    assert msg["to_agent"] == "risk"
    assert msg["payload"]["updates"] == {"S04": {"tier": "high", "note": "storm has passed",
                                                 "event_id": event["event_id"]}}  # fmt: skip
    (rec,) = out["provenance"].values()
    assert rec["claim_id"] == f"C-{DAY}-S04-analyst_tier" and rec["value"] == "high" and rec["unit"] == "tier"
    assert rec["tool"] == "analyst" and rec["computed_by"] == "analyst" and rec["revision"] == 1
    assert rec["sources"][0]["kind"] == "analyst" and rec["sources"][0]["ref_id"] == event["event_id"]
    assert rec["sources"][0]["quote"] == "storm has passed"


def test_send_back_decision_targets_the_named_agent(no_memory):
    out = resolve(raise_one("REVIEW_LIMIT"), "send_back:briefing")
    (msg,) = out["handoffs"]
    assert msg["to_agent"] == "briefing" and msg["payload"]["issue_codes"] == ["REVIEW_LIMIT"]


def test_stop_resolves_with_note_and_no_send_back(no_memory):
    out = resolve(raise_one("LOOP_GUARD"), "stop", note="routing loop, check tomorrow")
    assert out["handoffs"] == [] and out["hitl"][0]["resolution"]["decision"] == "stop"


@pytest.mark.parametrize(
    ("condition", "decision", "note", "updates"),
    [
        ("PROMPT_INJECTION", "approve", "", {}),  # not allowed for this condition
        ("SANCTIONS_MATCH", "override", "x", {"tier": "high"}),  # not allowed
        ("CRITICAL_RISK", "send_back:intelligence", "", {}),  # only send_back:risk is allowed
        ("SANCTIONS_MATCH", "dismiss", "", {}),  # note required
        ("CRITICAL_RISK", "stop", "  ", {}),  # note required (blank)
        ("CRITICAL_RISK", "override", "lower it", {}),  # override needs a tier
    ],
)
def test_invalid_resolutions_are_rejected(condition, decision, note, updates, no_memory):
    with pytest.raises(hitl.HITLError):
        resolve(raise_one(condition), decision, note=note, updates=updates)
    assert no_memory == []


def test_unknown_or_already_resolved_events_are_rejected(no_memory):
    event = raise_one("CRITICAL_RISK")
    with pytest.raises(hitl.HITLError):
        hitl.apply_resolution(with_event(event), {"event_id": "H-00000000", "decision": "approve"})
    resolved = resolve(event, "approve")["hitl"][0]
    with pytest.raises(hitl.HITLError):
        hitl.apply_resolution(with_event(resolved), {"event_id": event["event_id"], "decision": "approve"})


def test_resolution_beats_open_in_the_reducer(no_memory):
    event = raise_one("CRITICAL_RISK")
    resolved = resolve(event, "approve")["hitl"][0]
    assert merge_hitl([resolved], [raise_one("CRITICAL_RISK")])[0]["status"] == "resolved"


def test_auto_approve_payload_is_test_only_and_never_stops():
    for condition in hitl.CONDITIONS:
        event = {"event_id": "H-1", "allowed_decisions": hitl.ALLOWED_DECISIONS[condition]}
        payload = hitl.auto_approve_payload(event)
        assert payload["decision"] != "stop" and payload["resolved_by"] == "auto-harness"


def test_open_blocking_is_oldest_first(no_memory):
    a = raise_one("CRITICAL_RISK")
    b = hitl.raise_hitl(initial_state("run-h", "2026-08-01"), "LOOP_GUARD", "orchestrator", "r", "o",
                        "loop:2026-08-01")["hitl"][0]  # fmt: skip
    c = raise_one("PROMPT_INJECTION")
    assert [e["event_id"] for e in hitl.open_blocking({"hitl": [a, b, c]})] == [b["event_id"], a["event_id"]]
