"""Source-independent event identity (contract section 10). Owner: Parth.

The same real-world event reported by the Federal Register, OFAC and three news sites must get one id,
so the key uses only structured fields, never the title or the URL:

``"<category>|<sorted countries>|<sorted 4-digit headings>|<anchor>"``

anchor: the effective date if stated; for sanctions the normalised entity name; for weather and
logistics ``"<location>|<ISO year-week of first report>"``; otherwise the ISO week of the first report.
"""

import hashlib
from datetime import date

from src.intel.sanctions import normalize_name


def _iso_week(day: str) -> str:
    year, week, _ = date.fromisoformat(day[:10]).isocalendar()
    return f"{year}-W{week:02d}"


def _first_report(event: dict) -> str:
    dates = [c["published_at"] for c in event.get("citations") or [] if c.get("published_at")]
    first = min(dates) if dates else event.get("as_of")
    if not first:
        raise ValueError("event has neither citation dates nor as_of; cannot anchor its key")
    return first


def event_key(event: dict) -> str:
    """The structured key of ``event`` (see module docstring)."""
    category = event.get("category") or "other"
    countries = ",".join(sorted({c.upper() for c in event.get("countries") or []}))
    headings = ",".join(sorted({str(h)[:4] for h in event.get("hs_codes") or [] if len(str(h)) >= 4}))
    if event.get("effective_date"):
        anchor = str(event["effective_date"])[:10]
    elif category == "sanctions" and event.get("entities"):
        anchor = min(normalize_name(e) for e in event["entities"])
    elif category in ("weather", "logistics"):
        anchor = f"{(event.get('location') or '').strip().lower()}|{_iso_week(_first_report(event))}"
    else:
        anchor = _iso_week(_first_report(event))
    return f"{category}|{countries}|{headings}|{anchor}"


def names_one_measure(event: dict) -> bool:
    """True if the key pins the event to one measure (an HS heading or an effective date).

    Without either, the key is category, countries and the week of first report, which collects every
    such headline that week ("30% tariff on citrus" next to "100% tariff bill"). Different rates or dates
    inside that bucket are not sources disagreeing about one thing, so they do not raise DATA_CONFLICT.
    """
    return bool(event.get("hs_codes") or event.get("effective_date"))


def event_id_for(key: str) -> str:
    """``"E-" + sha1(key)[:8]``."""
    return "E-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
