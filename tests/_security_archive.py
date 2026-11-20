"""A small frozen archive in a temporary repo tree, for Parth's tests (not a conftest fixture).

``build_archive(tmp_path, monkeypatch)`` copies the real manifest and planted items, adds a few
archive-format rows for every source (some dated after the test day, to prove they never leak), points
``src.security.REPO_ROOT`` and ``src.data.archive.ARCHIVE_DIR`` at the copy and returns the archive dir.
"""

import csv
import json
import shutil
from pathlib import Path

from src import security
from src.data import archive

REAL_ARCHIVE = Path(__file__).resolve().parents[1] / "data" / "archive"
DAY = "2026-08-10"

NEWS = [
    {"item_id": "GDELT-n1", "published_at": "2026-08-09", "title": "Typhoon forces Kaohsiung port to suspend operations",
     "url": "https://www.reuters.com/a", "domain": "reuters.com", "source_country": "", "query": "typhoon Taiwan"},
    {"item_id": "GDELT-n2", "published_at": DAY, "title": "Canada steel plate faces new U.S. antidumping duties",
     "url": "https://www.bbc.co.uk/b", "domain": "bbc.co.uk", "source_country": "", "query": "tariff Canada"},
    {"item_id": "GDELT-n3", "published_at": DAY, "title": "Local bakery wins award",
     "url": "https://news.example/c", "domain": "news.example", "source_country": "", "query": "customs Italy"},
    {"item_id": "GDELT-n4", "published_at": "2026-08-11", "title": "FUTURE: China bans magnet exports",
     "url": "https://www.ft.com/d", "domain": "ft.com", "source_country": "", "query": "export ban China"},
]  # fmt: skip
FR = [
    {"item_id": "FR-2026-1", "published_at": DAY, "title": "Antidumping Duties on Steel Plate From Canada",
     "abstract": "Duties of 12 percent on subheading 7208.51 from Canada, effective September 15, 2026.",
     "url": "https://www.federalregister.gov/d/2026-1", "agencies": ["International Trade Administration"],
     "doc_type": "Notice", "effective_date": "2026-09-15"},
    {"item_id": "FR-2026-2", "published_at": "2026-08-12", "title": "FUTURE notice", "abstract": "",
     "url": "https://www.federalregister.gov/d/2026-2", "agencies": [], "doc_type": "Rule"},
]  # fmt: skip
SDN = [
    ["9001", "OLD HARBOR TRADING CO., LTD.", "-0-", "SDGT"],
    ["9002", "NEW DESIGNATED METALS LLC", "-0-", "RUSSIA-EO14024"],
    ["9003", "HAEUNDAE MOTORWORKS", "individual", "SDGT"],  # an individual: never screened or returned
]
ACTIONS = [{"item_id": "OFAC-ACT-20260812", "published_at": "2026-08-12", "title": "Russia-related Designations",
            "url": "https://ofac.treasury.gov/recent-actions/20260812", "names": ["NEW DESIGNATED METALS LLC"],
            "sdn_uids": ["9002"], "kind": "action"}]  # fmt: skip


def _jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def weather_rows(start_day: int = 1, end_day: int = 14, storm: dict | None = None) -> list[dict]:
    rows = []
    for d in range(start_day, end_day + 1):
        day = f"2026-08-{d:02d}"
        rows.append({"date": day, "precip_mm": 2.0, "wind_gust_kmh": 30.0, "temp_max_c": 31.0, "temp_min_c": 24.0,
                     **(storm or {}).get(day, {})})  # fmt: skip
    return rows


def build_archive(tmp_path: Path, monkeypatch, weather: dict[str, list[dict]] | None = None) -> Path:
    root = tmp_path / "repo"
    arch = root / "data" / "archive"
    arch.mkdir(parents=True)
    # the real replay window and planted items, but none of the real file entries: once the real archive is
    # fetched its manifest lists files this fixture does not write, and every fixture file is registered below
    manifest = json.loads((REAL_ARCHIVE / "manifest.json").read_text(encoding="utf-8"))
    manifest["files"] = {rel: entry for rel, entry in manifest.get("files", {}).items() if rel.startswith("planted/")}
    (arch / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    shutil.copytree(REAL_ARCHIVE / "planted", arch / "planted")
    monkeypatch.setattr(security, "REPO_ROOT", root)
    monkeypatch.setattr(archive, "ARCHIVE_DIR", arch)
    _jsonl(arch / "news" / "gdelt.jsonl", NEWS)
    _jsonl(arch / "federal_register" / "fr.jsonl", FR)
    _jsonl(arch / "sanctions" / "actions.jsonl", ACTIONS)
    (arch / "sanctions").mkdir(exist_ok=True)
    with open(arch / "sanctions" / "sdn.csv", "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows(SDN)
    for rel, n in (("news/gdelt.jsonl", 4), ("federal_register/fr.jsonl", 2), ("sanctions/actions.jsonl", 1),
                   ("sanctions/sdn.csv", 3)):  # fmt: skip
        archive.update_manifest(rel, "test fixture", n)
    for sid, rows in (weather or {"S05": weather_rows()}).items():
        path = arch / "weather" / f"{sid}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=archive.WEATHER_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        archive.update_manifest(f"weather/{sid}.csv", "test fixture", len(rows))
    return arch
