"""Build ``data/archive/news/gdelt.jsonl`` from GDELT's raw GKG 2.1 files instead of the DOC 2.0 API.

Owner: Parth (written by Alan as a fallback). ``fetch_gdelt.py`` asks the DOC API, which rate-limits whole
networks for days (HTTP 429 on the first request). The same news is published as static 15-minute GKG
files at ``data.gdeltproject.org``, which are not rate-limited. This script streams those files for the
window, keeps only matching articles and writes the **same schema and item ids** as ``fetch_gdelt.py``,
so nothing downstream changes. Metadata only, never article text.

Selection mirrors the DOC query ``(keywords) <country> sourcelang:english``:

* English: the GKG main feed is English-language sources only (translations are a separate feed).
* Country: one of the 15 supplier countries is a GKG location in the article, or is named in the title.
* Keyword: a keyword is in the title, or the article carries the GKG theme mapped to that keyword
  (``THEMES``). GDELT's full-text search is not available here; themes stand in for body matches.
* Cap (the archive must stay under 25 MB; ``fetch_gdelt.py`` allowed 250 per country per 10 days):
  per country per day, up to ``RELEVANT_PER_DAY`` articles the Intelligence pre-filter passes, evenly
  spaced through the day, plus up to ``OTHER_PER_DAY`` other matches (title matches first) so the
  pre-filter still has realistic noise to drop. Without the split, theme-only noise filled the small
  countries' caps while relevant US, China and Canada articles were cut.

Downloads are checked against the md5 in GDELT's master file list. Each file's matches are cached, so a
rerun after an interruption skips finished files. The full default window is about 9,100 files and
40 GB, streamed and never kept; with 8 workers it takes roughly half an hour.

    python scripts/fetch_gdelt_bulk.py [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--dry-run]
"""

import csv
import hashlib
import html
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from _fetch_common import session, window_args, write_jsonl
from fetch_gdelt import COUNTRIES, REL

MASTER = "https://data.gdeltproject.org/gdeltv2/masterfilelist.txt"
SOURCE = "https://data.gdeltproject.org/gdeltv2/ (GKG 2.1 raw files)"
WORKERS = 8
RELEVANT_PER_DAY = 40  # per country per day, articles the Intelligence pre-filter passes
OTHER_PER_DAY = 5  # per country per day, other matches the pre-filter should drop
TRIES = 3
CACHE = Path(os.environ.get("RISKRADAR_GKG_CACHE") or Path(tempfile.gettempdir()) / "riskradar_gkg")

#: GDELT locations use FIPS 10-4 country codes, not ISO.
FIPS = {"CN": "CH", "MX": "MX", "US": "US", "TW": "TW", "VN": "VM", "IN": "IN", "DE": "GM", "CA": "CA",
        "KR": "KS", "MY": "MY", "JP": "JA", "TR": "TU", "IT": "IT", "BD": "BG", "TH": "TH"}  # fmt: skip
NAMES = {iso: name.strip('"') for iso, name in COUNTRIES.items()}
TITLE_COUNTRY = {iso: re.compile(rf"\b{re.escape(name)}\b", re.IGNORECASE) for iso, name in NAMES.items()}

