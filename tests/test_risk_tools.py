"""risk_tools: hand-computed cases, tier boundaries, argument errors and MCP stdio vs in-process parity."""

import json
from pathlib import Path

import pytest

from src.tools import risk_client
from src.tools.formulas import round_half_up
from src.tools.risk_client import ToolError, call_tool

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "evals/comms/hand_computed.json").read_text())["cases"]
FIXTURE = "tests/fixtures/inventory_mini.csv"


@pytest.fixture(autouse=True)
def inprocess(monkeypatch):
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")
    monkeypatch.setenv("RISKRADAR_INVENTORY_CSV", FIXTURE)


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_hand_computed_case(case):
    result = call_tool(case["tool"], **case["args"])
    assert result["value"] == case["expected"], case["working"]
    assert type(result["value"]) is type(case["expected"])
    assert result["inputs"] == case["args"] and result["tool"] == case["tool"]
    if "method_note" in case:
        assert result["method_note"] == case["method_note"]


def test_half_cases_differ_from_python_round():
    half = [c for c in CASES if "python_round" in c]
    assert len(half) >= 2
    for case in half:
        assert call_tool(case["tool"], **case["args"])["value"] != case["python_round"]
    assert round(0.25, 1) == 0.2 and round_half_up(0.25, 1) == 0.3


@pytest.mark.parametrize(
    "score, tier",
    [
        (0, "low"),
        (39, "low"),
        (40, "elevated"),
        (59, "elevated"),
        (60, "high"),
        (79, "high"),
        (80, "critical"),
        (100, "critical"),
    ],
)
def test_tier_boundaries(score, tier):
    assert call_tool("risk_tier", score=score)["value"] == tier


def test_formula_text_is_readable():
    result = call_tool("days_of_cover", on_hand_units=1200, in_transit_units=300, daily_usage_units=80)
    assert result["formula"] == "(1,200 + 300) / 80 = 18.8 days"
    assert result == {
        "value": 18.8,
        "formula": "(1,200 + 300) / 80 = 18.8 days",
        "tool": "days_of_cover",
        "inputs": {"on_hand_units": 1200, "in_transit_units": 300, "daily_usage_units": 80},
        "method_note": "",
    }


@pytest.mark.parametrize(
    "name, kwargs",
    [
        ("no_such_tool", {}),
        ("days_of_cover", {"on_hand_units": 1, "in_transit_units": 1}),
        ("days_of_cover", {"on_hand_units": 1, "in_transit_units": 1, "daily_usage_units": 1, "extra": 1}),
        ("days_of_cover", {"on_hand_units": "12", "in_transit_units": 1, "daily_usage_units": 1}),
        ("risk_tier", {"score": True}),
        (
            "risk_score",
            {"p_late": 0.1, "event_severity": 1, "match_confidence": 0.5, "days_of_cover": 1.0, "single_source": 1},
        ),
        (
            "risk_score",
            {"p_late": 1.5, "event_severity": 1, "match_confidence": 0.5, "days_of_cover": 1.0, "single_source": False},
        ),
        ("risk_tier", {"score": 101}),
        ("what_if_delay", {"supplier_id": "S99", "delay_days": 5, "as_of": "2026-08-03"}),
        ("what_if_delay", {"supplier_id": "S04", "delay_days": 5, "as_of": "2026-07-01"}),
    ],
)
def test_bad_calls_raise_tool_error(name, kwargs):
    with pytest.raises(ToolError):
        call_tool(name, **kwargs)


def test_what_if_never_looks_ahead():
    # the fixture has a huge stock row on 2026-08-04; as of 08-03 it must not be used
    assert (
        "inventory_date=2026-08-03"
        in call_tool("what_if_delay", supplier_id="S04", delay_days=21, as_of="2026-08-03")["method_note"]
    )


def test_calls_are_logged():
    before = len(risk_client.CALL_LOG)
    call_tool("risk_tier", score=10)
    assert risk_client.CALL_LOG[before:] and risk_client.CALL_LOG[-1]["tool"] == "risk_tier"
    assert risk_client.CALL_LOG[-1]["mode"] == "inprocess"


def test_mcp_stdio_matches_inprocess(monkeypatch):
    inprocess = [call_tool(c["tool"], **c["args"]) for c in CASES]
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "0")
    try:
        over_mcp = [call_tool(c["tool"], **c["args"]) for c in CASES]
        assert risk_client.CALL_LOG[-1]["mode"] == "mcp"
        with pytest.raises(ToolError):
            call_tool("risk_tier", score=101)  # rejected by the tool inside the server
    finally:
        risk_client.shutdown()
    for case, a, b in zip(CASES, inprocess, over_mcp, strict=True):
        assert a == b, case["id"]
        assert type(a["value"]) is type(b["value"]), case["id"]
