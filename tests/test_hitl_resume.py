"""A day pauses on CRITICAL_RISK, the process restarts on the same checkpoint DB, and the day resumes.

Offline no supplier reaches critical, so the Risk agent's real output is wrapped to raise a
``CRITICAL_RISK`` for S04 (a test fixture, never used by the product).
"""

import pytest

from src import hitl, memory
from src.agents import risk
from src.data import archive
from src.graph import build_graph, pending, resolve, run_day
from src.state import initial_state

DAY, NEXT = archive.replay_days()[:2]


@pytest.fixture(autouse=True)
def planted_critical(monkeypatch):
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")
    real = risk.run

    def with_critical(state):
        out = real(state)
        if state["as_of"] == DAY:
            out["hitl"] = [*out["hitl"], *hitl.raise_hitl(state, "CRITICAL_RISK", "S04", "S04 reached critical (test)",
                                                          "risk", "critical:S04:16")["hitl"]]  # fmt: skip
        return out

    monkeypatch.setattr(risk, "run", with_critical)


def fresh_graph():
    """What a restarted process builds: a new checkpointer object on the same CHECKPOINT_DB."""
    return build_graph(checkpointer=memory.get_checkpointer())


def test_pause_restart_resume_and_the_next_day_runs_meanwhile():
    paused = run_day(fresh_graph(), initial_state("r", DAY))
    assert paused["status"] == "awaiting_human" and paused["route_history"][-1] == "human_review"

    restarted = fresh_graph()
    nxt = run_day(restarted, initial_state("r", NEXT))
    assert nxt["status"] == "complete"  # a day waiting on a human does not block the next one

    (waiting,) = pending(restarted)
    assert waiting["thread_id"] == f"r:{DAY}" and waiting["event"]["condition"] == "CRITICAL_RISK"
    payload = {"event_id": waiting["event"]["event_id"], "decision": "approve", "note": "", "resolved_by": "ana",
               "updates": {}}  # fmt: skip
    result = resolve(fresh_graph(), waiting["thread_id"], payload)
    assert result["ok"] and result["waiting"] is None
    assert result["state"]["status"] == "complete"
    assert result["state"]["route_history"][-3:] == ["briefing", "review", "finalize"]
    assert pending(fresh_graph()) == []


def test_a_rejected_decision_keeps_the_day_paused_with_the_reason():
    run_day(fresh_graph(), initial_state("r", DAY))
    (waiting,) = pending(fresh_graph())
    bad = {"event_id": waiting["event"]["event_id"], "decision": "dismiss", "note": "x", "resolved_by": "ana",
           "updates": {}}  # fmt: skip
    result = resolve(fresh_graph(), waiting["thread_id"], bad)
    assert not result["ok"] and "not allowed" in result["error"]
    assert result["state"]["status"] == "awaiting_human"
    stop = {**bad, "decision": "stop", "note": ""}
    assert "note is required" in resolve(fresh_graph(), waiting["thread_id"], stop)["error"]
    stop["note"] = "withhold until confirmed"
    assert resolve(fresh_graph(), waiting["thread_id"], stop)["state"]["status"] == "escalated"
