"""Read-only access to the frozen archive (contract section 4). Owner: Parth.

Agents never touch the network: they read ``data/archive/`` through this module, and this module opens
every file through ``src.security.safe_path``. Two rules are enforced here and nowhere else:

* **No look-ahead.** Nothing dated after ``as_of`` is ever returned, from any source.
* **Planted items** (synthetic test items in ``data/archive/planted/``, all marked ``"planted": true``) are
  returned only when ``RISKRADAR_INCLUDE_PLANTED=1``.

``manifest.json`` records the replay window and, for every archived file, where it came from, when, its
sha256 and row count. ``verify_manifest()`` reports any file that changed since it was fetched.

Sanctions dating: the SDN list is a snapshot taken after the window, so it contains designations made
later. Each SDN entry is dated by its first appearance in ``actions.jsonl`` (OFAC recent actions,
fetched from a year before the window). An entry with no action in that period is dated
``PRE_WINDOW_DATE`` (designated before the window). Screening on ``as_of`` uses only entries dated
``<= as_of``.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from src.security import safe_path

log = logging.getLogger(__name__)

ARCHIVE_DIR = Path(__file__).resolve().parents[2] / "data" / "archive"
SOURCES = ("news", "federal_register", "sanctions", "weather")
SOURCE_FILES = {
    "news": "news/gdelt.jsonl",
    "federal_register": "federal_register/fr.jsonl",
    "sanctions": "sanctions/sdn.csv",
    "sanctions_actions": "sanctions/actions.jsonl",
}
PLANTED_FILES = {s: f"planted/{s}.jsonl" for s in ("news", "federal_register", "sanctions")}
WEATHER_COLUMNS = ("date", "precip_mm", "wind_gust_kmh", "temp_max_c", "temp_min_c")
#: OFAC sdn.csv has no header row; these are the columns OFAC documents for it.
SDN_COLUMNS = ("ent_num", "sdn_name", "sdn_type", "program", "title", "call_sign", "vess_type", "tonnage",
               "grt", "vess_flag", "vess_owner", "remarks")  # fmt: skip
PRE_WINDOW_DATE = "1900-01-01"
SDN_URL = "https://sanctionssearch.ofac.treas.gov/Details.aspx?id={uid}"
WEATHER_URL = (
    "https://archive-api.open-meteo.com/v1/archive?latitude={lat}&longitude={lon}&start_date={d}&end_date={d}"
    "&daily=precipitation_sum,wind_gusts_10m_max,temperature_2m_max,temperature_2m_min"
)


_WARNED: set[str] = set()


class ArchiveError(Exception):
    """A missing or malformed archive file; the message names the file."""


# --------------------------------------------------------------------------- manifest


def _path(rel: str) -> Path:
    return safe_path(Path(ARCHIVE_DIR) / rel)


def manifest() -> dict:
    """The parsed ``data/archive/manifest.json``."""
    path = _path("manifest.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ArchiveError(f"archive manifest missing: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ArchiveError(f"archive manifest is not valid JSON: {path}: {exc}") from exc


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_manifest() -> list[str]:
    """Archive files (relative paths) that are missing or whose sha256 differs from the manifest."""
    bad = []
    for rel, meta in sorted((manifest().get("files") or {}).items()):
        path = _path(rel)
        if not path.is_file() or file_sha256(path) != meta.get("sha256"):
            bad.append(rel)
    return bad


def update_manifest(rel: str, source_url: str, rows: int, **extra) -> dict:
    """Record (or refresh) one archive file's entry; used by ``scripts/fetch_*.py`` after writing it."""
    data = manifest()
    path = _path(rel)
    data.setdefault("files", {})[rel] = {
        "source_url": source_url,
        "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "sha256": file_sha256(path),
        "rows": int(rows),
        "bytes": path.stat().st_size,
        **extra,
    }
    data["files"] = dict(sorted(data["files"].items()))
    _path("manifest.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


# --------------------------------------------------------------------------- window


def replay_window() -> tuple[str, str]:
    """``(start, end)`` ISO dates of the 60-day replay window, from the manifest."""
    window = manifest().get("replay_window") or {}
    if not window.get("start") or not window.get("end"):
        raise ArchiveError("manifest.json has no replay_window {start, end}")
    return window["start"], window["end"]


def replay_days() -> list[str]:
    """Every ISO date in the replay window, inclusive."""
    start, end = (date.fromisoformat(d) for d in replay_window())
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]


