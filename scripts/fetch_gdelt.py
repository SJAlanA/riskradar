"""Fetch GDELT DOC 2.0 article metadata into ``data/archive/news/gdelt.jsonl``. Owner: Parth.

One query per supplier country x risk keyword, English sources only. Stores metadata only (title, url,
date, domain, source country, query), never article text. GDELT asks for at most one request every
5 seconds, so a full run takes about 15 minutes. The window starts 35 days before the replay window so
the causes of disruptions that hit early in the window are archived too.

    python scripts/fetch_gdelt.py [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--dry-run]
"""

import hashlib
import time
from datetime import date, timedelta
from urllib.parse import urlparse

from _fetch_common import get, merge_jsonl, session, window_args, write_jsonl

API = "https://api.gdeltproject.org/api/v2/doc/doc"
REL = "news/gdelt.jsonl"
PAUSE_S = 5.5
CHUNK_DAYS = 30  # artlist returns at most 250 records per query, so long windows are split
COUNTRIES = {
    "CN": "China", "MX": "Mexico", "US": '"United States"', "TW": "Taiwan", "VN": "Vietnam", "IN": "India",
    "DE": "Germany", "CA": "Canada", "KR": '"South Korea"', "MY": "Malaysia", "JP": "Japan", "TR": "Turkey",
    "IT": "Italy", "BD": "Bangladesh", "TH": "Thailand",
}  # fmt: skip
KEYWORDS = ("tariff", '"export ban"', '"export control"', '"port strike"', '"port closure"', '"factory fire"',
            "flood", "typhoon", "hurricane", "sanctions", "customs")  # fmt: skip


def _stamp(d: date, end: bool = False) -> str:
    return d.strftime("%Y%m%d") + ("235959" if end else "000000")


def _rows(articles: list[dict], query: str) -> list[dict]:
    rows = []
    for art in articles:
        url, seen = art.get("url"), art.get("seendate", "")
        if not url or len(seen) < 8:
            continue
        rows.append(
            {"item_id": "GDELT-" + hashlib.sha1(url.encode()).hexdigest()[:10],
             "published_at": f"{seen[0:4]}-{seen[4:6]}-{seen[6:8]}", "title": (art.get("title") or "").strip()[:300],
             "url": url, "domain": art.get("domain") or urlparse(url).hostname or "",
             "source_country": art.get("sourcecountry") or "", "language": art.get("language") or "", "query": query}
        )  # fmt: skip
    return rows


def main() -> None:
    args = window_args(__doc__.splitlines()[0], pre_days=35)
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    s = session()
    found: list[dict] = []
    for country in COUNTRIES.values():
        for keyword in KEYWORDS:
            query = f"{keyword} {country} sourcelang:english"
            chunk = start
            while chunk <= end:
                chunk_end = min(chunk + timedelta(days=CHUNK_DAYS - 1), end)
                data = get(s, API, params={"query": query, "mode": "artlist", "format": "json", "maxrecords": 250,
                                           "sort": "datedesc", "startdatetime": _stamp(chunk),
                                           "enddatetime": _stamp(chunk_end, end=True)})  # fmt: skip
                rows = _rows((data or {}).get("articles") or [], query)
                found += rows
                print(f"{query!r} {chunk}..{chunk_end}: {len(rows)}")
                time.sleep(PAUSE_S)
                chunk = chunk_end + timedelta(days=1)
    rows = merge_jsonl(REL, found)
    print(f"{len(found)} fetched, {len(rows)} unique items")
    if not args.dry_run:
        write_jsonl(
            REL, rows, API, window={"start": args.start, "end": args.end}, queries=len(COUNTRIES) * len(KEYWORDS)
        )


if __name__ == "__main__":
    main()
