"""The orchestrator's routing table, one row per state pattern (no agents run)."""

import pytest

from src import hitl
from src.agents import orchestrator
from src.provenance import load_config, load_suppliers
from src.state import initial_state

DAY = "2026-07-20"
IDS = [s["supplier_id"] for s in load_suppliers()]
LIMIT = load_config()["quiet_day"]["max_p_late_change"]


def note(seen: int, **extra) -> dict:
    """The info handoff the orchestrator writes with each decision."""
    return {"from_agent": "orchestrator", "to_agent": "orchestrator", "kind": "info", "reason": "x",
            "payload": {"seen": seen, **extra}}  # fmt: skip


def send_back(frm: str, to: str, codes: list[str]) -> dict:
    return {"from_agent": frm, "to_agent": to, "kind": "send_back", "reason": "x",
            "payload": {"issue_codes": codes, "targets": [], "updates": {}}}  # fmt: skip


def after(step: str, *new_messages: dict, history: tuple[str, ...] = (), **extra) -> dict:
    """A state whose last routing decision was ``step``, with ``new_messages`` written since."""
    state = initial_state("r", DAY, **extra)
    state["route_history"] = [*history, step]
    state["handoffs"] = [note(1), *new_messages]
    return state


def predictions(p: float = 0.2, **moved: float) -> dict:
    return {sid: {"supplier_id": sid, "p_late": moved.get(sid, p)} for sid in IDS}


def previous(p: float = 0.2) -> dict:
    return {"as_of": "2026-07-19", "assessments": {sid: {"supplier_id": sid} for sid in IDS},
            "predictions": predictions(p), "provenance": {}}  # fmt: skip


def quiet_state(**changes) -> dict:
    base = {"previous": previous(), "predictions": predictions()}
    return after("fork", **{**base, **changes})


def event(condition: str, status: str = "open", decision: str | None = None) -> dict:
    raised = hitl.raise_hitl(initial_state("r", DAY), condition, "S04", "why", "risk", f"k:{condition}")["hitl"][0]
    if status == "resolved":
        raised = {**raised, "status": "resolved", "resolution": {"decision": decision, "note": "n",
                                                                 "resolved_by": "ana", "updates": {}, "at": "t"}}  # fmt: skip
    return raised


@pytest.fixture(autouse=True)
def no_memory(monkeypatch):
    monkeypatch.setattr(hitl.memory, "lookup_decisions", lambda *a, **k: [])


ROWS = [
    ("day start, daily", initial_state("r", DAY), orchestrator.FORK, {"status": "intel"}),
    ("day start, qa", initial_state("r", DAY, mode="qa", qa={"question": "q"}), "qa", {}),
    ("after fork, no previous day", after("fork"), "risk", {"quiet_day": False}),
    ("after fork, quiet", quiet_state(), "briefing", {"quiet_day": True}),
    ("(a) previous misses a supplier", quiet_state(previous={**previous(), "assessments": {"S01": {}}}), "risk", {}),
    ("(b) a counted matched event is new",
     quiet_state(matches=[{"event_id": "E-1", "supplier_id": "S01"}], new_event_ids=["E-1"],
                 event_status={"E-1": {"counts_toward_risk": True}}), "risk", {}),
    ("(b) a counted matched event takes effect today",
     quiet_state(matches=[{"event_id": "E-1", "supplier_id": "S01"}], events={"E-1": {"effective_date": DAY}},
                 event_status={"E-1": {"counts_toward_risk": True}}), "risk", {}),
    ("(b) an uncounted new event stays quiet",
     quiet_state(matches=[{"event_id": "E-1", "supplier_id": "S01"}], new_event_ids=["E-1"],
                 event_status={"E-1": {"counts_toward_risk": False}}), "briefing", {"quiet_day": True}),
    ("(c) p_late moved by the limit", quiet_state(predictions=predictions(S04=0.2 + LIMIT)), "risk", {}),
    ("(c) p_late moved under the limit", quiet_state(predictions=predictions(S04=0.2 + LIMIT - 0.01)), "briefing", {}),
    ("(d) pending re-run", quiet_state(revision=1), "risk", {}),
    ("(d) fault injection", quiet_state(fault_injection={"x": True}), "risk", {}),
    ("after risk", after("risk"), "briefing", {}),
    ("after briefing", after("briefing"), "review", {"status": "review"}),
    ("after qa", after("qa", mode="qa"), "review", {}),
    ("review passed", after("review", review={"passed": True, "iteration": 1}), "finalize", {}),
    ("review failed, no send-back", after("review", review={"passed": False}), "finalize", {"status": "escalated"}),
    ("send-back to risk", after("review", send_back("review", "risk", ["x"])), "risk", {"revision": 1}),
    ("send-back to briefing", after("review", send_back("review", "briefing", ["x"])), "briefing", {"revision": 1}),
    ("send-back to prediction re-runs the fork", after("review", send_back("review", "prediction", ["x"])),
     orchestrator.FORK, {"revision": 1, "rerun": ["prediction"]}),
    ("most upstream wins", after("review", send_back("review", "briefing", ["a"]),
                                 send_back("review", "intelligence", ["b"])),
     orchestrator.FORK, {"rerun": ["intelligence", "briefing"]}),
    ("qa mode send-back goes to qa", after("review", send_back("review", "risk", ["x"]), mode="qa"), "qa", {}),
    ("HITL send-back from human_review", after("human_review", send_back("human_review", "risk", ["CRITICAL_RISK"]),
                                               history=("fork", "risk")), "risk", {"revision": 1}),
    ("blocking HITL open", after("risk", hitl=[event("CRITICAL_RISK")]), "human_review", {"status": "awaiting_human"}),
    ("non-blocking HITL open", after("risk", hitl=[event("PROMPT_INJECTION")]), "briefing", {}),
    ("approve continues where it paused", after("human_review", history=("fork", "risk"),
                                                hitl=[event("CRITICAL_RISK", "resolved", "approve")]), "briefing", {}),
    ("stop ends the day", after("human_review", history=("fork",), hitl=[event("SANCTIONS_MATCH", "resolved", "stop")]),
     "finalize", {"status": "escalated"}),
    ("review limit approved", after("human_review", hitl=[event("REVIEW_LIMIT", "resolved", "approve")]), "finalize",
     {}),
    ("loop guard stopped", after("human_review", hitl=[event("LOOP_GUARD", "resolved", "stop")]), "finalize",
     {"status": "escalated"}),
    ("error today", after("risk", errors=[{"node": "risk", "error": "boom"}]), "finalize", {"status": "escalated"}),
    ("error beats an open HITL", after("risk", errors=[{"node": "risk", "error": "boom"}],
                                       hitl=[event("CRITICAL_RISK")]), "finalize", {"status": "escalated"}),
]  # fmt: skip


