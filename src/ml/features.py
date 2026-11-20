"""Supplier features for the disruption model: one function for training and inference (no train/serve skew).

Owner: Shruti (MLOps/DevOps).

``build_features(supplier_id, as_of)`` uses only data dated on or before ``as_of``:

* deliveries count only once delivered (``delivered_date <= as_of``); a PO delivered later is still open
  that day, so its lateness is unknown (contract section 5);
* inventory is the latest row on or before ``as_of``;
* weather and news come from ``src.data.archive``, which never returns anything after ``as_of``.

Data files are opened through ``src.security.safe_path`` (the evaluation-only truth files are denied).
Every feature has a plain-language label with no digits, because labels appear in the brief.
"""

from __future__ import annotations

import csv
import functools
import math
import re
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

from src.data.archive import load_items, load_weather
from src.provenance import load_suppliers, source_ref
from src.security import safe_path
from src.state import SourceRef

DELIVERIES_CSV = "data/synthetic/deliveries.csv"
INVENTORY_CSV = "data/synthetic/inventory.csv"

DELIVERY_FEATURES = (
    "late_rate_30d",
    "late_rate_90d",
    "lead_time_mean_90d",
    "lead_time_std_90d",
    "lead_time_trend_14d",
    "open_po_count",
    "max_days_overdue",
    "days_of_cover",
)
WEATHER_FEATURES = ("weather_max_gust_7d", "weather_precip_7d")
NEWS_FEATURES = ("news_country_7d", "news_country_30d")
STATIC_FEATURES = ("lead_time_days", "single_source", "safety_stock_days")
FEATURES = DELIVERY_FEATURES + WEATHER_FEATURES + NEWS_FEATURES + STATIC_FEATURES
FEATURE_GROUPS = {"weather": WEATHER_FEATURES, "news": NEWS_FEATURES}

LABELS = {
    "late_rate_30d": "share of deliveries late over the last month",
    "late_rate_90d": "share of deliveries late over the last quarter",
    "lead_time_mean_90d": "average lead time over the last quarter",
    "lead_time_std_90d": "lead time variability over the last quarter",
    "lead_time_trend_14d": "lead time change over the last two weeks",
    "open_po_count": "open purchase orders",
    "max_days_overdue": "days the most overdue open order is past due",
    "days_of_cover": "days of cover",
    "weather_max_gust_7d": "strongest wind gust at the supplier this week",
    "weather_precip_7d": "rainfall at the supplier this week",
    "news_country_7d": "news items about the supplier country this week",
    "news_country_30d": "news items about the supplier country this month",
    "lead_time_days": "planned lead time",
    "single_source": "single source supplier",
    "safety_stock_days": "planned safety stock",
}

# How news titles name each origin country (word-boundary, case-insensitive).
COUNTRY_TERMS = {
    "CN": ("china", "chinese"),
    "TW": ("taiwan", "taiwanese"),
    "MX": ("mexico", "mexican"),
    "US": ("united states", "u.s.", "american"),
    "VN": ("vietnam", "viet nam", "vietnamese"),
    "IN": ("india", "indian"),
    "DE": ("germany", "german"),
    "CA": ("canada", "canadian"),
    "KR": ("south korea", "korea", "korean"),
    "MY": ("malaysia", "malaysian"),
    "JP": ("japan", "japanese"),
    "TR": ("turkey", "türkiye", "turkiye", "turkish"),
    "IT": ("italy", "italian"),
    "BD": ("bangladesh", "bangladeshi"),
    "TH": ("thailand", "thai"),
}


@dataclass(frozen=True)
class History:
    """One supplier's deliveries and inventory as arrays of date ordinals and values."""

    po_ids: tuple[str, ...]
    order: np.ndarray
    promised: np.ndarray
    delivered: np.ndarray
    late_days: np.ndarray
    inv_dates: np.ndarray
    on_hand: np.ndarray
    in_transit: np.ndarray
    usage: np.ndarray


def _ordinal(iso: str) -> int:
    return date.fromisoformat(iso).toordinal()


