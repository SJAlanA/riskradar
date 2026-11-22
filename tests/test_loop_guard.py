"""The loop guard ends a runaway day with LOOP_GUARD, never with a LangGraph recursion error."""

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from src.agents import orchestrator, review
from src.data import archive
from src.graph import build_graph, run_day
from src.provenance import load_config
from src.state import initial_state

DAY = archive.replay_days()[0]


@pytest.fixture(autouse=True)
def inprocess_tools(monkeypatch):
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")


def stop(request):
    return {
        "event_id": request["event"]["event_id"],
        "decision": "stop",
        "note": "test",
        "resolved_by": "t",
        "updates": {},
    }


def test_force_loop_ends_in_loop_guard():
    state = initial_state("t", DAY, fault_injection={orchestrator.FAULT_FORCE_LOOP: True})
    final = run_day(build_graph(checkpointer=InMemorySaver()), state, resolver=stop)
    (guard,) = [h for h in final["hitl"] if h["condition"] == "LOOP_GUARD"]
    assert guard["resolution"]["decision"] == "stop" and final["status"] == "escalated"
    assert len(final["route_history"]) == load_config()["loop_guard_max_steps"] + 2  # + human_review, finalize


def test_repeat_send_back_without_progress_fires_before_the_review_bound(monkeypatch):
    """With a looser review bound, a review that keeps failing the same unchanged brief is caught."""
    cfg = {**load_config(), "max_review_iterations": 10}
    monkeypatch.setattr(orchestrator, "load_config", lambda: cfg)
    monkeypatch.setattr(review, "load_config", lambda: cfg)
    state = initial_state("t", DAY, fault_injection={review.FAULT_ALWAYS_FAIL: True})
    final = run_day(build_graph(checkpointer=InMemorySaver()), state, resolver=stop)
    assert [h["condition"] for h in final["hitl"] if h["blocking"]] == ["LOOP_GUARD"]
    assert final["review_iterations"] == 2 and final["status"] == "escalated"
