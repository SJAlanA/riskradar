"""The eval harness records honest numbers: the replay audit reads the brief as Review checked it, failure
files carry their commit and mode, and each eval's environment changes are undone."""

import json
import os

from evals import run_all
from evals.guardrails import _day, replay_audit_eval
from evals.security import _common
from src import guardrails


def test_replay_audit_ignores_source_links_and_markdown_escapes_only():
    saved = (
        '- "Typhoon hits Taiwan &amp; China ports \\*again\\*" [[E-1]] '
        "[Source](<https://example.com:443/news/2026/07/15/story-4224606>)\n"
        "Exposure rose by 412000 dollars.\n"
    )
    text = replay_audit_eval.reviewed_text(saved)
    assert guardrails.event_markers(text) == [("Typhoon hits Taiwan & China ports *again*", "E-1")]
    assert guardrails.untagged_numbers(text) == ["412000"]  # a real untagged number is still caught


def test_failure_files_carry_commit_mode_and_seed(tmp_path, monkeypatch):
    for module in (_day, _common):
        monkeypatch.setattr(module, "RESULTS", tmp_path)
        module.write_failures("first", [{"id": 1}])
        path = module.write_failures("second", [])
        data = json.loads(path.read_text(encoding="utf-8"))
        assert {"git_commit", "timestamp", "mode", "seed"} <= set(data)
        assert data["first"] == [{"id": 1}] and data["second"] == []


def test_an_eval_cannot_leak_environment_into_the_next(monkeypatch):
    monkeypatch.delenv("RISKRADAR_INVENTORY_CSV", raising=False)
    saved = dict(os.environ)
    os.environ["RISKRADAR_INVENTORY_CSV"] = "fixture.csv"  # what the comms evals used to leave behind
    run_all._restore(saved)
    assert "RISKRADAR_INVENTORY_CSV" not in os.environ and dict(os.environ) == saved
