"""Match events to suppliers (contract sections 3 and 6). Owner: Parth.

Matching uses the supplier's **origin** ``country``, never ``hq_country`` (S06, S12 and S16 are the
traps). Rules by category:

* **HS codes** (any category that names them): a 6-digit code must equal the supplier's code; a 4-digit
  heading must equal the first four digits of it. A 2-digit chapter never matches (the classifier never
  emits one). When an event names codes, a supplier whose code is not named is not matched, even in a
  named country: 8542 hits S06 (854231) but not S03 (854430).
* **Tariff, export control, geopolitical, other** without codes: the supplier's origin country.
* **Weather**: an Open-Meteo event matches its own supplier's city. A news weather event matches a
  supplier whose city, port or region it names, or a supplier in a named country whose own weather
  rows crossed ``weather_thresholds`` within 3 days of the first report (corroboration).
* **Logistics and labor**: the supplier's port or city only.
* **Sanctions**: ``sanctions.name_score`` of the SDN name against the supplier's name.

Quarantined events never match.
"""

from collections.abc import Callable
from datetime import date, timedelta

from src.intel.sanctions import name_score

COUNTRY_ONLY_CONFIDENCE = {"tariff": 0.5, "export_control": 0.5, "geopolitical": 0.3, "other": 0.3}
WeatherCheck = Callable[[str, str], bool]  # (supplier_id, first_report_date) -> crossed thresholds nearby


def _hs_match(codes: list[str], supplier_code: str) -> bool:
    return any((len(c) == 6 and c == supplier_code) or (len(c) == 4 and c == supplier_code[:4]) for c in codes)


def _place_match(event: dict, sup: dict) -> str | None:
    location = (event.get("location") or "").strip().lower()
    if not location:
        return None
    if location == sup["city"].lower():
        return "location"
    port = sup["port"].lower()
    if location == port or location == port.split(" (")[0] or f"({location})" in port:
        return "port"
    return None


def _first_report(event: dict) -> str:
    dates = [c["published_at"] for c in event.get("citations") or [] if c.get("published_at")]
    return min(dates) if dates else event["as_of"]


def match_event(event: dict, suppliers: list[dict], weather_check: WeatherCheck | None = None,
                sanctions_threshold: float = 85) -> list[dict]:  # fmt: skip
    """``SupplierMatch`` dicts for one event (empty for quarantined or unmatched events)."""
    if event.get("quarantined"):
        return []
    category = event.get("category") or "other"
    countries = set(event.get("countries") or [])
    codes = list(event.get("hs_codes") or [])
    matches = []
    for sup in suppliers:
        basis, confidence = None, 0.0
        if category == "sanctions":
            score = max((name_score(sup["name"], e) for e in event.get("entities") or []), default=0.0)
            if score >= sanctions_threshold:
                basis, confidence = "sanctions_name", score / 100
        elif category == "weather":
            if (place := _place_match(event, sup)) and (not countries or sup["country"] in countries):
                basis, confidence = place, 0.9
            elif (
                event.get("source") != "weather"
                and sup["country"] in countries
                and weather_check
                and weather_check(sup["supplier_id"], _first_report(event))
            ):
                basis, confidence = "location", 0.7
        elif category in ("logistics", "labor"):
            if (place := _place_match(event, sup)) and (not countries or sup["country"] in countries):
                basis, confidence = place, 0.85
        elif codes:
            if _hs_match(codes, sup["hs_code"]):
                if countries and sup["country"] in countries:
                    basis, confidence = "country+hs_code", 0.95
                elif not countries:
                    basis, confidence = "hs_code", 0.85
        elif sup["country"] in countries:
            basis, confidence = "country", COUNTRY_ONLY_CONFIDENCE.get(category, 0.5)
        if basis:
            matches.append({"event_id": event["event_id"], "supplier_id": sup["supplier_id"], "basis": basis,
                            "confidence": round(float(confidence), 2)})  # fmt: skip
    return matches


def match_events(events: list[dict], suppliers: list[dict], weather_check: WeatherCheck | None = None,
                 sanctions_threshold: float = 85) -> list[dict]:  # fmt: skip
    """All matches, sorted by ``(event_id, supplier_id)``."""
    out = [m for e in events for m in match_event(e, suppliers, weather_check, sanctions_threshold)]
    return sorted(out, key=lambda m: (m["event_id"], m["supplier_id"]))


def archive_weather_check(thresholds: dict, as_of: str, window_days: int = 3) -> WeatherCheck:
    """A ``WeatherCheck`` over the frozen archive: did the supplier's own rows cross the thresholds within
    ``window_days`` of ``day``? Rows after ``as_of`` are never read (no look-ahead)."""
    from src.data import archive

    def check(supplier_id: str, day: str) -> bool:
        end = min(date.fromisoformat(day) + timedelta(days=window_days), date.fromisoformat(as_of))
        rows = archive.load_weather(supplier_id, end.isoformat(), lookback_days=2 * window_days + 3)
        for i, row in enumerate(rows):
            rain = sum(r.get("precip_mm") or 0.0 for r in rows[max(0, i - 2) : i + 1])
            if (row.get("wind_gust_kmh") or 0) >= thresholds["wind_gust_kmh"] or rain >= thresholds["precip_3day_mm"]:
                return True
        return False

    return check
