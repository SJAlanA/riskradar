"""run.py commands beyond --day: scenario, pending/resolve, qa, replay and resume, demo."""

import pytest

import run
from src import memory
from src.data import archive
from src.graph import build_graph, pending

DAYS = archive.replay_days()
SANCTIONS = "demo/scenarios/scenario_6.json"  # a planted near-match that waits for a human, offline


@pytest.fixture(autouse=True)
def inprocess_tools(monkeypatch):
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")


def queue() -> list[dict]:
    return pending(build_graph(checkpointer=memory.get_checkpointer()))


def test_scenario_answers_its_resolutions_and_runs_the_followup(capsys):
    assert run.main(["--scenario", SANCTIONS]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0].startswith("2026-08-20 complete") and lines[1].startswith("2026-08-21 complete")
    assert queue() == []


def test_pending_then_resolve_resumes_the_day(capsys):
    with run.planted(True):
        assert run.main(["--day", "2026-08-20", "--run-id", "q"]) == 0
    assert "awaiting_human" in capsys.readouterr().out
    assert run.main(["--pending"]) == 0
    listed = capsys.readouterr().out
    (event,) = [item["event"] for item in queue()]
    assert event["event_id"] in listed and "SANCTIONS_MATCH" in listed
    assert run.main(["--resolve", event["event_id"], "--decision", "dismiss", "--by", "ana"]) == 1
    assert "note is required" in capsys.readouterr().err
    assert run.main(["--resolve", event["event_id"], "--decision", "dismiss", "--note", "other firm"]) == 0
    assert "Run resumed" in capsys.readouterr().out and queue() == []


def test_qa_answers_and_refuses(capsys):
    assert run.main(["--qa", "What if S04 is delayed three weeks?", "--as-of", "2026-08-04"]) == 0
    assert "revenue at risk is $" in capsys.readouterr().out
    assert run.main(["--qa", "Should I switch suppliers?", "--as-of", "2026-08-04"]) == 0
    assert "Risk Radar is decision support" in capsys.readouterr().out


def test_replay_then_resume_skips_finished_days(capsys):
    assert run.main(["--replay", "--from", DAYS[0], "--to", DAYS[1], "--run-id", "r"]) == 0
    assert "replay r: 2 days" in capsys.readouterr().out
    assert run.main(["--replay", "--resume", "r", "--to", DAYS[2]]) == 0
    assert "replay r: 1 days" in capsys.readouterr().out


def test_rerunning_a_finished_day_starts_it_fresh(capsys):
    run.main(["--day", DAYS[0], "--run-id", "again"])
    run.main(["--day", DAYS[0], "--run-id", "again"])
    graph = build_graph(checkpointer=memory.get_checkpointer())
    state = graph.get_state({"configurable": {"thread_id": f"again:{DAYS[0]}"}}).values
    assert state["route_history"] == ["fork", "risk", "briefing", "review", "finalize"]


def test_demo_runs_and_leaves_one_case_in_the_queue(capsys):
    assert run.main(["--demo"]) == 0
    out = capsys.readouterr().out
    for marker in ("Step 1.", "Step 2.", "Step 3.", "Step 4.", "(what_if, answered)", "(advice, refused)",
                   "press Resolve"):  # fmt: skip
        assert marker in out
    assert [item["thread_id"].split(":")[0] for item in queue()] == ["demo"]
    assert run.main(["--demo"]) == 0  # a second run resets the demo instead of reusing decisions
    assert len(queue()) == 1


@pytest.mark.parametrize(
    "argv",
    [[], ["--day", DAYS[0], "--replay"], ["--qa", "x"], ["--resolve", "H-1"], ["--day", "2020-01-01"]],
)
def test_bad_arguments_exit_2(argv):
    with pytest.raises(SystemExit) as exc:
        run.main(argv)
    assert exc.value.code == 2
