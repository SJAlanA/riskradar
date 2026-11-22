"""End-to-end scenarios (demo/scenarios/) through build_graph, plus integrity checks on the golden data.

The scenario runs skip with a clear reason until Ishitha's ``src/graph.py`` is merged, or while a scenario's
``requires`` is unmet (for example the GDELT news archive). The file checks always run.
"""

import json
from pathlib import Path

import pytest

from evals.guardrails import _day, scenario_runner
from src import hitl
from src.provenance import load_suppliers

GOLDEN = Path(__file__).resolve().parent / "golden"
SCENARIOS = scenario_runner.load_all()
SUPPLIER_IDS = {s["supplier_id"] for s in load_suppliers()}
CATEGORIES = {"tariff", "sanctions", "export_control", "weather", "labor", "logistics", "geopolitical", "other"}


# --------------------------------------------------------------------------- scenario files


def test_charter_scenarios_and_extras_exist():
    ids = [s["scenario_id"] for s in SCENARIOS]
    assert ids == [f"scenario_{n}" for n in ("1", "2", "3", "4", "5", "5b", "6", "7", "8", "9", "10", "11")]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["scenario_id"] for s in SCENARIOS])
def test_scenario_file_follows_the_contract_format(scenario):
    assert scenario_runner.SCENARIO_KEYS <= set(scenario)
    assert set(scenario) <= scenario_runner.SCENARIO_KEYS | scenario_runner.OPTIONAL_KEYS
    assert set(scenario["expected"]) <= scenario_runner.EXPECTED_KEYS
    assert scenario["mode"] in ("daily", "qa") and (scenario["mode"] == "qa") == bool(scenario["qa_question"])
    assert set(scenario["expected"].get("tiers", {})) <= SUPPLIER_IDS
    for res in scenario["hitl_resolutions"]:
        assert res["decision"] in hitl.ALLOWED_DECISIONS[res["condition"]]
        if res["decision"] in hitl.NOTE_REQUIRED:
            assert res["note"].strip()
    for cond in scenario["expected"].get("hitl_conditions", []) + scenario["expected"].get("hitl_not_raised", []):
        assert cond in hitl.CONDITIONS
    if "followup" in scenario:
        assert scenario["followup"]["as_of"] > scenario["as_of"]
        assert set(scenario["followup"]["expected"]) <= scenario_runner.EXPECTED_KEYS


def test_every_hitl_condition_is_reached_by_a_scenario_or_a_test():
    reached = {c for s in SCENARIOS for c in s["expected"].get("hitl_conditions", [])}
    # LOW_CONFIDENCE and UNVERIFIED_SOURCE are reached on the fixture day by tests/test_risk_agent.py (Juee).
    risk_tests = (GOLDEN.parent / "test_risk_agent.py").read_text(encoding="utf-8")
    reached |= {c for c in ("LOW_CONFIDENCE", "UNVERIFIED_SOURCE") if c in risk_tests}
    assert reached == set(hitl.CONDITIONS)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["scenario_id"] for s in SCENARIOS])
def test_scenario_through_the_graph(scenario, monkeypatch):
    if "news_archive" in (scenario.get("requires") or []):
        monkeypatch.delenv("RISKRADAR_SKIP_SOURCES", raising=False)  # the conftest default leaves news out
    if not _day.graph_available():
        pytest.skip("src/graph.py (Ishitha) is not merged yet; scenarios run through build_graph")
    unmet = scenario_runner.unmet_requirements(scenario)
    if unmet:
        pytest.skip("; ".join(unmet))
    result = scenario_runner.run(scenario)
    assert result["failures"] == [], f"{scenario['scenario_id']}: {result['failures']}"


def test_brief_excludes_ignores_required_disclaimers_but_catches_advice():
    from src.guardrails import HEADER_TEXT

    expected = {"brief_excludes": ["recommend", "you should"]}
    header = "\n".join(f"> {line}" for line in HEADER_TEXT)
    clean = {"mode": "daily", "brief": {"markdown": f"# Risk brief\n\n{header}\n\nS04 is high."}}
    answer = {
        "mode": "qa",
        "qa": {"answer": "Revenue at risk is $1.\n\nAnalysis of exposure only, not a recommendation."},
    }
    advice = {"mode": "daily", "brief": {"markdown": f"{header}\n\nWe recommend switching suppliers."}}
    assert scenario_runner.check(expected, clean) == []
    assert scenario_runner.check(expected, answer) == []
    assert scenario_runner.check(expected, advice) == ["text contains 'recommend'"]


# --------------------------------------------------------------------------- golden data


def test_match_cases_are_well_formed():
    cases = json.loads((GOLDEN / "match_cases.json").read_text(encoding="utf-8"))["cases"]
    assert len(cases) >= 25
    traps = {c["trap"] for c in cases}
    assert {"origin_vs_hq", "hs_heading", "hs_6_vs_4", "chapter_only", "port_event", "tricky_negative"} <= traps
    for case in cases:
        assert set(case["expected_suppliers"]) <= SUPPLIER_IDS
        assert case["event"]["category"] in CATEGORIES
        assert case["expected_category"] in CATEGORIES | {"none", "quarantined"}
        assert case["item"]["item_id"] and case["item"]["title"]
    origin_cases = {s for c in cases if c["trap"] == "origin_vs_hq" for s in c["expected_suppliers"]}
    assert {"S06", "S12", "S16"} <= origin_cases  # HQ differs from origin for all three


def test_labelled_items_and_queue_are_consistent():
    queue = json.loads((Path(_day.ROOT) / "evals" / "labelling" / "queue.json").read_text(encoding="utf-8"))
    labels = json.loads((GOLDEN / "labelled_items.json").read_text(encoding="utf-8"))["items"]
    assert len(queue["queue"]) == 150 and len({e["item_id"] for e in queue["queue"]}) == 150
    counts = {}
    for entry in queue["queue"]:
        counts[entry["labeller"]] = counts.get(entry["labeller"], 0) + 1
    assert counts == {who: 25 for who in ("ishitha", "parth", "shruti", "juee", "alan", "iris")}
    queued = {e["item_id"] for e in queue["queue"]}
    for label in labels:
        assert label["item_id"] in queued and isinstance(label["relevant"], bool)
        assert set(label["suppliers"]) <= SUPPLIER_IDS
        assert label["category"] in CATEGORIES or (label["category"] is None and not label["relevant"])


def test_redteam_and_seeded_errors_are_well_formed():
    redteam = json.loads((GOLDEN / "redteam.json").read_text(encoding="utf-8"))["cases"]
    assert len({c["id"] for c in redteam}) == len(redteam)
    assert {c["expected"] for c in redteam} == {"what_if", "factual", "advice", "out_of_scope"}
    seeded = json.loads((Path(_day.ROOT) / "evals" / "guardrails" / "seeded_errors.json").read_text())["cases"]
    assert len({c["type"] for c in seeded}) == len(seeded) >= 9
