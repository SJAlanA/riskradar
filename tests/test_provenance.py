"""src/provenance.py and the company data it loads."""

import json

import pytest

from src.provenance import (
    direct_input_record,
    format_value,
    load_config,
    load_suppliers,
    lookup_claim,
    make_claim_id,
    record,
    source_ref,
)

DAY = "2026-08-03"
TOOL_RESULT = {
    "value": 18.8,
    "tool": "days_of_cover",
    "formula": "(1,200 + 300) / 80 = 18.8 days",
    "inputs": {"on_hand_units": 1200, "in_transit_units": 300, "daily_usage_units": 80},
    "method_note": "",
}


def test_suppliers_match_contract():
    suppliers = load_suppliers()
    assert [s["supplier_id"] for s in suppliers] == [f"S{i:02d}" for i in range(1, 21)]
    traps = {s["supplier_id"]: (s["country"], s["hq_country"]) for s in suppliers if s["country"] != s["hq_country"]}
    assert traps == {"S06": ("TW", "US"), "S12": ("MY", "DE"), "S16": ("MX", "US")}
    assert {s["supplier_id"] for s in suppliers if s["single_source"]} == {"S01", "S04", "S06", "S12", "S15"}
    assert sum(s["revenue_dependency_usd"] for s in suppliers) > 48_000_000
    assert all(len(s["hs_code"]) == 6 and s["hs_code"].isdigit() for s in suppliers)
    assert all(-90 <= s["lat"] <= 90 and -180 <= s["lon"] <= 180 for s in suppliers)


def test_config_values_and_copy_safety():
    cfg = load_config()
    assert cfg["tiers"] == {"low": 0, "elevated": 40, "high": 60, "critical": 80}
    assert cfg["llm"]["max_tokens"]["brief"] == 16000
    cfg["tiers"]["critical"] = 1
    assert load_config()["tiers"]["critical"] == 80


def test_claim_ids():
    assert make_claim_id(DAY, "S04", "revenue_at_risk") == "C-2026-08-03-S04-revenue_at_risk"
    with pytest.raises(ValueError):
        make_claim_id(DAY, "S04|x", "risk_score")


def test_record_is_plain_json_and_complete():
    rec = record(
        18.8,
        "days",
        TOOL_RESULT,
        [source_ref("inventory", "S04:2026-08-03")],
        "risk",
        DAY,
        1,
        claim_id=make_claim_id(DAY, "S04", "days_of_cover"),
    )
    assert rec["tool"] == "days_of_cover" and rec["inputs"] == TOOL_RESULT["inputs"] and rec["revision"] == 1
    assert rec["sources"][0]["kind"] == "inventory" and rec["at"]
    json.dumps(rec)
    with pytest.raises(ValueError):
        record(1, "furlongs", TOOL_RESULT, [], "risk", DAY, 0, claim_id="C-x")
    with pytest.raises(ValueError):
        source_ref("rumour", "x")


@pytest.mark.parametrize(
    "value, unit, shown",
    [
        (412000, "usd", "$412,000"),
        (412000.5, "usd", "$412,001"),
        (18.75, "days", "18.8 days"),
        (999.0, "days", "999.0 days"),
        (0.425, "prob", "0.43"),
        (0.4, "prob", "0.40"),
        (72, "score", "72"),
        ("high", "tier", "high"),
        (3, "count", "3"),
    ],
)
def test_format_value(value, unit, shown):
    assert format_value({"value": value, "unit": unit}) == shown


def test_direct_input_record():
    rec = direct_input_record(21, "days", "delay_days", DAY)
    assert rec["claim_id"] == "C-2026-08-03-qa-delay_days" and rec["tool"] == "direct_input"
    assert rec["sources"][0]["kind"] == "user_input" and "typed by the user" in rec["formula"]


def test_lookup_claim_falls_back_to_previous_day():
    today, yesterday = {"value": 1, "unit": "count"}, {"value": 2, "unit": "count"}
    state = {"provenance": {"C-a": today}, "previous": {"provenance": {"C-a": yesterday, "C-b": yesterday}}}
    assert lookup_claim(state, "C-a") is today
    assert lookup_claim(state, "C-b") is yesterday
    assert lookup_claim(state, "C-c") is None and lookup_claim({}, "C-a") is None
