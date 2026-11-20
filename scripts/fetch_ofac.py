"""Fetch the OFAC SDN list and dated "recent actions" into ``data/archive/sanctions/``. Owner: Parth.

* ``sdn.csv``: the SDN list snapshot, **non-individual entries only** (companies, vessels, aircraft).
  Individuals are dropped at fetch time: the system screens supplier companies, so it never needs a
  person's name (privacy, R-PII-01).
* ``actions.jsonl``: OFAC recent actions from a year before the window to its end, each with the SDN
  names it added and the ``sdn_uids`` those names resolve to in the snapshot.

**Look-ahead.** The snapshot is taken today, after the window, so it holds later designations.
``src.data.archive.sanctions_entries`` dates each entry by its first action in ``actions.jsonl``; an
entry with no action in that period is treated as designated before the window. Recent-action pages
are HTML, so name extraction is heuristic: an action whose names cannot be parsed is still stored
(``names: []``), and ``data/archive/README.md`` reports how many entries were dated this way.

    python scripts/fetch_ofac.py [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--dry-run]
"""

import csv
import html
import io
import re
import time
from datetime import date

import requests
from _fetch_common import check_size, get, merge_jsonl, session, window_args, write_jsonl

from src.data import archive
from src.intel.sanctions import normalize_name

SDN_URLS = (
    "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/SDN.CSV",
    "https://www.treasury.gov/ofac/downloads/sdn.csv",
)
ACTIONS_INDEX = "https://ofac.treasury.gov/recent-actions"
ACTION_LINK = re.compile(r'href="(/recent-actions/(\d{8})(?:[-_]?\d*)?)"[^>]*>(.*?)</a>', re.DOTALL)
# An SDN entry in an action notice: "NAME (a.k.a. ...), address...; ... [PROGRAM]."
ENTRY = re.compile(
    r"(?:^|\n|<p>|<br\s*/?>)\s*([A-Z0-9][A-Z0-9 .,&'\-/]{3,120}?)\s*(?:\(a\.k\.a\.|,|;)[^\n<]*?\[[A-Z0-9\-]+\]"
)
REL_SDN, REL_ACTIONS = "sanctions/sdn.csv", "sanctions/actions.jsonl"


def fetch_sdn(s) -> tuple[list[list[str]], str]:
    for url in SDN_URLS:
        try:
            text = get(s, url, expect_json=False)
        except (requests.RequestException, RuntimeError) as exc:  # try the next mirror
            print(f"{url}: {exc}")
            continue
        rows = [r for r in csv.reader(io.StringIO(text)) if len(r) >= 4]
        companies = [r for r in rows if r[2].strip().lower() != "individual"]
        print(f"SDN: {len(rows)} entries, {len(companies)} non-individual kept")
        return companies, url
    raise SystemExit("could not download the SDN list from any mirror")


def _strip_tags(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", text))


def fetch_actions(s, start: str, end: str, sdn_rows: list[list[str]]) -> list[dict]:
    by_name: dict[str, list[str]] = {}
    for row in sdn_rows:
        by_name.setdefault(normalize_name(row[1]), []).append(row[0].strip())
    actions, page = [], 0
    while True:
        index = get(s, ACTIONS_INDEX, params={"page": page}, expect_json=False)
        links = ACTION_LINK.findall(index)
        if not links:
            break
        dates = []
        for path, stamp, title in links:
            day = date(int(stamp[:4]), int(stamp[4:6]), int(stamp[6:8])).isoformat()
            dates.append(day)
            if not (start <= day <= end):
                continue
            body = get(s, "https://ofac.treasury.gov" + path, expect_json=False)
            names = sorted({m.strip(" ,.") for m in ENTRY.findall(body)})
            uids = sorted({uid for n in names for uid in by_name.get(normalize_name(n), [])})
            actions.append({"item_id": f"OFAC-ACT-{path.rsplit('/', 1)[-1]}", "published_at": day,
                            "title": _strip_tags(title).strip()[:300], "url": "https://ofac.treasury.gov" + path,
                            "names": names, "sdn_uids": uids, "kind": "action"})  # fmt: skip
            print(f"{day} {len(names)} names, {len(uids)} matched to the snapshot")
            time.sleep(1)
        if min(dates) < start:
            break
        page += 1
    return actions


def main() -> None:
    args = window_args(__doc__.splitlines()[0], pre_days=365)
    s = session()
    rows, url = fetch_sdn(s)
    actions = merge_jsonl(REL_ACTIONS, fetch_actions(s, args.start, args.end, rows))
    if args.dry_run:
        return
    path = archive.ARCHIVE_DIR / REL_SDN
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(
            sorted(rows, key=lambda r: int(r[0]) if r[0].isdigit() else 0)
        )
    dated = len({u for a in actions for u in a["sdn_uids"]})
    archive.update_manifest(REL_SDN, url, len(rows), individuals_dropped=True, entries_dated_by_actions=dated)
    write_jsonl(REL_ACTIONS, actions, ACTIONS_INDEX, window={"start": args.start, "end": args.end})
    check_size()


if __name__ == "__main__":
    main()
