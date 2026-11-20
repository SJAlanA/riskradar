"""Cheap keyword pre-filter: only plausibly relevant items reach the classifier (cost control). Owner: Parth.

An item passes when it names a risk keyword **and** something that ties it to one of our suppliers:
a supplier country (name, demonym or the EU), a supplier city, port or region, or a supplier's 4-digit
HS heading. Every call logs the counts in and out; ``evals/security/prefilter_eval.py`` reports them per
day. The vocabulary here is also what the rules classifier uses, so the two stay consistent.
"""

import logging
import re
from functools import lru_cache

log = logging.getLogger(__name__)

#: ISO-2 -> names and demonyms that identify a supplier origin country in text.
COUNTRY_TERMS: dict[str, tuple[str, ...]] = {
    "CN": ("china", "chinese", "prc", "beijing"),
    "MX": ("mexico", "mexican"),
    "US": ("united states", "u.s.", "u.s", "usa"),
    "TW": ("taiwan", "taiwanese"),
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
#: Groups that stand for several supplier countries.
GROUP_TERMS: dict[str, tuple[str, ...]] = {"european union": ("DE", "IT"), "eu": ("DE", "IT")}
#: Sub-national regions -> the supplier city they cover (for weather and logistics events).
REGION_TERMS: dict[str, tuple[str, ...]] = {
    "texas": ("Houston",),
    "louisiana": ("New Orleans",),
    "gulf coast": ("Houston", "New Orleans"),
    "gulf of mexico": ("Houston", "New Orleans"),
    "guangdong": ("Shenzhen", "Guangzhou"),
    "pearl river delta": ("Shenzhen", "Guangzhou"),
    "zhejiang": ("Ningbo",),
    "tamil nadu": ("Chennai",),
    "nuevo leon": ("Monterrey",),
    "nuevo león": ("Monterrey",),
    "baden-wurttemberg": ("Stuttgart",),
    "lombardy": ("Milan",),
    "ontario": ("Hamilton",),
    "kansai": ("Osaka",),
}
RISK_KEYWORDS: tuple[str, ...] = (
    "tariff", "duty", "duties", "antidumping", "anti-dumping", "countervailing", "section 232", "section 301",
    "levy", "quota", "customs", "export ban", "export control", "export restriction", "entity list",
    "sanction", "embargo", "blacklist", "ofac", "strike", "walkout", "lockout", "port closure", "port closed",
    "congestion", "shutdown", "fire", "explosion", "flood", "typhoon", "hurricane", "cyclone", "tropical storm",
    "storm", "monsoon", "earthquake", "landslide", "heavy rain", "blockade", "shortage", "suspend", "halt",
)  # fmt: skip


def _term_re(term: str) -> re.Pattern:
    return re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", re.IGNORECASE)


@lru_cache(maxsize=1)
def _compiled() -> dict:
    return {
        "country": {iso: [_term_re(t) for t in terms] for iso, terms in COUNTRY_TERMS.items()},
        "group": {t: _term_re(t) for t in GROUP_TERMS},
        "region": {t: _term_re(t) for t in REGION_TERMS},
        "risk": [_term_re(t) for t in RISK_KEYWORDS],
    }


def item_text(item: dict) -> str:
    """The text the classifier reads and that every quote must be a verbatim substring of."""
    parts = [item.get("title") or "", item.get("abstract") or ""]
    if item.get("effective_date"):
        parts.append(f"Effective on: {item['effective_date']}")
    return "\n".join(p for p in parts if p)


def find_countries(text: str) -> dict[str, str]:
    """ISO-2 -> the verbatim span that names it (the quote that supports the field)."""
    found: dict[str, str] = {}
    for iso, patterns in _compiled()["country"].items():
        for pat in patterns:
            if m := pat.search(text):
                found.setdefault(iso, m.group(0))
                break
    for term, pat in _compiled()["group"].items():
        if (m := pat.search(text)) and (term != "eu" or m.group(0) == "EU"):
            for iso in GROUP_TERMS[term]:
                found.setdefault(iso, m.group(0))
    return found


def find_places(text: str, suppliers: list[dict]) -> dict[str, str]:
    """Supplier city -> verbatim span naming the city, its port or a region that covers it."""
    found: dict[str, str] = {}
    for sup in suppliers:
        port_name = sup["port"].split(" (")[0]
        for term in (sup["city"], port_name):
            if len(term) >= 4 and (m := _term_re(term).search(text)):
                found.setdefault(sup["city"], m.group(0))
    for term, pat in _compiled()["region"].items():
        if m := pat.search(text):
            for city in REGION_TERMS[term]:
                found.setdefault(city, m.group(0))
    return found


def mentions_heading(text: str, suppliers: list[dict]) -> bool:
    return any(re.search(rf"(?<!\d){s['hs_code'][:4]}(?:\.?\d{{2}})?(?!\d)", text) for s in suppliers)


def has_risk_keyword(text: str) -> bool:
    return any(p.search(text) for p in _compiled()["risk"])


def is_relevant(item: dict, suppliers: list[dict]) -> bool:
    text = item_text(item)
    if not has_risk_keyword(text):
        return False
    return bool(find_countries(text) or find_places(text, suppliers) or mentions_heading(text, suppliers))


def prefilter(items: list[dict], suppliers: list[dict]) -> tuple[list[dict], dict]:
    """``(kept items, {"in": n, "out": k})``. Logs the counts so cost per day can be reported."""
    kept = [item for item in items if is_relevant(item, suppliers)]
    stats = {"in": len(items), "out": len(kept)}
    log.info("prefilter kept %d of %d items", stats["out"], stats["in"])
    return kept, stats
