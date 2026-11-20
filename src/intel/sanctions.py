"""Sanctions screening of supplier names against SDN entries (contract sections 9 and 10). Owner: Parth.

The system never declares a match. A score at or above ``sanctions_match.ambiguous`` raises a blocking
``SANCTIONS_MATCH`` for the analyst (a score at or above ``hit`` is described as "probable").

``name_score`` = max of three similarity ratios on normalised names: plain ``ratio``,
``token_sort_ratio`` (word order) and ``ratio`` with spaces removed ("Cantonfield" vs "Canton Field").
The ratios are rapidfuzz's; ``_indel_ratio`` reproduces ``rapidfuzz.fuzz.ratio`` exactly (normalised
Indel similarity) for environments without the wheel, and ``tests/test_intelligence.py`` checks parity.
"""

import re
import unicodedata

try:
    from rapidfuzz import fuzz as _fuzz
except ImportError:  # pragma: no cover - exercised only where rapidfuzz is not installed
    _fuzz = None

# Legal-form tokens removed from the end of a name ("co ltd", "s de rl", "sdn bhd", "gmbh" ...).
LEGAL_SUFFIXES = frozenset(
    {"co", "company", "ltd", "limited", "llc", "inc", "incorporated", "corp", "corporation", "gmbh", "sa",
     "s", "de", "cv", "rl", "srl", "sdn", "bhd", "jsc", "kk", "pvt", "private", "plc", "ag", "bv", "nv",
     "spa", "oy", "ab", "sarl", "pte", "lp", "llp", "pjsc", "ojsc", "cjsc", "zao", "ooo", "as", "the"}
)  # fmt: skip


def normalize_name(name: str) -> str:
    """Lowercase, accents and punctuation removed, ``&`` -> ``and``, trailing legal suffixes dropped.

    ``"Lantern Bay Circuitworks Co., Ltd."`` -> ``"lantern bay circuitworks"``.
    """
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower().replace("&", " and ")
    text = text.replace(".", "")
    tokens = re.sub(r"[^a-z0-9]+", " ", text).split()
    while len(tokens) > 1 and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _lcs(a: str, b: str) -> int:
    prev = [0] * (len(b) + 1)
    for ch in a:
        cur = [0]
        for j, other in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if ch == other else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def _indel_ratio(a: str, b: str) -> float:
    """``rapidfuzz.fuzz.ratio``: 100 * (1 - indel_distance / (len(a) + len(b)))."""
    total = len(a) + len(b)
    return 100.0 if total == 0 else 100.0 * (2 * _lcs(a, b)) / total


def ratio(a: str, b: str) -> float:
    return float(_fuzz.ratio(a, b)) if _fuzz else _indel_ratio(a, b)


def token_sort_ratio(a: str, b: str) -> float:
    return ratio(" ".join(sorted(a.split())), " ".join(sorted(b.split())))


def name_score(a: str, b: str) -> float:
    """Similarity 0-100 of two organisation names after ``normalize_name``."""
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    return round(max(ratio(na, nb), token_sort_ratio(na, nb), ratio(na.replace(" ", ""), nb.replace(" ", ""))), 1)


def screen(suppliers: list[dict], entries: list[dict], as_of: str, thresholds: dict) -> list[dict]:
    """Supplier/SDN pairs scoring at or above ``thresholds["ambiguous"]``, best first.

    Only entries dated on or before ``as_of`` and only non-individuals are screened. Each hit:
    ``{supplier_id, supplier_name, sdn_uid, sdn_name, program, listed_on, item_id, url, score, probable}``.
    """
    hits = []
    for entry in entries:
        if entry.get("published_at", "") > as_of or str(entry.get("sdn_type", "")).lower() == "individual":
            continue
        for sup in suppliers:
            score = name_score(sup["name"], entry["title"])
            if score >= thresholds["ambiguous"]:
                hits.append(
                    {"supplier_id": sup["supplier_id"], "supplier_name": sup["name"], "sdn_uid": str(entry["sdn_uid"]),
                     "sdn_name": entry["title"], "program": entry.get("program"), "listed_on": entry["published_at"],
                     "item_id": entry["item_id"], "url": entry.get("url"), "score": score,
                     "probable": score >= thresholds["hit"]}
                )  # fmt: skip
    return sorted(hits, key=lambda h: (-h["score"], h["supplier_id"], h["sdn_uid"]))