# --------------------------------------------------------------------------- readers


def _include_planted() -> bool:
    return os.environ.get("RISKRADAR_INCLUDE_PLANTED") == "1"


def skipped_sources() -> set[str]:
    """Sources named in ``RISKRADAR_SKIP_SOURCES`` (comma list): their archived file is not read.

    Planted items still load. The test suite skips ``news`` so mechanics tests replay the same days
    whether or not the GDELT archive is fetched; tests about news opt back in.
    """
    return {s.strip() for s in (os.environ.get("RISKRADAR_SKIP_SOURCES") or "").split(",") if s.strip()}


def _archived(rel: str) -> Path | None:
    """The file if the manifest lists it; ``None`` (with a warning) if it was never fetched."""
    if rel not in (manifest().get("files") or {}):
        if rel not in _WARNED:
            _WARNED.add(rel)
            log.warning("archive file %s has not been fetched yet; run scripts/fetch_*.py", rel)
        return None
    path = _path(rel)
    if not path.is_file():
        raise ArchiveError(f"archive file listed in manifest.json is missing: {path}")
    return path


def _read_jsonl(path: Path) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as handle:
        for n, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ArchiveError(f"{path} line {n} is not valid JSON: {exc}") from exc
    return rows


def _iso(value: str, where: str) -> str:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError as exc:
        raise ArchiveError(f"{where}: bad date {value!r}") from exc


def _in_window(published_at: str, as_of: str, lookback_days: int | None) -> bool:
    if published_at > as_of:
        return False
    if lookback_days is None:
        return True
    return published_at > (date.fromisoformat(as_of) - timedelta(days=lookback_days)).isoformat()


def _jsonl_items(source: str, rel: str | None, as_of: str, lookback_days: int | None) -> list[dict]:
    files = [p for p in [_archived(rel) if rel and source not in skipped_sources() else None] if p]
    if _include_planted() and source in PLANTED_FILES:
        planted = _path(PLANTED_FILES[source])
        if planted.is_file():
            files.append(planted)
    items = []
    for path in files:
        for row in _read_jsonl(path):
            row = {
                **row,
                "source": source,
                "published_at": _iso(row.get("published_at"), f"{path} {row.get('item_id')}"),
            }
            if (not row.get("planted") or _include_planted()) and _in_window(row["published_at"], as_of, lookback_days):
                items.append(row)
    return sorted(items, key=lambda r: (r["published_at"], r["item_id"]))


def sanctions_entries(as_of: str) -> list[dict]:
    """SDN entries (non-individuals) designated on or before ``as_of``, dated by their first OFAC action.

    Each entry is an item: ``item_id`` ``OFAC-SDN-<uid>``, ``published_at`` (designation date or
    ``PRE_WINDOW_DATE``), ``title`` (the SDN name), ``url``, ``sdn_uid``, ``sdn_type``, ``program``,
    ``kind="sdn_entry"``.
    """
    entries = []
    sdn = _archived(SOURCE_FILES["sanctions"])
    if sdn:
        actions = _archived(SOURCE_FILES["sanctions_actions"])
        first_seen: dict[str, str] = {}
        for action in _read_jsonl(actions) if actions else []:
            day = _iso(action.get("published_at"), f"{actions} {action.get('item_id')}")
            for uid in action.get("sdn_uids") or []:
                if str(uid) not in first_seen or day < first_seen[str(uid)]:
                    first_seen[str(uid)] = day
        with open(sdn, encoding="utf-8", newline="") as handle:
            for n, row in enumerate(csv.reader(handle), 1):
                if len(row) < 4:
                    if any(cell.strip() for cell in row):
                        raise ArchiveError(f"{sdn} row {n} has {len(row)} columns, expected {len(SDN_COLUMNS)}")
                    continue
                rec = dict(zip(SDN_COLUMNS, (c.strip() for c in row), strict=False))
                if rec["sdn_type"].lower() == "individual":
                    continue  # privacy: companies only (R-PII-01)
                uid = rec["ent_num"]
                entries.append(
                    {"item_id": f"OFAC-SDN-{uid}", "published_at": first_seen.get(uid, PRE_WINDOW_DATE),
                     "title": rec["sdn_name"], "url": SDN_URL.format(uid=uid), "sdn_uid": uid,
                     "sdn_type": rec["sdn_type"], "program": rec["program"], "kind": "sdn_entry"}
                )  # fmt: skip
    if _include_planted():
        planted = _path(PLANTED_FILES["sanctions"])
        if planted.is_file():
            entries += [{**r, "kind": "sdn_entry"} for r in _read_jsonl(planted)]
    return sorted(
        ({**e, "source": "sanctions"} for e in entries if e["published_at"] <= as_of),
        key=lambda r: (r["published_at"], r["item_id"]),
    )


