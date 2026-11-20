"""Pure, deterministic formulas behind every risk_tools tool (contract section 8)."""

from decimal import ROUND_HALF_UP, Decimal


def round_half_up(value: float, ndigits: int = 0) -> float:
    """Round half away from zero (2.5 -> 3, 0.125 -> 0.13), unlike Python's half-to-even round().

    Goes through ``str(value)`` so binary noise (e.g. 2.675 stored as 2.67499...) does not flip the result.
    """
    quantum = Decimal(1).scaleb(-ndigits)
    return float(Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP))