#: keyword (as in ``fetch_gdelt.KEYWORDS``) -> (title pattern, GKG theme prefixes that stand in for it)
KEYWORDS = {
    "tariff": (r"\btariffs?\b", ("ECON_TARIFF", "TAX_TARIFF", "WB_778_NON_TARIFF_MEASURES")),
    "export ban": (r"\bexport bans?\b", ()),
    "export control": (r"\bexport controls?\b", ()),
    "port strike": (r"\bport strikes?\b|\bdock(?:worker)?s? strike", ()),
    "port closure": (r"\bport closures?\b|\bports? (?:closed|shut)\b", ()),
    "factory fire": (r"\b(?:factory|plant|warehouse) (?:fire|blaze)", ()),
    "flood": (r"\bflood", ("NATURAL_DISASTER_FLOOD", "NATURAL_DISASTER_FLASH_FLOOD")),
    "typhoon": (r"\btyphoons?\b", ("NATURAL_DISASTER_TYPHOON",)),
    "hurricane": (r"\bhurricanes?\b", ("NATURAL_DISASTER_HURRICANE",)),
    "sanctions": (r"\bsanction", ("SANCTIONS",)),
    "customs": (r"\bcustoms\b", ("WB_774_CUSTOMS_AND_BORDER_MANAGEMENT",)),
}
TITLE_KW = {k: re.compile(p, re.IGNORECASE) for k, (p, _) in KEYWORDS.items()}
_TITLE = re.compile(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>", re.DOTALL)
_FILE = re.compile(r"/(\d{14})\.gkg\.csv\.zip$", re.IGNORECASE)
csv.field_size_limit(2**31 - 1)  # GKG rows carry very long theme and location fields
# GKG 2.1 columns used
DATE, SOURCE_NAME, URL, V2THEMES, LOCATIONS, EXTRAS = 1, 3, 4, 8, 9, 26


def _keyword(title: str, themes: set[str]) -> tuple[str, bool] | None:
    """``(keyword, matched_in_title)`` for the first keyword the article matches, or None."""
    for kw, pattern in TITLE_KW.items():
        if pattern.search(title):
            return kw, True
    for kw, (_, prefixes) in KEYWORDS.items():
        if prefixes and any(t.startswith(prefixes) for t in themes):
            return kw, False
    return None


def _countries(title: str, locations: str) -> list[str]:
    codes = {loc.split("#")[2] for loc in locations.split(";") if loc.count("#") >= 2}
    return [iso for iso, fips in FIPS.items() if fips in codes or TITLE_COUNTRY[iso].search(title)]


def _matches(text: str) -> list[dict]:
    """Candidate rows from one GKG file's text."""
    out = []
    for row in csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE):
        if len(row) <= EXTRAS or row[2] != "1":  # 1 = web article with a URL
            continue
        found = _TITLE.search(row[EXTRAS])
        title = " ".join(html.unescape(found.group(1)).split())[:300] if found else ""
        if not title:
            continue
        themes = {t.split(",")[0] for t in row[V2THEMES].split(";") if t}
        hit = _keyword(title, themes)
        countries = _countries(title, row[LOCATIONS]) if hit else []
        if not countries:
            continue
        url = row[URL]
        out.append({"url": url, "seen": row[DATE], "title": title, "domain": row[SOURCE_NAME] or urlparse(url).hostname,
                    "keyword": hit[0], "in_title": hit[1], "countries": countries})  # fmt: skip
    return out


def _download(s, url: str, md5: str) -> str:
    """The verified, unzipped text of one GKG file (raises on any failure)."""
    resp = s.get(url, timeout=120)
    resp.raise_for_status()
    if hashlib.md5(resp.content).hexdigest() != md5:
        raise ValueError("md5 mismatch")
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        return z.read(z.namelist()[0]).decode("utf-8", errors="replace")


def _process(url: str, md5: str) -> tuple[str, int | None, str]:
    """Download, verify and filter one file into the cache: ``(url, matches or None, last error)``."""
    cached = CACHE / (_FILE.search(url).group(1) + ".json")
    if cached.is_file():
        return url, len(json.loads(cached.read_text(encoding="utf-8"))), ""
    s, error = session(), ""
    for _ in range(TRIES):
        try:
            text = _download(s, url, md5)
        except Exception as exc:  # noqa: BLE001 - network, HTTP, md5 or zip error: retry, then report it
            error = f"{type(exc).__name__}: {exc}"
            continue
        rows = _matches(text)
        cached.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        return url, len(rows), ""
    return url, None, error


def _files(start: date, end: date) -> list[tuple[str, str]]:
    """``(url, md5)`` of every GKG file stamped within ``start``..``end`` (inclusive, UTC)."""
    text = session().get(MASTER, timeout=300).text
    lo, hi = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    files = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and (m := _FILE.search(parts[2])) and lo <= m.group(1)[:8] <= hi:
            files.append((parts[2].replace("http://", "https://", 1), parts[1]))
    return files