def _iso(ordinal: int) -> str:
    return date.fromordinal(int(ordinal)).isoformat()


def _read_csv(rel: str) -> list[dict]:
    path = safe_path(rel)
    if not path.exists():
        raise FileNotFoundError(f"{rel} is missing; run `make data` (python data/generate_synthetic.py --seed 7)")
    with open(path, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@functools.cache
def histories() -> dict[str, History]:
    """All suppliers' histories, read once per process (``clear_caches`` after regenerating data)."""
    deliveries, inventory = _read_csv(DELIVERIES_CSV), _read_csv(INVENTORY_CSV)
    out = {}
    for sid in sorted({r["supplier_id"] for r in deliveries}):
        d = sorted((r for r in deliveries if r["supplier_id"] == sid), key=lambda r: (r["order_date"], r["po_id"]))
        inv = sorted((r for r in inventory if r["supplier_id"] == sid), key=lambda r: r["date"])
        out[sid] = History(
            po_ids=tuple(r["po_id"] for r in d),
            order=np.array([_ordinal(r["order_date"]) for r in d]),
            promised=np.array([_ordinal(r["promised_date"]) for r in d]),
            delivered=np.array([_ordinal(r["delivered_date"]) for r in d]),
            late_days=np.array([int(r["late_days"]) for r in d]),
            inv_dates=np.array([_ordinal(r["date"]) for r in inv]),
            on_hand=np.array([float(r["on_hand_units"]) for r in inv]),
            in_transit=np.array([float(r["in_transit_units"]) for r in inv]),
            usage=np.array([float(r["daily_usage_units"]) for r in inv]),
        )
    return out


@functools.cache
def _suppliers() -> dict[str, dict]:
    return {s["supplier_id"]: s for s in load_suppliers()}


@functools.cache
def _country_pattern(country: str) -> re.Pattern:
    terms = COUNTRY_TERMS.get(country, ())
    return re.compile(r"(?<![\w.])(?:" + "|".join(re.escape(t) for t in terms) + r")(?![\w])", re.IGNORECASE)


@functools.lru_cache(maxsize=2048)
def _news(as_of: str) -> tuple[tuple[str, str], ...]:
    """(published_at, title) of news items in the 30 days up to ``as_of`` (shared by all suppliers that day)."""
    return tuple((i["published_at"], i.get("title") or "") for i in load_items("news", as_of, lookback_days=30))


def clear_caches() -> None:
    """Forget cached data files and archive reads (tests, or after `make data`)."""
    histories.cache_clear()
    _suppliers.cache_clear()
    _news.cache_clear()


def _mean(values: np.ndarray) -> float | None:
    return float(values.mean()) if values.size else None


def _delivery_features(h: History, day: int) -> tuple[dict, list[int]]:
    """Delivery and inventory features at ordinal ``day``; also the dates used."""
    known = h.delivered <= day
    lead = (h.delivered - h.order).astype(float)
    window = {n: known & (h.delivered > day - n) for n in (14, 30, 90)}
    late = h.late_days > 0
    open_ = (h.order <= day) & ~known
    overdue = day - h.promised[open_]
    inv = int(np.searchsorted(h.inv_dates, day, side="right")) - 1
    mean_90, mean_14 = _mean(lead[window[90]]), _mean(lead[window[14]])
    features = {
        "late_rate_30d": _mean(late[window[30]].astype(float)),
        "late_rate_90d": _mean(late[window[90]].astype(float)),
        "lead_time_mean_90d": mean_90,
        "lead_time_std_90d": float(lead[window[90]].std()) if window[90].sum() > 1 else None,
        "lead_time_trend_14d": mean_14 - mean_90 if mean_14 is not None and mean_90 is not None else None,
        "open_po_count": int(open_.sum()),
        "max_days_overdue": int(max(0, overdue.max())) if overdue.size else 0,
        "days_of_cover": (
            float((h.on_hand[inv] + h.in_transit[inv]) / h.usage[inv]) if inv >= 0 and h.usage[inv] > 0 else None
        ),
    }
    dates = [int(h.delivered[known].max())] if known.any() else []
    if inv >= 0:
        dates.append(int(h.inv_dates[inv]))
    return features, dates


def _weather_features(supplier_id: str, as_of: str) -> tuple[dict, list[str]]:
    rows = load_weather(supplier_id, as_of, lookback_days=7)
    gusts = [r["wind_gust_kmh"] for r in rows if r["wind_gust_kmh"] is not None]
    precip = [r["precip_mm"] for r in rows if r["precip_mm"] is not None]
    return {
        "weather_max_gust_7d": max(gusts) if gusts else None,
        "weather_precip_7d": float(sum(precip)) if precip else None,
    }, [r["date"] for r in rows]


def _news_features(country: str, as_of: str) -> tuple[dict, list[str]]:
    pattern = _country_pattern(country)
    week_start = (date.fromisoformat(as_of) - timedelta(days=7)).isoformat()
    hits = [published for published, title in _news(as_of) if pattern.search(title)]
    return {
        "news_country_7d": sum(p > week_start for p in hits),
        "news_country_30d": len(hits),
    }, hits


def build_features(supplier_id: str, as_of: str) -> dict:
    """Features for one supplier on one day, from data dated on or before ``as_of`` only.

    Returns ``{"supplier_id", "as_of", "features": {name: float | int | None}, "max_data_date", "sources"}``.
    ``None`` means "not observable that day" (e.g. no delivery in the window); the model treats it as missing.
    ``sources`` are the ``SourceRef``s the provenance record cites.
    """
    supplier = _suppliers()[supplier_id]
    day = _ordinal(as_of)
    h = histories()[supplier_id]
    delivery, delivery_dates = _delivery_features(h, day)
    weather, weather_dates = _weather_features(supplier_id, as_of)
    news, news_dates = _news_features(supplier["country"], as_of)
    static = {
        "lead_time_days": int(supplier["lead_time_days"]),
        "single_source": int(bool(supplier["single_source"])),
        "safety_stock_days": int(supplier["safety_stock_days"]),
    }
    dated = [_iso(d) for d in delivery_dates] + weather_dates + news_dates
    if not dated:
        raise ValueError(f"no data for {supplier_id} on or before {as_of}")
    return {
        "supplier_id": supplier_id,
        "as_of": as_of,
        "features": {**delivery, **weather, **news, **static},
        "max_data_date": max(dated),
        "sources": _sources(supplier_id, h, day, weather_dates),
    }


def _sources(supplier_id: str, h: History, day: int, weather_dates: list[str]) -> list[SourceRef]:
    """The latest delivered PO, the most overdue open PO, the inventory row and the latest weather row."""
    refs = []
    known = np.flatnonzero(h.delivered <= day)
    if known.size:
        last = known[np.argmax(h.delivered[known])]
        refs.append(source_ref("delivery", h.po_ids[last], published_at=_iso(h.delivered[last]), field="late_days"))
    open_ = np.flatnonzero((h.order <= day) & (h.delivered > day))
    if open_.size:
        oldest = open_[np.argmin(h.promised[open_])]
        refs.append(source_ref("delivery", h.po_ids[oldest], published_at=_iso(h.order[oldest]), field="promised_date"))
    inv = int(np.searchsorted(h.inv_dates, day, side="right")) - 1
    if inv >= 0:
        inv_day = _iso(h.inv_dates[inv])
        refs.append(source_ref("inventory", f"{supplier_id}:{inv_day}", published_at=inv_day, field="on_hand_units"))
    if weather_dates:
        latest = max(weather_dates)
        refs.append(source_ref("weather", f"WX-{supplier_id}-{latest}", published_at=latest))
    return refs


def vector(features: dict, names: tuple[str, ...] = FEATURES) -> list[float]:
    """Feature dict -> model row in ``names`` order; ``None`` becomes NaN (missing for the model)."""
    return [math.nan if features[n] is None else float(features[n]) for n in names]
