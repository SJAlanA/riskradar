"""Read Shruti's synthetic inventory (``data/synthetic/inventory.csv``) as of a replay day.

Shared by ``what_if_delay`` and the Risk agent, so both use the same row. ``RISKRADAR_INVENTORY_CSV``
overrides the path (tests point it at a fixture; the stdio MCP server inherits it).
"""

import csv
import os
from functools import lru_cache
from pathlib import Path

from src.security import safe_path

DEFAULT_CSV = "data/synthetic/inventory.csv"
NUMERIC = ("on_hand_units", "in_transit_units", "daily_usage_units")


def _number(text: str) -> int | float:
    value = float(text)
    return int(value) if value.is_integer() and "." not in text else value


@lru_cache(maxsize=4)
def _rows_by_supplier(path: Path, mtime: float) -> dict[str, list[dict]]:
    by_supplier: dict[str, list[dict]] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                parsed = {
                    "date": row["date"],
                    "supplier_id": row["supplier_id"],
                    **{k: _number(row[k]) for k in NUMERIC},
                }
            except (KeyError, ValueError) as exc:
                raise ValueError(f"{path}: malformed inventory row {row}: {exc}") from exc
            by_supplier.setdefault(parsed["supplier_id"], []).append(parsed)
    for rows in by_supplier.values():
        rows.sort(key=lambda r: r["date"])
    return by_supplier


def latest_row(supplier_id: str, as_of: str) -> dict | None:
    """The latest inventory row for ``supplier_id`` dated on or before ``as_of`` (never look-ahead), or None."""
    path = safe_path(os.environ.get("RISKRADAR_INVENTORY_CSV") or DEFAULT_CSV)
    if not path.is_file():
        raise FileNotFoundError(f"Missing inventory file: {path} (generate it with data/generate_synthetic.py)")
    rows = _rows_by_supplier(path, path.stat().st_mtime).get(supplier_id, [])
    eligible = [r for r in rows if r["date"] <= as_of]
    return dict(eligible[-1]) if eligible else None