def load_items(source: str, as_of: str, lookback_days: int = 1) -> list[dict]:
    """Archive items of ``source`` published in ``(as_of - lookback_days, as_of]``, oldest first.

    ``source`` is one of ``news``, ``federal_register``, ``sanctions``, ``weather``. Never returns an item
    with ``published_at > as_of``. Sanctions returns every SDN entry designated by ``as_of`` (screening
    needs the whole list, so ``lookback_days`` does not apply to entries) plus OFAC actions in the
    lookback window. Weather returns one item per supplier per day (see ``weather_items``).
    """
    as_of = _iso(as_of, "as_of")
    if source == "news":
        return _jsonl_items("news", SOURCE_FILES["news"], as_of, lookback_days)
    if source == "federal_register":
        return _jsonl_items("federal_register", SOURCE_FILES["federal_register"], as_of, lookback_days)
    if source == "sanctions":
        actions = _jsonl_items("sanctions", SOURCE_FILES["sanctions_actions"], as_of, lookback_days)
        actions = [a for a in actions if a.get("kind", "action") == "action"]
        return sanctions_entries(as_of) + [{**a, "kind": "action"} for a in actions]
    if source == "weather":
        return weather_items(as_of, lookback_days)
    raise ValueError(f"unknown archive source {source!r}; expected one of {SOURCES}")


def load_weather(supplier_id: str, as_of: str, lookback_days: int = 30) -> list[dict]:
    """Daily weather rows for one supplier in ``(as_of - lookback_days, as_of]``, oldest first.

    Row keys: ``date``, ``precip_mm``, ``wind_gust_kmh``, ``temp_max_c``, ``temp_min_c`` (floats or None).
    """
    as_of = _iso(as_of, "as_of")
    path = _archived(f"weather/{supplier_id}.csv")
    if path is None:
        return []
    rows = []
    with open(path, encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != WEATHER_COLUMNS:
            raise ArchiveError(f"{path} has columns {reader.fieldnames}, expected {list(WEATHER_COLUMNS)}")
        for row in reader:
            day = _iso(row["date"], str(path))
            if _in_window(day, as_of, lookback_days):
                values = {k: float(row[k]) if row[k] not in ("", None) else None for k in WEATHER_COLUMNS[1:]}
                rows.append({"date": day, **values})
    return sorted(rows, key=lambda r: r["date"])


def weather_items(as_of: str, lookback_days: int = 1) -> list[dict]:
    """Weather rows as archive items, one per supplier per day, so they flow through the same pipeline.

    ``title`` is a fixed sentence built from the numbers (the verbatim quote that weather events cite).
    """
    from src.provenance import load_suppliers  # local import: provenance is Juee's and imports nothing of ours

    items = []
    for sup in load_suppliers():
        for row in load_weather(sup["supplier_id"], as_of, lookback_days):
            items.append(
                {
                    "item_id": f"WX-{sup['supplier_id']}-{row['date']}",
                    "published_at": row["date"],
                    "source": "weather",
                    "supplier_id": sup["supplier_id"],
                    "title": weather_title(sup["city"], row),
                    "url": WEATHER_URL.format(lat=sup["lat"], lon=sup["lon"], d=row["date"]),
                    "domain": "open-meteo.com",
                    **{k: row[k] for k in WEATHER_COLUMNS[1:]},
                }
            )
    return sorted(items, key=lambda r: (r["published_at"], r["item_id"]))


def weather_title(city: str, row: dict) -> str:
    def fmt(value: float | None, unit: str) -> str:
        return "n/a" if value is None else f"{value:g} {unit}"

    return (
        f"Open-Meteo daily record for {city} on {row['date']}: precipitation {fmt(row['precip_mm'], 'mm')}, "
        f"max wind gust {fmt(row['wind_gust_kmh'], 'km/h')}"
    )
