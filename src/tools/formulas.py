"""Pure, deterministic formulas behind every risk_tools tool (contract section 8).

Each tool returns ``{"value", "formula", "inputs", "tool", "method_note"}``. ``inputs`` echoes the exact
keyword arguments, so Review can re-run ``call_tool(tool, **inputs)`` and compare. Arithmetic is done
in ``Decimal`` and rounded half-up, so hand-computed .5 cases match. Weights, horizon, tiers, the cover
cap and delay days come from ``data/company/config.json``.
"""

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from src import provenance
from src.tools import inventory

SINGLE_SOURCE_BONUS = 5
SCORE_CAP = 100
NOTE_ZERO_USAGE = "zero usage, capped"
NOTE_NEGATIVE = "negative inventory"
NOTE_CAPPED = "above the cap, capped"


def round_half_up(value: float, ndigits: int = 0) -> float:
    """Round half away from zero (2.5 -> 3, 0.125 -> 0.13), unlike Python's half-to-even round().

    Goes through ``str(value)`` so binary noise (e.g. 2.675 stored as 2.67499...) does not flip the result.
    """
    quantum = Decimal(1).scaleb(-ndigits)
    return float(Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP))


def _d(name: str, value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"{name} must be a number, got {value!r}")
    return Decimal(str(value))


def _check_range(name: str, value: Decimal, low: float, high: float | None = None) -> None:
    if value < Decimal(str(low)) or (high is not None and value > Decimal(str(high))):
        raise ValueError(f"{name} must be in [{low}, {high if high is not None else 'inf'}], got {value}")


def _num(value: Any) -> str:
    """Human-readable number with thousands separators, as given (1200 -> 1,200; 4.0 -> 4.0)."""
    return f"{value:,}"


def _result(tool: str, value: Any, formula: str, inputs: dict, note: str = "") -> dict:
    return {"value": value, "formula": formula, "inputs": inputs, "tool": tool, "method_note": note}


def days_of_cover(on_hand_units: int | float, in_transit_units: int | float, daily_usage_units: int | float) -> dict:
    """(on hand + in transit) / daily usage, 1 decimal. Zero usage or above the cap -> cap; negative stock -> 0.0."""
    inputs = {
        "on_hand_units": on_hand_units,
        "in_transit_units": in_transit_units,
        "daily_usage_units": daily_usage_units,
    }
    on_hand, transit, usage = (_d(k, v) for k, v in inputs.items())
    cap = provenance.load_config()["days_of_cover_cap"]
    expr = f"({_num(on_hand_units)} + {_num(in_transit_units)}) / {_num(daily_usage_units)}"
    if on_hand < 0 or transit < 0:
        return _result("days_of_cover", 0.0, f"{expr}: negative inventory, set to 0.0 days", inputs, NOTE_NEGATIVE)
    if usage <= 0:
        return _result(
            "days_of_cover", float(cap), f"{expr}: zero usage, capped at {_num(cap)} days", inputs, NOTE_ZERO_USAGE
        )
    days = round_half_up((on_hand + transit) / usage, 1)
    if days > cap:
        return _result(
            "days_of_cover", float(cap), f"{expr} = {days:,} days, capped at {_num(cap)} days", inputs, NOTE_CAPPED
        )
    return _result("days_of_cover", days, f"{expr} = {days:,} days", inputs)


def revenue_at_risk(
    revenue_dependency_usd: int | float,
    expected_delay_days: int | float,
    days_of_cover: int | float,
    probability: int | float,
) -> dict:
    """revenue_dependency / 365 x max(0, delay - cover) x probability, rounded half-up to whole dollars."""
    inputs = {
        "revenue_dependency_usd": revenue_dependency_usd,
        "expected_delay_days": expected_delay_days,
        "days_of_cover": days_of_cover,
        "probability": probability,
    }
    dep, delay, cover, prob = (_d(k, v) for k, v in inputs.items())
    _check_range("revenue_dependency_usd", dep, 0)
    _check_range("expected_delay_days", delay, 0)
    _check_range("days_of_cover", cover, 0)
    _check_range("probability", prob, 0, 1)
    value = int(round_half_up(dep / 365 * max(Decimal(0), delay - cover) * prob))
    formula = (
        f"{_num(revenue_dependency_usd)} / 365 × max(0, {_num(expected_delay_days)} - {_num(days_of_cover)})"
        f" × {_num(probability)} = ${value:,}"
    )
    return _result("revenue_at_risk", value, formula, inputs)


