import pytest

from src import memory
from src.provenance import source_ref


@pytest.fixture(autouse=True)
def isolated_memory(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("CHECKPOINT_DB", str(tmp_path / "checkpoint.sqlite"))


def test_registry_merges_sources_without_looking_ahead():
    first = source_ref("news", "first", url="https://one.example/report", published_at="2026-08-03")
    second = source_ref("news", "second", url="https://two.example/report", published_at="2026-08-20")
    event = {"event_id": "E-test", "as_of": "2026-08-03", "effective_date": "2026-08-20", "citations": [first]}
    assert memory.register_events("r", [event], "2026-08-03") == {"E-test": "new"}
    newer = {**event, "as_of": "2026-08-20", "citations": [second]}
    assert memory.register_events("r", [newer], "2026-08-20") == {"E-test": "seen"}
    (merged,) = memory.active_events("r", "2026-08-20")
    assert {ref["url"] for ref in merged["citations"]} == {first["url"], second["url"]}
    assert memory.active_events("r", "2026-08-19")[0]["citations"] == [first]
    assert memory.active_events("other", "2026-08-20") == []


def test_recalling_an_event_does_not_refresh_its_last_seen_date():
    event = {"event_id": "E-test", "as_of": "2026-07-01", "citations": []}
    assert memory.register_events("r", [event], "2026-07-01") == {"E-test": "new"}
    assert memory.register_events("r", [{**event, "revision": 1}], "2026-07-01") == {"E-test": "new"}
    recalled = memory.active_events("r", "2026-08-14")
    assert recalled
    assert memory.register_events("r", recalled, "2026-08-14") == {"E-test": "seen"}
    assert memory.active_events("r", "2026-08-16") == []


def test_alert_repeats_are_suppressed_until_tier_rise_or_elapsed_window():
    memory.record_alerts("r", {"S04": {"tier": "elevated"}}, "2026-08-01")
    assert not memory.should_alert("r", "S04", "elevated", "2026-08-02")
    assert memory.should_alert("r", "S04", "high", "2026-08-02")
    memory.record_alerts("r", {"S04": {"tier": "elevated", "suppressed": True}}, "2026-08-07")
    assert memory.should_alert("r", "S04", "elevated", "2026-08-08")
    assert memory.should_alert("other", "S04", "elevated", "2026-08-02")


def test_decision_retries_are_idempotent_and_scoped():
    event = {
        "event_id": "H-test",
        "condition": "SANCTIONS_MATCH",
        "subject": "S04",
        "as_of": "2026-08-01",
        "evidence_key": "sanctions:S04:example",
        "resolution": {"decision": "dismiss"},
    }
    memory.record_decision("r", event)
    memory.record_decision("r", event)
    (decision,) = memory.lookup_decisions("r", subject="S04", evidence_key=event["evidence_key"])
    assert decision["decision"] == "dismiss"
    assert memory.lookup_decisions("other", evidence_key=event["evidence_key"]) == []


def test_previous_results_skips_unfinished_and_future_days():
    memory.save_day("r", "2026-08-01", {"status": "complete", "headline": "Earlier alert"})
    memory.save_day("r", "2026-08-02", {"status": "quiet", "headline": "word " * 180, "assessments": {"S04": {}}})
    memory.save_day("r", "2026-08-03", {"status": "awaiting_human", "headline": "Pending"})
    memory.save_day("r", "2026-08-04", {"status": "complete", "headline": "Future"})
    saved = memory.previous_results("r", "2026-08-04")
    assert saved["as_of"] == "2026-08-02"
    assert saved["assessments"] == {"S04": {}}
    assert 0 < len(saved["summary"].split()) <= 150
    assert "Pending" not in saved["summary"] and "Future" not in saved["summary"]
    assert memory.previous_results("other", "2026-08-04") == {}


def test_rolling_summary_collapses_repeated_headlines():
    for day in ("2026-08-01", "2026-08-02", "2026-08-03"):
        memory.save_day("r", day, {"status": "complete", "headline": "No suppliers at high or critical"})
    summary = memory.previous_results("r", "2026-08-04")["summary"]
    assert summary == "No suppliers at high or critical"


def test_withheld_day_does_not_suppress_a_later_public_alert():
    memory.record_alerts("r", {"S04": {"tier": "high"}}, "2026-08-01")
    memory.save_day("r", "2026-08-01", {"status": "escalated"})
    assert memory.should_alert("r", "S04", "high", "2026-08-02")


def test_quarantined_event_is_kept_in_registry_but_never_recalled_by_intelligence():
    event = {"event_id": "E-quarantine", "as_of": "2026-08-01", "quarantined": True}
    memory.register_events("r", [event], "2026-08-01")
    assert [e["event_id"] for e in memory.registry_events("r", "2026-08-02")] == ["E-quarantine"]
    assert memory.active_events("r", "2026-08-02") == []
