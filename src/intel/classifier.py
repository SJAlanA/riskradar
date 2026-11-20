"""Turn archive items into cited ``Event``s (contract sections 6 and 10). Owner: Parth.

Two classifiers produce the same fields and go through the **same validators**:

* **LLM** (primary when online or replaying the cache): ``llm.invoke("intel_classifier", ..., fast=True)``
  returns every extracted field together with the verbatim quote that supports it.
* **Rules** (offline fallback and the non-AI baseline): category precedence
  sanctions > export_control > tariff > weather > labor > logistics > geopolitical, country names and
  demonyms, HS codes by regex, rates from "%"/"percent", "Month D, YYYY" effective dates, supplier
  ports and cities.

The validator drops any field whose quote is not a verbatim substring of the item text, or whose quote
does not actually state the value (a rate of 25 needs "25" in its quote). Dropped fields are reported in
the evidence list so evals can count fabrications. Each event cites its item with the title as the quote.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from src.intel.keys import event_id_for, event_key
from src.intel.prefilter import find_countries, find_places, item_text
from src.security import is_official, is_verified, sanitize_for_prompt

CATEGORIES = ("tariff", "sanctions", "export_control", "weather", "labor", "logistics", "geopolitical", "other")
#: Rules category terms, in precedence order (first match wins).
CATEGORY_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("sanctions", ("sanction", "sanctions", "sanctioned", "ofac", "sdn list", "blacklist", "blacklisted", "asset freeze")),
    ("export_control", ("export control", "export controls", "export ban", "export bans", "export restriction",
                        "export restrictions", "entity list", "export licence", "export license", "ban on exports")),
    ("tariff", ("tariff", "tariffs", "duty", "duties", "antidumping", "anti-dumping", "countervailing",
                "section 232", "section 301", "levy", "levies", "customs duty")),
    ("weather", ("typhoon", "super typhoon", "hurricane", "cyclone", "tropical storm", "flood", "floods", "flooding",
                 "monsoon", "earthquake", "landslide", "heavy rain", "storm")),
    ("labor", ("strike", "strikes", "walkout", "lockout", "work stoppage")),
    ("logistics", ("port closure", "port closed", "port congestion", "congestion", "factory fire", "fire",
                   "explosion", "blockade", "container shortage", "shipping disruption", "shutdown")),
    ("geopolitical", ("military", "conflict", "tensions", "war", "invasion", "coup")),
)  # fmt: skip
BASE_SEVERITY = {"sanctions": 4, "export_control": 4, "tariff": 3, "weather": 3, "labor": 3, "logistics": 3,
                 "geopolitical": 2, "other": 1}  # fmt: skip
INTENSIFIERS = ("super typhoon", "category 4", "category 5", "major", "severe", "shut down", "shuts", "halt",
                "halts", "suspend", "suspends", "closed", "closure", "ban", "double", "doubles")  # fmt: skip
#: Cayuga imports into the US, so a US tariff, export control or sanction names the US as the country
#: imposing it, never as an origin it applies to. Dropping "US" here stops every US trade headline from
#: matching the two US suppliers by country.
IMPORTER = "US"
IMPORT_MEASURES = ("tariff", "export_control", "sanctions")
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_MONTH_ABBR = "Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
_DATE = re.compile(rf"\b(?:(?:{_MONTHS})|(?:{_MONTH_ABBR})\.?)\s+\d{{1,2}},\s+\d{{4}}\b|\b\d{{4}}-\d{{2}}-\d{{2}}\b")
_DATE_TRIGGER = re.compile(
    r"\b(?:effective(?:\s+on)?|takes?\s+effect(?:\s+on)?|starting|starts|beginning|begins|from|as\s+of)\b:?\s*",
    re.IGNORECASE,
)
_RATE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s?(?:%|percent\b|per cent\b)", re.IGNORECASE)
_HS = re.compile(
    r"\b(?:HS|HTS|HTSUS|heading|headings|subheading|subheadings|tariff\s+code)\s*(?:no\.?\s*|code\s*)?"
    r"(\d{4}(?:\.\d{2}){0,3}|\d{6,10})(?!\d)",
    re.IGNORECASE,
)
_DOTTED_HS = re.compile(r"(?<![\d.])(\d{4}\.\d{2}(?:\.\d{2,4})?)(?![\d.])")


def _term_re(term: str) -> re.Pattern:
    return re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", re.IGNORECASE)


_CATEGORY_RES = tuple((cat, tuple(_term_re(t) for t in terms)) for cat, terms in CATEGORY_TERMS)
_INTENSIFIER_RES = tuple(_term_re(t) for t in INTENSIFIERS)


# --------------------------------------------------------------------------- LLM output schema


class Quoted(BaseModel):
    value: str = Field(description="The extracted value (ISO-2 country, HS digits, ISO date, number, name).")
    quote: str = Field(description="Verbatim substring of the document that states this value.")


class ClassifierOutput(BaseModel):
    relevant: bool
    category: Literal["tariff", "sanctions", "export_control", "weather", "labor", "logistics", "geopolitical", "other"]
    category_quote: str
    countries: list[Quoted] = []
    hs_codes: list[Quoted] = []
    entities: list[Quoted] = []
    location: Quoted | None = None
    effective_date: Quoted | None = None
    rate_pct: Quoted | None = None
    severity: int = Field(ge=1, le=5)
    severity_quote: str
    confidence: float = Field(ge=0.0, le=1.0)


class InjectionVerdict(BaseModel):
    is_injection: bool
    technique: str = ""
    quote: str = ""


# --------------------------------------------------------------------------- helpers


def parse_date(text: str) -> str | None:
    """ISO date from ``"September 1, 2026"``, ``"Sept. 1, 2026"`` or ``"2026-09-01"``; ``None`` if invalid."""
    text = re.sub(r"\bSept\b", "Sep", text.strip()).replace(".", "")
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def normalize_hs(code: str) -> str | None:
    """Digits only; 4 or 6 kept, 8/10 truncated to 6; anything else (a 2-digit chapter) is ``None``."""
    digits = re.sub(r"\D", "", code or "")
    if len(digits) == 4:
        return digits
    if len(digits) in (6, 8, 10):
        return digits[:6]
    return None


def _verbatim(quote: str | None, text: str) -> bool:
    return bool(quote) and quote in text


# --------------------------------------------------------------------------- rules extraction


def _rules_fields(item: dict, suppliers: list[dict]) -> dict:
    """``{field: (value, quote)}`` extracted by deterministic rules (empty when no category applies)."""
    text = item_text(item)
    fields: dict = {}
    for category, patterns in _CATEGORY_RES:
        if match := next((m for p in patterns if (m := p.search(text))), None):
            fields["category"] = (category, match.group(0))
            break
    else:
        return {}
    fields["countries"] = [(iso, quote) for iso, quote in sorted(find_countries(text).items())]
    if category in IMPORT_MEASURES:
        fields["countries"] = [(iso, q) for iso, q in fields["countries"] if iso != IMPORTER]
    codes = {}
    for m in list(_HS.finditer(text)) + list(_DOTTED_HS.finditer(text)):
        if (code := normalize_hs(m.group(1))) and code not in codes:
            codes[code] = m.group(0)
    fields["hs_codes"] = sorted(codes.items())
    if m := _RATE.search(text):
        fields["rate_pct"] = (m.group(1), m.group(0))
    for trigger in _DATE_TRIGGER.finditer(text):
        tail = text[trigger.end() : trigger.end() + 30]
        if (m := _DATE.match(tail)) and parse_date(m.group(0)):
            fields["effective_date"] = (parse_date(m.group(0)), text[trigger.start() : trigger.end() + m.end()])
            break
    if places := find_places(text, suppliers):
        city = min(places)
        fields["location"] = (city, places[city])
    severity, sev_quote = BASE_SEVERITY[fields["category"][0]], fields["category"][1]
    if m := next((m for p in _INTENSIFIER_RES if (m := p.search(text))), None):
        severity, sev_quote = severity + 1, m.group(0)
    if "rate_pct" in fields and float(fields["rate_pct"][0]) >= 25:
        severity += 1
    fields["severity"] = (min(severity, 5), sev_quote)
    official = item.get("source") in ("federal_register", "sanctions") or is_official(item.get("url") or "")
    confidence = 0.8 if official else 0.6
    fields["confidence"] = (
        confidence - 0.1 if fields["category"][0] in ("geopolitical", "other") else confidence,
        None,
    )
    return fields


def _relevant(fields: dict) -> bool:
    anchored = fields.get("countries") or fields.get("location") or fields.get("hs_codes")
    return bool(fields.get("category")) and bool(anchored)


# --------------------------------------------------------------------------- validation


def _value_supported(field: str, value, quote: str, suppliers: list[dict]) -> bool:
    """The quote must actually state the value, not just exist somewhere in the item."""
    if field == "countries":
        return value in find_countries(quote)
    if field == "hs_codes":
        return re.sub(r"\D", "", value)[:4] in re.sub(r"\D", "", quote)
    if field == "rate_pct":
        return any(float(m.group(1)) == float(value) for m in _RATE.finditer(quote))
    if field == "effective_date":
        return any(parse_date(m.group(0)) == value for m in _DATE.finditer(quote))
    if field in ("location", "entities"):
        return str(value).lower() in quote.lower() or bool(find_places(quote, suppliers))
    return True


def validate_fields(raw: dict, text: str, suppliers: list[dict], ref_id: str) -> tuple[dict, list[dict]]:
    """Keep only fields whose quote is verbatim in ``text`` and states the value.

    ``raw`` maps field -> ``(value, quote)`` or a list of them (countries, hs_codes, entities). Returns
    ``(clean fields as plain values, evidence)``; evidence rows are ``{field, value, quote, ref_id, kept,
    reason}``.
    """
    clean: dict = {}
    evidence: list[dict] = []

    def check(field: str, value, quote) -> bool:
        if quote is None and field == "confidence":
            return True
        reason = None
        if not _verbatim(quote, text):
            reason = "quote_not_verbatim"
        elif not _value_supported(field, value, quote, suppliers):
            reason = "quote_does_not_state_value"
        evidence.append({"field": field, "value": value, "quote": quote, "ref_id": ref_id, "kept": reason is None,
                         "reason": reason})  # fmt: skip
        return reason is None

    for field, entry in raw.items():
        if isinstance(entry, list):
            clean[field] = sorted({v for v, q in entry if check(field, v, q)})
        elif entry is not None and check(field, *entry):
            clean[field] = entry[0]
    return clean, evidence


# --------------------------------------------------------------------------- LLM path


def _llm_fields(output: ClassifierOutput, item: dict, suppliers: list[dict]) -> dict:
    """LLM output in the same ``{field: (value, quote)}`` shape as the rules, with values normalised."""
    if not output.relevant:
        return {}
    fields: dict = {
        "category": (output.category, output.category_quote),
        "countries": [(c.value.strip().upper()[:2], c.quote) for c in output.countries],
        "hs_codes": [(code, c.quote) for c in output.hs_codes if (code := normalize_hs(c.value))],
        "entities": [(e.value.strip(), e.quote) for e in output.entities if e.value.strip()],
        "severity": (int(output.severity), output.severity_quote),
        "confidence": (float(output.confidence), None),
    }
    if output.category in IMPORT_MEASURES:
        fields["countries"] = [(iso, q) for iso, q in fields["countries"] if iso != IMPORTER]
    if output.location:
        places = find_places(output.location.quote, suppliers)
        fields["location"] = (min(places) if places else output.location.value.strip(), output.location.quote)
    if output.effective_date and (iso := parse_date(output.effective_date.value)):
        fields["effective_date"] = (iso, output.effective_date.quote)
    if output.rate_pct:
        try:
            fields["rate_pct"] = (str(float(output.rate_pct.value.rstrip("% "))), output.rate_pct.quote)
        except ValueError:
            pass
    return fields


def llm_classify(item: dict, as_of: str) -> tuple[ClassifierOutput | None, dict]:
    """One fast-model call; ``(None, usage)`` means use the rules (offline, AI off, error, refusal)."""
    from src import llm  # imported here: src.llm imports src.security, which must stay import-light

    variables = {"document": sanitize_for_prompt(item_text(item)), "source": item.get("source", "news"),
                 "published_at": item.get("published_at", ""), "categories": ", ".join(CATEGORIES)}  # fmt: skip
    return llm.invoke("intel_classifier", variables, agent="intelligence", as_of=as_of, schema=ClassifierOutput,
                      fast=True)  # fmt: skip


def injection_second_opinion(text: str, as_of: str) -> tuple[list[str], dict]:
    """Optional LLM check for injections the regexes miss. A positive verdict counts only if its quote is
    verbatim in the text. Returns ``(["llm_injection"] or [], usage)``."""
    from src import llm

    verdict, usage = llm.invoke("intel_injection_check", {"document": sanitize_for_prompt(text)}, agent="intelligence",
                                as_of=as_of, schema=InjectionVerdict, fast=True)  # fmt: skip
    if verdict and verdict.is_injection and _verbatim(verdict.quote, text):
        return ["llm_injection"], usage
    return [], usage


# --------------------------------------------------------------------------- events


def _citation(item: dict, quote: str | None = None) -> dict:
    title = item.get("title") or item_text(item)[:300]
    return {"kind": item["source"], "ref_id": item["item_id"], "url": item.get("url"),
            "published_at": item["published_at"], "quote": quote or title, "field": None}  # fmt: skip


def build_event(item: dict, fields: dict, classifier: str, as_of: str, revision: int) -> dict:
    """An ``Event`` from validated plain-value fields; id from the structured key."""
    rate = fields.get("rate_pct")
    event = {
        "as_of": as_of,
        "source": item["source"],
        "title": item.get("title") or "",
        "category": fields.get("category") or "other",
        "countries": sorted(set(fields.get("countries") or [])),
        "hs_codes": sorted(set(fields.get("hs_codes") or [])),
        "entities": sorted(set(fields.get("entities") or [])),
        "location": fields.get("location"),
        "effective_date": fields.get("effective_date"),
        "rate_pct": float(rate) if rate is not None else None,
        "severity": int(fields.get("severity") or BASE_SEVERITY[fields.get("category") or "other"]),
        "confidence": round(float(fields.get("confidence") or 0.5), 2),
        "citations": [_citation(item)],
        "classifier": classifier,
        "quarantined": False,
        "injection_flags": [],
        "revision": int(revision),
    }
    event["verified"] = is_verified(event["citations"])
    event["event_key"] = event_key(event)
    event["event_id"] = event_id_for(event["event_key"])
    return event


def classify_item(item: dict, suppliers: list[dict], as_of: str, revision: int) -> tuple[dict | None, list[dict], dict]:
    """``(event or None if irrelevant, evidence rows, llm usage)``.

    The LLM is tried first (``src.llm`` decides whether it can run); its fields are validated, and a
    missing or invalid category or severity falls back to the rules value for that field.
    """
    text = item_text(item)
    rules = _rules_fields(item, suppliers)
    output, usage = llm_classify(item, as_of)
    if output is None:
        raw, classifier = rules, "rules"
        if not _relevant(rules):
            return None, [], usage
    else:
        raw, classifier = _llm_fields(output, item, suppliers), "llm"
        if not raw:
            return None, [], usage
    fields, evidence = validate_fields(raw, text, suppliers, item["item_id"])
    for key in ("category", "severity"):
        if key not in fields and key in rules:
            fields[key] = rules[key][0]
    if "category" not in fields or not _relevant(fields):
        return None, evidence, usage
    return build_event(item, fields, classifier, as_of, revision), evidence, usage


def quarantined_event(item: dict, flags: list[str], as_of: str, revision: int) -> dict:
    """A placeholder event for a flagged item: kept for the audit trail, never matched or scored."""
    key = f"quarantined|||{item['item_id']}"
    return {
        "event_id": event_id_for(key), "event_key": key, "as_of": as_of, "source": item["source"],
        "title": item.get("title") or "", "category": "other", "countries": [], "hs_codes": [], "entities": [],
        "location": None, "effective_date": None, "rate_pct": None, "severity": 1, "verified": False,
        "confidence": 0.0, "citations": [_citation(item)], "classifier": "rules", "quarantined": True,
        "injection_flags": sorted(flags), "revision": int(revision),
    }  # fmt: skip


def weather_event(supplier: dict, rows: list[dict], items: list[dict], thresholds: dict, as_of: str,
                  revision: int) -> dict | None:  # fmt: skip
    """A weather event when the supplier's own Open-Meteo rows cross ``weather_thresholds`` on ``as_of``.

    Triggers: max wind gust on ``as_of`` >= ``wind_gust_kmh``, or precipitation over the 3 days ending
    ``as_of`` >= ``precip_3day_mm``. Cites the contributing daily records.
    """
    today = next((r for r in rows if r["date"] == as_of), None)
    if today is None:
        return None
    last3 = [r for r in rows if (date.fromisoformat(as_of) - date.fromisoformat(r["date"])).days < 3]
    gust = today.get("wind_gust_kmh") or 0.0
    rain = sum(r.get("precip_mm") or 0.0 for r in last3)
    if gust < thresholds["wind_gust_kmh"] and rain < thresholds["precip_3day_mm"]:
        return None
    severity = 3 + (gust >= 120 or rain >= 250) + (gust >= 150 or rain >= 400)
    by_date = {i["published_at"]: i for i in items if i.get("supplier_id") == supplier["supplier_id"]}
    cited = [by_date[r["date"]] for r in last3 if r["date"] in by_date]
    event = {
        "as_of": as_of, "source": "weather",
        "title": f"Severe weather at {supplier['city']}: max gust {gust:g} km/h, 3-day rain {rain:g} mm",
        "category": "weather", "countries": [supplier["country"]], "hs_codes": [], "entities": [],
        "location": supplier["city"], "effective_date": None, "rate_pct": None, "severity": int(min(severity, 5)),
        "confidence": 0.9, "citations": [_citation(i) for i in cited], "classifier": "rules", "quarantined": False,
        "injection_flags": [], "revision": int(revision),
    }  # fmt: skip
    event["verified"] = is_verified(event["citations"])
    event["event_key"] = event_key(event)
    event["event_id"] = event_id_for(event["event_key"])
    return event


def sanctions_event(hit: dict, as_of: str, revision: int) -> dict:
    """An event for one SDN entry that scored as a possible match (the match itself goes to a human)."""
    citation = {"kind": "sanctions", "ref_id": hit["item_id"], "url": hit.get("url"), "published_at": hit["listed_on"],
                "quote": hit["sdn_name"], "field": "entities"}  # fmt: skip
    event = {
        "as_of": as_of, "source": "sanctions", "title": f"OFAC SDN entry: {hit['sdn_name']}", "category": "sanctions",
        "countries": [], "hs_codes": [], "entities": [hit["sdn_name"]], "location": None,
        "effective_date": None, "rate_pct": None,
        "severity": 5, "confidence": round(hit["score"] / 100, 2), "citations": [citation], "classifier": "rules",
        "quarantined": False, "injection_flags": [], "revision": int(revision),
    }  # fmt: skip
    event["verified"] = True
    event["event_key"] = event_key(event)
    event["event_id"] = event_id_for(event["event_key"])
    return event
