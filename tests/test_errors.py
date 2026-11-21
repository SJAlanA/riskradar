"""An agent exception ends that day ``escalated`` and the replay carries on; SimulatedCrash is not caught."""

from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from src.agents import risk
from src.data import archive
from src.graph import SimulatedCrash, build_graph, day_config, run_day, thread_id
from src.state import initial_state

DAY, NEXT = archive.replay_days()[:2]


@pytest.fixture(autouse=True)
def inprocess_tools(monkeypatch):
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")


def test_a_crashing_agent_escalates_the_day_and_the_next_day_runs(monkeypatch):
    real = risk.run

    def flaky(state):
        if state["as_of"] == DAY:
            raise ValueError("inventory file unreadable")
        return real(state)

    monkeypatch.setattr(risk, "run", flaky)
    graph = build_graph(checkpointer=InMemorySaver())
    first = run_day(graph, initial_state("t", DAY))
    assert first["status"] == "escalated"
    assert first["errors"][0]["node"] == "risk" and "inventory file unreadable" in first["errors"][0]["error"]
    assert {"node": "risk", "ok": False} in [{"node": n["node"], "ok": n["ok"]} for n in first["node_log"]]
    assert "Results withheld" in Path(first["outputs"]["brief_md"]).read_text()
    assert run_day(graph, initial_state("t", NEXT))["status"] == "complete"


def test_simulated_crash_resumes_from_the_checkpoint_without_redoing_finished_nodes():
    graph = build_graph(checkpointer=InMemorySaver())
    config = day_config(thread_id("t", DAY))
    with pytest.raises(SimulatedCrash):
        graph.invoke(initial_state("t", DAY, fault_injection={"crash_before": "risk"}), config)
    graph.update_state(config, {"fault_injection": {}})
    graph.invoke(None, config)
    final = graph.get_state(config).values
    nodes = [n["node"] for n in final["node_log"]]
    assert final["status"] == "complete"
    assert nodes.count("intel_aggregate") == 1 and nodes.count("prediction") == 1 and nodes.count("risk") == 1