def risk_score(
    p_late: int | float,
    event_severity: int | float,
    match_confidence: int | float,
    days_of_cover: int | float,
    single_source: bool,
) -> dict:
    """100 x (w_p p_late + w_e severity/5 x confidence + w_c max(0, 1 - cover/horizon)), +5 single source, cap 100."""
    inputs = {
        "p_late": p_late,
        "event_severity": event_severity,
        "match_confidence": match_confidence,
        "days_of_cover": days_of_cover,
        "single_source": single_source,
    }
    if not isinstance(single_source, bool):
        raise TypeError(f"single_source must be true or false, got {single_source!r}")
    p, sev, conf, cover = (_d(k, inputs[k]) for k in ("p_late", "event_severity", "match_confidence", "days_of_cover"))
    _check_range("p_late", p, 0, 1)
    _check_range("event_severity", sev, 0, 5)
    _check_range("match_confidence", conf, 0, 1)
    _check_range("days_of_cover", cover, 0)
    cfg = provenance.load_config()
    w = {k: Decimal(str(v)) for k, v in cfg["risk_weights"].items()}
    horizon = Decimal(str(cfg["cover_horizon_days"]))
    raw = 100 * (w["p_late"] * p + w["event"] * sev / 5 * conf + w["cover"] * max(Decimal(0), 1 - cover / horizon))
    base = int(round_half_up(raw))
    total = base + (SINGLE_SOURCE_BONUS if single_source else 0)
    value = min(total, SCORE_CAP)
    formula = (
        f"100 × ({cfg['risk_weights']['p_late']} × {_num(p_late)}"
        f" + {cfg['risk_weights']['event']} × {_num(event_severity)}/5 × {_num(match_confidence)}"
        f" + {cfg['risk_weights']['cover']} × max(0, 1 - {_num(days_of_cover)}/{cfg['cover_horizon_days']}))"
        f" = {base}"
    )
    if single_source:
        formula += f", +{SINGLE_SOURCE_BONUS} single source = {total}"
    if total > SCORE_CAP:
        formula += f", capped at {SCORE_CAP}"
    return _result("risk_score", value, formula, inputs, "capped" if total > SCORE_CAP else "")


def risk_tier(score: int | float) -> dict:
    """The highest tier in ``config.tiers`` whose threshold is <= score."""
    _check_range("score", _d("score", score), 0, SCORE_CAP)
    tiers = sorted(provenance.load_config()["tiers"].items(), key=lambda kv: kv[1])
    name, threshold = [t for t in tiers if score >= t[1]][-1]
    above = [t for t in tiers if t[1] > threshold]
    bound = f" and < {above[0][1]}" if above else ""
    return _result("risk_tier", name, f"{_num(score)} ≥ {threshold}{bound} → {name}", {"score": score})


def what_if_delay(supplier_id: str, delay_days: int | float, as_of: str) -> dict:
    """Revenue at risk if ``supplier_id`` is delayed ``delay_days`` (probability 1.0, latest inventory <= as_of)."""
    inputs = {"supplier_id": supplier_id, "delay_days": delay_days, "as_of": as_of}
    _check_range("delay_days", _d("delay_days", delay_days), 0)
    supplier = next((s for s in provenance.load_suppliers() if s["supplier_id"] == supplier_id), None)
    if supplier is None:
        raise ValueError(f"unknown supplier_id {supplier_id!r}")
    row = inventory.latest_row(supplier_id, as_of)
    if row is None:
        raise ValueError(f"no inventory row for {supplier_id} dated on or before {as_of}")
    cover = days_of_cover(row["on_hand_units"], row["in_transit_units"], row["daily_usage_units"])
    rar = revenue_at_risk(supplier["revenue_dependency_usd"], delay_days, cover["value"], 1.0)
    short = round_half_up(max(Decimal(0), _d("delay_days", delay_days) - Decimal(str(cover["value"]))), 1)
    formula = (
        f"{supplier_id} delayed {_num(delay_days)} days, cover {cover['formula']} (inventory {row['date']}), "
        f"{short:,} days short: {rar['formula']}"
    )
    note = f"days_short={short}; days_of_cover={cover['value']}; inventory_date={row['date']}"
    if cover["method_note"]:
        note += f"; {cover['method_note']}"
    return _result("what_if_delay", rar["value"], formula, inputs, note)


def compare(a: int | float | str, b: int | float | str) -> dict:
    """a - b for numbers; for tiers or other text 0 when equal and 1 when not. Note says equal/differs."""
    inputs = {"a": a, "b": b}
    if isinstance(a, str) or isinstance(b, str):
        equal = a == b
        return _result(
            "compare",
            0 if equal else 1,
            f"{a!r} vs {b!r}: {'equal' if equal else 'differs'}",
            inputs,
            "equal" if equal else "differs",
        )
    diff = float(_d("a", a) - _d("b", b))
    note = "equal" if diff == 0 else "differs"
    return _result("compare", diff, f"{_num(a)} - {_num(b)} = {diff:,}", inputs, note)


def count_items(label: str, item_ids: list[str]) -> dict:
    """Number of distinct ids, e.g. "count of suppliers at high or critical = 3 (S04, S06, S12)"."""
    if not isinstance(item_ids, list) or not all(isinstance(i, str) for i in item_ids):
        raise TypeError("item_ids must be a list of strings")
    ids = sorted(set(item_ids))
    listed = ", ".join(ids) if ids else "none"
    return _result(
        "count_items", len(ids), f"count of {label} = {len(ids)} ({listed})", {"label": label, "item_ids": item_ids}
    )


TOOLS = {
    fn.__name__: fn
    for fn in (days_of_cover, revenue_at_risk, risk_score, risk_tier, what_if_delay, compare, count_items)
}
