import pytest

from src import guardrails, llm
from src.provenance import make_claim_id, record, source_ref
from src.state import initial_state
from src.tools.formulas import risk_score

DAY = "2026-08-04"


@pytest.fixture
def briefing_day(monkeypatch, tmp_path):
    monkeypatch.setenv("RISKRADAR_OFFLINE", "1")
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("RISKRADAR_OUTPUT_DIR", str(tmp_path / "outputs"))
    claim_id = make_claim_id(DAY, "S04", "risk_score")
    cite = source_ref("news", "demo", "https://example.com/a?ref=12", DAY, "Port <b>closure</b> began")
    result = risk_score(0.9, 3, 0.8, 5, True)
    claim = record(result["value"], "score", result, [cite], "risk", DAY, 0, claim_id=claim_id)
    return initial_state(
        "test-brief",
        DAY,
        assessments={
            "S04": {
                "supplier_id": "S04",
                "tier": "elevated",
                "trend": "up",
                "claim_ids": [claim_id],
                "driving_events": ["E-demo"],
            }
        },
        events={"E-demo": {"event_id": "E-demo", "citations": [cite]}},
        provenance={claim_id: claim},
    )


def test_brief_claims_and_html_sources(briefing_day):
    from pathlib import Path

    from src.agents import briefing
    from src.brief.render import render_outputs

    updates = briefing.run(briefing_day)
    draft = updates["brief"]["markdown"]
    assert all(line in draft for line in guardrails.HEADER_TEXT)
    assert not guardrails.untagged_numbers(draft)
    assert not guardrails.contains_advice(draft)
    assert guardrails.event_markers(draft) == [("Port <b>closure</b> began", "E-demo")]
    claims = {**briefing_day["provenance"], **updates["provenance"]}
    assert {claim for _, claim in guardrails.claim_markers(draft)} <= claims.keys()
    files = render_outputs({**briefing_day, "brief": updates["brief"], "provenance": claims, "status": "complete"})
    html = Path(files["brief_html"]).read_text()
    assert "Formula" in html and "example.com/a?ref=12" in html and 'href="#claim-' in html
    assert "Port &lt;b&gt;closure&lt;/b&gt;" in html and "Port <b>closure" not in html
    markdown = Path(files["brief_md"]).read_text()
    assert "https://example.com/a?ref=12" in markdown
    assert f"> {guardrails.HEADER_TEXT[0]}" in markdown


def test_quiet_and_withheld_variants(briefing_day):
    from pathlib import Path

    from src.agents import briefing
    from src.brief.render import render_outputs

    day = {**briefing_day, "quiet_day": True, "previous": {"as_of": "2026-08-03", "summary": "Prior headline"}}
    assert "Quiet day" in briefing.run(day)["brief"]["markdown"]
    stopped = {
        **day,
        "status": "escalated",
        "hitl": [{"event_id": "H-test", "condition": "CRITICAL_RISK", "resolution": {"decision": "stop"}}],
    }
    files = render_outputs(stopped)
    body = Path(files["brief_md"]).read_text()
    assert "Results withheld" in body and "CRITICAL_RISK" in body


@pytest.mark.parametrize("configured_dir", [None, "custom/reports"])
def test_dashboard_serves_brief_from_relative_output_directory(briefing_day, monkeypatch, tmp_path, configured_dir):
    from pathlib import Path

    from src.agents import briefing
    from src.brief.render import render_outputs
    from src.dashboard import create_app

    monkeypatch.chdir(tmp_path)
    if configured_dir is None:
        monkeypatch.delenv("RISKRADAR_OUTPUT_DIR")
    else:
        monkeypatch.setenv("RISKRADAR_OUTPUT_DIR", configured_dir)
    update = briefing.run(briefing_day)
    files = render_outputs(
        {
            **briefing_day,
            "brief": update["brief"],
            "provenance": {**briefing_day["provenance"], **update["provenance"]},
            "status": "complete",
        }
    )

    assert Path(files["brief_html"]).is_file()
    with create_app().test_client() as client:
        response = client.get(f"/runs/{briefing_day['run_id']}/{DAY}/brief.html")
        assert response.status_code == 200
        assert b'<a href="#claim-' in response.data and b"<dt>Formula</dt>" in response.data


def test_dropped_marker_falls_back_to_template(briefing_day, monkeypatch):
    from src.agents import briefing

    original = llm.invoke

    def bad_draft(*args, **kwargs):
        _, usage = original(*args, **kwargs)
        return "Someone wrote a brief without the claims.", usage

    monkeypatch.setattr(llm, "invoke", bad_draft)
    update = briefing.run(briefing_day)
    assert guardrails.claim_markers(update["brief"]["markdown"])
    assert update["token_log"][0]["fallback_reason"] == "post_check_failed"


def test_fault_only_fires_on_first_pass(briefing_day):
    from src.agents import briefing

    injected = {**briefing_day, "fault_injection": {"briefing.unsourced_number": True}}
    assert guardrails.untagged_numbers(briefing.run(injected)["brief"]["markdown"])
    assert not guardrails.untagged_numbers(briefing.run({**injected, "revision": 1})["brief"]["markdown"])


def test_unchanged_send_back_retains_existing_provenance(briefing_day):
    from src.agents import briefing

    first = briefing.run(briefing_day)
    revised = briefing.run(
        {
            **briefing_day,
            "brief": first["brief"],
            "provenance": {**briefing_day["provenance"], **first["provenance"]},
            "revision": 1,
        }
    )

    assert revised["brief"] == first["brief"]
    assert revised["provenance"] == {}


def test_send_back_refreshes_count_inputs_even_when_display_is_unchanged(briefing_day):
    from src.agents import briefing

    quiet_day = {
        **briefing_day,
        "quiet_day": True,
        "previous": {"as_of": "2026-08-03", "assessments": {"S04": {"tier": "elevated"}}},
    }
    first = briefing.run(quiet_day)
    revised = briefing.run(
        {
            **quiet_day,
            "brief": first["brief"],
            "previous": {**quiet_day["previous"], "assessments": {"S05": {"tier": "elevated"}}},
            "provenance": {**quiet_day["provenance"], **first["provenance"]},
            "revision": 1,
        }
    )

    flagged = make_claim_id(DAY, "brief", "flagged_suppliers")
    priority = make_claim_id(DAY, "brief", "priority_suppliers")
    assert revised["brief"] == first["brief"]
    assert revised["provenance"][flagged]["inputs"]["item_ids"] == ["S05"]
    assert revised["provenance"][flagged]["revision"] == 1
    assert priority not in revised["provenance"]