def _spread(items: list[dict], cap: int) -> list[dict]:
    """At most ``cap`` of the time-ordered ``items``, evenly spaced through the day."""
    if len(items) <= cap:
        return items
    return [items[i * len(items) // cap] for i in range(cap)]


def _select(candidates: list[dict]) -> list[dict]:
    """Archive rows, one per URL, capped per country per day (see the module docstring)."""
    from src.intel.prefilter import find_countries, is_relevant
    from src.provenance import load_suppliers

    suppliers = load_suppliers()
    by_url: dict[str, dict] = {}
    for c in sorted(candidates, key=lambda c: (c["seen"], c["url"])):
        by_url.setdefault(c["url"], c)  # first time GDELT saw the URL
    relevant: dict[tuple[str, str], list[dict]] = defaultdict(list)
    other: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for c in by_url.values():
        day = c["seen"][:8]
        if is_relevant({"title": c["title"]}, suppliers):
            for iso in find_countries(c["title"]):  # the countries the pre-filter will see
                relevant[(iso, day)].append(c)
        else:
            for iso in c["countries"]:
                other[(iso, day)].append(c)
    kept: dict[str, dict] = {}
    for (iso, _), items in sorted(relevant.items()):
        for c in _spread(items, RELEVANT_PER_DAY):
            kept.setdefault(c["url"], {**c, "query": f"gkg: {NAMES[iso]} {c['keyword']}"})
    for (iso, _), items in sorted(other.items()):
        title_first = [c for c in items if c["in_title"]] + [c for c in items if not c["in_title"]]
        for c in title_first[:OTHER_PER_DAY]:
            kept.setdefault(c["url"], {**c, "query": f"gkg: {NAMES[iso]} {c['keyword']}"})
    rows = []
    for c in kept.values():
        seen = c["seen"]
        rows.append({"item_id": "GDELT-" + hashlib.sha1(c["url"].encode()).hexdigest()[:10],
                     "published_at": f"{seen[0:4]}-{seen[4:6]}-{seen[6:8]}", "title": c["title"], "url": c["url"],
                     "domain": c["domain"] or "", "source_country": "", "language": "English",
                     "query": c["query"]})  # fmt: skip
    return sorted(rows, key=lambda r: (r["published_at"], r["item_id"]))


def main() -> None:
    args = window_args(__doc__.splitlines()[0], pre_days=35)
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    CACHE.mkdir(parents=True, exist_ok=True)
    files = _files(start, end)
    print(f"{len(files)} GKG files from {start} to {end}; cache {CACHE}", flush=True)
    skipped = []
    with ProcessPoolExecutor(WORKERS) as pool:
        futures = [pool.submit(_process, url, md5) for url, md5 in files]
        for done, future in enumerate(as_completed(futures), 1):
            url, n, error = future.result()
            if n is None:
                skipped.append(f"{url} ({error})")
            if done % 200 == 0 or done == len(files):
                print(f"{done}/{len(files)} files, {len(skipped)} skipped", flush=True)
    candidates = []
    for url, _ in files:
        cached = CACHE / (_FILE.search(url).group(1) + ".json")
        if cached.is_file():
            candidates += json.loads(cached.read_text(encoding="utf-8"))
    rows = _select(candidates)
    print(f"{len(candidates)} matching articles, {len(rows)} kept", flush=True)
    if skipped:
        print(f"{len(skipped)} files skipped (missing or failed after {TRIES} tries); rerun to retry them:")
        for line in skipped[:20]:
            print("  " + line)
    if not args.dry_run:
        write_jsonl(REL, rows, SOURCE, window={"start": args.start, "end": args.end}, method="gkg-bulk",
                    relevant_per_country_per_day=RELEVANT_PER_DAY, other_per_country_per_day=OTHER_PER_DAY,
                    files=len(files), files_skipped=len(skipped))  # fmt: skip


if __name__ == "__main__":
    sys.exit(main())
