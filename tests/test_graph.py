"""The compiled graph end to end on the first replay day (real agents plus the stand-in agents)."""

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import run
from src import graph as graph_mod
from src import hitl
from src.agents import intelligence, prediction, review
from src.data import archive
from src.graph import build_graph, run_day
from src.messages import send_back
from src.state import initial_state

DAY = archive.replay_days()[0]


@pytest.fixture(autouse=True)
def inprocess_tools(monkeypatch):
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")


def ran(state: dict) -> list[str]:
    return [n["node"] for n in state["node_log"]]


def test_full_day_runs_both_branches_and_joins_once():
    state = run_day(build_graph(checkpointer=InMemorySaver()), initial_state("t", DAY))
    nodes = ran(state)
    assert state["status"] == "complete" and state["errors"] == []
    assert nodes.count("intel_one") == 4 and nodes.count("prediction") == 1
    assert nodes.count("intel_aggregate") == 1 and nodes.count("branch_join") == 1
    for i, name in enumerate(nodes):
        if name in graph_mod.AGENT_NODES or name == "branch_join":
            assert nodes[i + 1] == "orchestrator", f"{name} did not return to the orchestrator"
    assert state["route_history"] == ["fork", "risk", "briefing", "review", "finalize"]
    assert all(n["ok"] for n in state["node_log"]) and all(isinstance(n["ms"], int) for n in state["node_log"])
    assert state["outputs"]["brief_md"].endswith("brief.md")


def test_send_back_to_intelligence_reruns_the_whole_fork(monkeypatch):
    real = review.run

    def picky(state):
        if state["revision"] == 0:
            out = real(state)
            out["review"]["passed"] = False
            out["handoffs"] = send_back("review", "intelligence", "check citations", issue_codes=["misquote"])[
                "handoffs"
            ]
            return out
        return real(state)

    monkeypatch.setattr(review, "run", picky)
    state = run_day(build_graph(checkpointer=InMemorySaver()), initial_state("t", DAY))
    nodes = ran(state)
    assert state["status"] == "complete" and state["revision"] == 1
    assert nodes.count("intel_aggregate") == 2 and nodes.count("prediction") == 2 and nodes.count("branch_join") == 2
    assert state["route_history"].count("fork") == 2 and state["rerun"] == []


def test_hitl_from_two_parallel_branches_in_one_superstep(monkeypatch):
    real_one, real_pred = intelligence.run_one, prediction.run

    def one(payload):
        out = real_one(payload)
        if payload["source"] == "news":
            out["hitl"] = [*out.get("hitl", []), *hitl.raise_hitl(payload, "PROMPT_INJECTION", "E-x", "test",
                                                                  "intelligence", "injection:a")["hitl"]]  # fmt: skip
        return out

    def pred(state):
        return {**real_pred(state), **hitl.raise_hitl(state, "PROMPT_INJECTION", "E-y", "test", "prediction",
                                                      "injection:b")}  # fmt: skip

    monkeypatch.setattr(intelligence, "run_one", one)
    monkeypatch.setattr(prediction, "run", pred)
    state = run_day(build_graph(checkpointer=InMemorySaver()), initial_state("t", DAY))
    raised = {h["raised_by"] for h in state["hitl"] if h["condition"] == "PROMPT_INJECTION"}
    assert {"intelligence", "prediction"} <= raised and state["errors"] == []


def test_cli_day_writes_outputs_and_a_summary_line(capsys, isolated_state):
    assert run.main(["--day", DAY, "--run-id", "cli"]) == 0
    line = capsys.readouterr().out.strip()
    assert line.startswith(f"{DAY} complete:") and "review passes 1" in line
    folder = isolated_state / "outputs" / "cli" / DAY
    assert {p.name for p in folder.iterdir()} == {"brief.md", "brief.html", "audit.json"}
    assert "Decision support only." in (folder / "brief.md").read_text()


def test_cli_rejects_a_day_outside_the_replay_window():
    with pytest.raises(SystemExit) as exc:
        run.main(["--day", "2020-01-01"])
    assert exc.value.code == 2