@pytest.mark.parametrize(("name", "state", "expected", "update"), ROWS, ids=[r[0] for r in ROWS])
def test_routing_table(name, state, expected, update):
    decision = orchestrator.route(state)
    assert decision["next"] == expected, decision["reason"]
    assert decision["reason"]
    for key, value in update.items():
        assert decision["update"].get(key) == value, (key, decision["update"])


def test_run_records_the_decision_in_route_history_and_an_info_handoff():
    out = orchestrator.run(initial_state("r", DAY))
    assert out["next_agent"] == orchestrator.FORK and out["route_history"] == ["fork"]
    (msg,) = out["handoffs"]
    assert msg["kind"] == "info" and msg["from_agent"] == "orchestrator" and "fork" in msg["reason"]
    assert set(out) - {"handoffs"} <= {"next_agent", "route_history", "status", "previous", "quiet_day", "rerun",
                                       "revision", "hitl"}  # fmt: skip


def test_step_budget_raises_loop_guard():
    state = after("briefing", history=("briefing",) * 40)
    decision = orchestrator.route(state)
    assert decision["next"] == "human_review"
    assert [h["condition"] for h in decision["hitl"]] == ["LOOP_GUARD"]


def test_repeat_send_back_without_progress_raises_loop_guard():
    state = after("human_review", history=("fork", "risk", "human_review", "risk", "human_review"))
    key = {"agent": "risk", "codes": ["CRITICAL_RISK"], "hash": orchestrator.output_hash(state, "risk"), "from": []}
    state["handoffs"] = [note(1, send_back=key), send_back("human_review", "risk", ["CRITICAL_RISK"])]
    decision = orchestrator.route(state)
    assert decision["next"] == "human_review" and decision["hitl"][0]["condition"] == "LOOP_GUARD"
    assert "no change" in decision["reason"]


def test_repeat_send_back_with_progress_is_routed():
    state = after("human_review", history=("fork", "risk", "human_review"))
    key = {"agent": "risk", "codes": ["CRITICAL_RISK"], "hash": "stale", "from": []}
    state["handoffs"] = [note(1, send_back=key), send_back("human_review", "risk", ["CRITICAL_RISK"])]
    assert orchestrator.route(state)["next"] == "risk"


def test_review_last_pass_is_left_to_review_limit():
    state = after("review", history=("fork", "risk", "briefing", "review", "briefing"), review_iterations=2)
    key = {"agent": "briefing", "codes": ["x"], "hash": orchestrator.output_hash(state, "briefing"), "from": []}
    state["handoffs"] = [note(1, send_back=key), send_back("review", "briefing", ["x"])]
    assert orchestrator.route(state)["next"] == "briefing"
