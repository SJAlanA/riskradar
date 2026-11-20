"""Shared helpers for ``scripts/fetch_*.py`` (the only code that goes online). Owner: Parth.

Every fetch script is idempotent: it merges new rows with what is already archived (by ``item_id`` or
date), writes the file sorted, and refreshes the file's entry in ``data/archive/manifest.json`` (URL,
retrieval time, sha256, row count). Re-running with no new data leaves the file unchanged.

Set ``RISKRADAR_FETCH_CONTACT`` to a contact address to include it in the User-Agent, as some public
APIs ask; it is read from the environment and never written to the archive.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

from src.data import archive  # noqa: E402

MAX_ARCHIVE_BYTES = 25 * 1024 * 1024


def session() -> requests.Session:
    s = requests.Session()
    contact = os.environ.get("RISKRADAR_FETCH_CONTACT", "").strip()
    s.headers["User-Agent"] = "RiskRadar-coursework/1.0 (frozen research archive" + (f"; {contact})" if contact else ")")
    return s


def get(s: requests.Session, url: str, *, params=None, tries: int = 4, pause: float = 5.0, expect_json: bool = True):
    """GET with retries and backoff on 429/5xx; returns parsed JSON or text."""
    for attempt in range(tries):
        resp = s.get(url, params=params, timeout=60)
        if resp.status_code in (429, 500, 502, 503, 504):
            time.sleep(pause * (attempt + 1))
            continue
        resp.raise_for_status()
        if not expect_json:
            return resp.text
        try:
            return resp.json()
        except json.JSONDecodeError:
            time.sleep(pause * (attempt + 1))  # GDELT answers rate-limit hits with a plain-text page
    raise RuntimeError(f"giving up on {url} after {tries} tries")


def window_args(description: str, pre_days: int = 0) -> argparse.Namespace:
    """``--start``/``--end`` default to the manifest's replay window (start shifted back by ``pre_days``)."""
    start, end = archive.replay_window()
    default_start = (date.fromisoformat(start) - timedelta(days=pre_days)).isoformat()
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--start", default=default_start, help=f"first date (default {default_start})")
    parser.add_argument("--end", default=end, help=f"last date (default {end})")
    parser.add_argument("--dry-run", action="store_true", help="fetch and report counts without writing")
    return parser.parse_args()


def merge_jsonl(rel: str, rows: list[dict], key: str = "item_id") -> list[dict]:
    """Existing rows of ``data/archive/<rel>`` updated with ``rows`` by ``key``, sorted by date then key."""
    path = archive.ARCHIVE_DIR / rel
    merged: dict[str, dict] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                merged[row[key]] = row
    for row in rows:
        merged[row[key]] = row
    return sorted(merged.values(), key=lambda r: (r.get("published_at", ""), r[key]))


def write_jsonl(rel: str, rows: list[dict], source_url: str, **extra) -> None:
    path = archive.ARCHIVE_DIR / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    archive.update_manifest(rel, source_url, len(rows), **extra)
    check_size()


def check_size() -> None:
    total = sum(p.stat().st_size for p in archive.ARCHIVE_DIR.rglob("*") if p.is_file())
    print(f"archive size: {total / 1e6:.1f} MB")
    if total > MAX_ARCHIVE_BYTES:
        raise SystemExit(f"archive is {total / 1e6:.1f} MB, over the 25 MB limit; narrow the queries")
