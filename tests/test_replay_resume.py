import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from src import memory
from src.data.archive import replay_days
from src.state import RiskRadarState


@pytest.fixture(autouse=True)
def replay_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("CHECKPOINT_DB", str(tmp_path / "checkpoints.sqlite"))


def _replay_graph(crash=False, pause_on=None):
    graph = StateGraph(RiskRadarState)

    def first(state):
        return {"node_log": [{"node": "first"}]}

    def last(state):
        if crash:
            raise RuntimeError("simulated stop")
        if state["as_of"] == pause_on:
            interrupt({"type": "hitl", "event": {"event_id": "H-pending"}})
        return {"status": "complete", "node_log": [{"node": "last"}]}

    graph.add_node("first", first)
    graph.add_node("last", last)
    graph.add_edge(START, "first")
    graph.add_edge("first", "last")
    graph.add_edge("last", END)
    return graph.compile(checkpointer=memory.get_checkpointer())


def test_resume_continues_after_five_days(capsys):
    from src.replay import run_replay

    days = replay_days()[:7]

    def stop_after_five(state):
        if state["as_of"] == days[4]:
            raise RuntimeError("simulated stop")

    with pytest.raises(RuntimeError, match="simulated stop"):
        run_replay("r", days[0], days[-1], graph=_replay_graph(), on_day=stop_after_five)
    finals = run_replay("r", resume=True, graph=_replay_graph())
    assert [state["as_of"] for state in finals] == days[5:]
    assert len(memory.list_runs()) == 7
    assert "5 of 7 days done" in capsys.readouterr().out


def test_resume_reuses_midday_checkpoint():
    from src.replay import run_replay

    day = replay_days()[0]
    with pytest.raises(RuntimeError, match="simulated stop"):
        run_replay("r", day, day, graph=_replay_graph(crash=True))
    (state,) = run_replay("r", resume=True, graph=_replay_graph())
    assert [row["node"] for row in state["node_log"]] == ["first", "last"]


def test_pending_day_keeps_checkpoint_and_next_day_runs():
    from src.replay import run_replay

    first, second = replay_days()[:2]
    states = run_replay("r", first, second, graph=_replay_graph(pause_on=first))
    assert [state["status"] for state in states] == ["awaiting_human", "complete"]
    assert run_replay("r", resume=True, graph=_replay_graph(pause_on=first)) == []
    assert "1 item waiting for review" in memory.resume_summary("r")


def test_full_graph_replay_resume_keeps_outputs_and_finished_nodes(monkeypatch, tmp_path, capsys):
    from pathlib import Path

    graph_module = pytest.importorskip("src.graph")
    from src.replay import run_replay
    from src.state import initial_state

    monkeypatch.setenv("RISKRADAR_OFFLINE", "1")
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")
    monkeypatch.setenv("RISKRADAR_OUTPUT_DIR", str(tmp_path / "outputs"))
    first, second = replay_days()[:2]
    graph = graph_module.build_graph(checkpointer=memory.get_checkpointer())
    (published,) = run_replay("iris-crash", first, first, graph=graph)
    earlier = Path(published["outputs"]["audit"])
    original = earlier.read_bytes()
    cfg = graph_module.day_config(f"iris-crash:{second}")
    with pytest.raises(graph_module.SimulatedCrash):
        graph.invoke(initial_state("iris-crash", second, fault_injection={"crash_before": "briefing"}), cfg)
    crashed = graph.get_state(cfg).values
    graph.update_state(cfg, {"fault_injection": {}})
    graph.checkpointer.conn.close()

    graph = graph_module.build_graph(checkpointer=memory.get_checkpointer())
    try:
        (finished,) = run_replay("iris-crash", first, second, resume=True, graph=graph)
        nodes = finished["node_log"]
        assert nodes[: len(crashed["node_log"])] == crashed["node_log"]
        assert sum(row["node"] == "intel_aggregate" for row in nodes) == 1
        assert finished["status"] in {"complete", "quiet"}
        assert earlier.read_bytes() == original
        assert "1 of 1 days done" in capsys.readouterr().out
    finally:
        graph.checkpointer.conn.close()
