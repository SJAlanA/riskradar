"""The one provenance format every agent uses (contract sections 3, 6 and 12).

Every number that can reach a brief is a ``Provenance`` record: its value, the tool call (or model,
analyst decision or user input) that produced it, the formula and inputs that re-compute it, and the
sources behind it. Records are keyed by ``claim_id`` and referenced from text with claim markers
``[[<shown>|<claim_id>]]`` where ``<shown>`` is ``format_value(record)``.
"""

import copy
import json
import re
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from src.state import Provenance, SourceRef
from src.tools import formulas  # module import: formulas imports provenance too

COMPANY_DIR = Path(__file__).resolve().parents[1] / "data" / "company"
UNITS = ("usd", "days", "score", "prob", "tier", "count")
SOURCE_KINDS = (
    "news",
    "federal_register",
    "sanctions",
    "weather",
    "delivery",
    "inventory",
    "company",
    "model",
    "analyst",
    "user_input",
)
SUPPLIER_FIELDS = (
    "supplier_id",
    "name",
    "city",
    "country",
    "hq_country",
    "port",
    "lat",
    "lon",
    "part",
    "hs_code",
    "annual_spend_usd",
    "revenue_dependency_usd",
    "single_source",
    "lead_time_days",
    "daily_usage_units",
    "safety_stock_days",
)
_CLAIM_PART = re.compile(r"^[A-Za-z0-9_.:-]+$")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Missing company data file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in {path}: {exc}") from exc


@lru_cache(maxsize=1)
def _config() -> dict:
    return _read_json(COMPANY_DIR / "config.json")


@lru_cache(maxsize=1)
def _suppliers() -> list[dict]:
    path = COMPANY_DIR / "suppliers.json"
    rows = _read_json(path)
    for row in rows:
        missing = [f for f in SUPPLIER_FIELDS if f not in row]
        if missing:
            raise ValueError(f"{path}: supplier {row.get('supplier_id', '?')} is missing {missing}")
    return rows


def load_config() -> dict:
    """``data/company/config.json`` (a fresh copy, so callers cannot corrupt the cache)."""
    return copy.deepcopy(_config())


def load_suppliers() -> list[dict]:
    """The 20 suppliers in ``data/company/suppliers.json``, each with every contract field."""
    return copy.deepcopy(_suppliers())


def make_claim_id(as_of: str, subject: str, metric: str) -> str:
    """``C-<as_of>-<subject>-<metric>``, e.g. ``C-2026-08-03-S04-revenue_at_risk``."""
    for part in (as_of, subject, metric):
        if not _CLAIM_PART.match(part):
            raise ValueError(f"claim id part {part!r} may only contain letters, digits and _ . : -")
    return f"C-{as_of}-{subject}-{metric}"


def source_ref(
    kind: str,
    ref_id: str,
    url: str | None = None,
    published_at: str | None = None,
    quote: str | None = None,
    field: str | None = None,
) -> SourceRef:
    """Build a ``SourceRef``; ``kind`` must be one of the contract's source kinds."""
    if kind not in SOURCE_KINDS:
        raise ValueError(f"unknown source kind {kind!r}; expected one of {SOURCE_KINDS}")
    return {
        "kind": kind,
        "ref_id": str(ref_id),
        "url": url,
        "published_at": published_at,
        "quote": quote,
        "field": field,
    }


def record(
    value: Any,
    unit: str,
    tool_result: dict,
    sources: list[SourceRef],
    computed_by: str,
    as_of: str,
    revision: int,
    *,
    claim_id: str,
) -> Provenance:
    """A provenance record for ``value`` produced by ``tool_result`` (a risk_tools result dict).

    ``tool_result`` needs ``tool``, ``inputs`` and ``formula``; model or analyst claims pass a dict of the
    same shape (``tool="model:<version>"``). ``inputs`` must be the exact keyword arguments of the tool,
    because Review re-runs ``call_tool(tool, **inputs)`` to check the value. Plain JSON types only.
    """
    if unit not in UNITS:
        raise ValueError(f"unknown unit {unit!r}; expected one of {UNITS}")
    rec: Provenance = {
        "claim_id": claim_id,
        "value": value,
        "unit": unit,
        "tool": tool_result["tool"],
        "inputs": dict(tool_result["inputs"]),
        "formula": tool_result["formula"],
        "sources": [dict(s) for s in sources],
        "computed_by": computed_by,
        "as_of": as_of,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "revision": int(revision),
    }
    json.dumps(rec)  # fail here, not in the checkpointer, if anything is not plain JSON
    return rec


def direct_input_record(value: Any, unit: str, label: str, as_of: str) -> Provenance:
    """Record a number the user typed (e.g. the delay in a what-if question) as ``tool="direct_input"``."""
    shown = format_value({"value": value, "unit": unit})
    return record(
        value,
        unit,
        {
            "tool": "direct_input",
            "inputs": {"label": label, "value": value},
            "formula": f"{label} = {shown} (typed by the user)",
        },
        [source_ref("user_input", label)],
        "qa",
        as_of,
        0,
        claim_id=make_claim_id(as_of, "qa", label),
    )


def format_value(rec: dict) -> str:
    """The ``<shown>`` text of a claim marker: ``$412,000``, ``18.8 days``, ``72``, ``0.42``, ``high``, ``3``."""
    value, unit = rec["value"], rec["unit"]
    if unit == "usd":
        amount = int(formulas.round_half_up(value))
        return f"-${-amount:,}" if amount < 0 else f"${amount:,}"
    if unit == "days":
        return f"{formulas.round_half_up(value, 1):,.1f} days"
    if unit == "prob":
        return f"{formulas.round_half_up(value, 2):.2f}"
    if unit in ("score", "count"):
        return f"{int(value):,}"
    if unit == "tier":
        return str(value)
    raise ValueError(f"unknown unit {unit!r}")


def lookup_claim(state: dict, claim_id: str) -> Provenance | None:
    """Today's record for ``claim_id``, else the previous day's (``state["previous"]["provenance"]``)."""
    today = state.get("provenance") or {}
    if claim_id in today:
        return today[claim_id]
    return ((state.get("previous") or {}).get("provenance") or {}).get(claim_id)
