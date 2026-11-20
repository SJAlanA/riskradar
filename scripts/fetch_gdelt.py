"""Fetch GDELT DOC 2.0 article metadata into ``data/archive/news/gdelt.jsonl``. Owner: Parth.

One query per supplier country and 10-day chunk, with all risk keywords OR-ed together, English sources
only (15 countries x 10 chunks = 150 requests). Stores metadata only (title, url, date, domain, source
country, query), never article text. GDELT asks for at most one request every 5 seconds and throttles
bursts for minutes, so requests are 10 s apart and a full run takes about 30 minutes. A chunk that hits
the 250-record cap is reported, so it can be split. The window starts 35 days before the replay window so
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
PAUSE_S = 10.0  # GDELT's minimum is 5 s; going slower avoids its multi-minute throttling
RETRY_TRIES = 4  # on 429 wait 60, 120, 180, 240 s: short retries only extend GDELT's throttling
RETRY_PAUSE_S = 60.0
MAX_RECORDS = 250
CHUNK_DAYS = 10  # artlist returns at most 250 records per query, so the window is split into short chunks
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
    skipped: list[str] = []
    terms = " OR ".join(KEYWORDS)
    for country in COUNTRIES.values():
        query = f"({terms}) {country} sourcelang:english"
        chunk = start
        while chunk <= end:
            chunk_end = min(chunk + timedelta(days=CHUNK_DAYS - 1), end)
            span = f"{country} {chunk}..{chunk_end}"
            try:
                data = get(s, API, params={"query": query, "mode": "artlist", "format": "json",
                                           "maxrecords": MAX_RECORDS, "sort": "datedesc",
                                           "startdatetime": _stamp(chunk), "enddatetime": _stamp(chunk_end, end=True)},
                           tries=RETRY_TRIES, pause=RETRY_PAUSE_S)  # fmt: skip
            except RuntimeError:
                # still throttled after the long back-off: skip this span and keep going (a rerun fills it in)
                skipped.append(span)
                print(f"{span}: SKIPPED (rate-limited)", flush=True)
            else:
                articles = (data or {}).get("articles") or []
                found += _rows(articles, query)
                capped = "  (hit the 250 cap: some articles missing)" if len(articles) >= MAX_RECORDS else ""
                print(f"{span}: {len(articles)}{capped}", flush=True)
            time.sleep(PAUSE_S)
            chunk = chunk_end + timedelta(days=1)
        _save(found, args)  # checkpoint after every country so one failure never loses the whole run
    rows = _save(found, args)
    print(f"{len(found)} fetched, {len(rows)} unique items", flush=True)
    if skipped:
        print(f"{len(skipped)} spans skipped after retries; rerun this script to fill them in:")
        for span in skipped:
            print("  " + span)


def _save(found: list[dict], args) -> list[dict]:
    rows = merge_jsonl(REL, found)
    if not args.dry_run:
        write_jsonl(REL, rows, API, window={"start": args.start, "end": args.end}, queries=len(COUNTRIES))
    return rows


if __name__ == "__main__":
    main()
