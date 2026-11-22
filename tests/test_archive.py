"""Frozen archive: no look-ahead, manifest integrity, planted items, sanctions dating, metadata only."""

import json
from pathlib import Path

import pytest

from src.data import archive
from src.security import AccessDenied
from tests._security_archive import DAY, REAL_ARCHIVE, build_archive, weather_rows

SCENARIOS = Path(__file__).resolve().parents[1] / "data" / "scenarios"


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setenv("RISKRADAR_OFFLINE", "1")
    monkeypatch.delenv("RISKRADAR_SKIP_SOURCES", raising=False)  # these tests read news
    monkeypatch.delenv("RISKRADAR_INCLUDE_PLANTED", raising=False)


@pytest.fixture
def arch(tmp_path, monkeypatch):
    return build_archive(tmp_path, monkeypatch)


def test_replay_window_is_60_days_from_manifest():
    days = archive.replay_days()
    assert len(days) == 60 and (days[0], days[-1]) == archive.replay_window()


@pytest.mark.parametrize("planted", ["0", "1"])
def test_no_item_after_as_of_from_any_source(arch, monkeypatch, planted):
    monkeypatch.setenv("RISKRADAR_INCLUDE_PLANTED", planted)
    for as_of in ("2026-07-22", "2026-08-07", DAY, "2026-08-14", "2026-08-20"):
        for source in archive.SOURCES:
            items = archive.load_items(source, as_of, lookback_days=400)
            assert all(i["published_at"] <= as_of for i in items), (source, as_of)
        assert all(r["date"] <= as_of for r in archive.load_weather("S05", as_of, 400))


def test_lookback_window_is_half_open(arch):
    ids = [i["item_id"] for i in archive.load_items("news", DAY, lookback_days=1)]
    assert ids == ["GDELT-n2", "GDELT-n3"]  # 08-09 is outside (DAY-1, DAY]; 08-11 is the future
    assert "GDELT-n1" in [i["item_id"] for i in archive.load_items("news", DAY, lookback_days=2)]


def test_planted_items_only_when_enabled(arch, monkeypatch):
    assert not any(i.get("planted") for s in archive.SOURCES for i in archive.load_items(s, "2026-09-12", 90))
    monkeypatch.setenv("RISKRADAR_INCLUDE_PLANTED", "1")
    planted = [i for s in archive.SOURCES for i in archive.load_items(s, "2026-09-12", 90) if i.get("planted")]
    assert {i["item_id"] for i in planted} >= {"PL-INJ-01", "PL-CONF-02", "PL-SDN-01"}


def test_every_planted_item_is_labelled():
    for path in (REAL_ARCHIVE / "planted").glob("*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            assert json.loads(line)["planted"] is True, path


def test_manifest_hashes_match_committed_files():
    assert archive.verify_manifest() == []


def test_one_changed_byte_is_reported(arch):
    assert archive.verify_manifest() == []
    path = arch / "news" / "gdelt.jsonl"
    data = bytearray(path.read_bytes())
    data[10] ^= 1
    path.write_bytes(bytes(data))
    assert archive.verify_manifest() == ["news/gdelt.jsonl"]


def test_missing_listed_file_names_the_file(arch):
    (arch / "federal_register" / "fr.jsonl").unlink()
    with pytest.raises(archive.ArchiveError, match="fr.jsonl"):
        archive.load_items("federal_register", DAY)
    assert "federal_register/fr.jsonl" in archive.verify_manifest()


def test_malformed_file_names_the_file(arch):
    (arch / "news" / "gdelt.jsonl").write_text('{"item_id": "x", "published_at": "2026-08-10"}\n{oops\n')
    with pytest.raises(archive.ArchiveError, match=r"gdelt.jsonl line 2"):
        archive.load_items("news", DAY)


def test_unfetched_source_returns_nothing_instead_of_crashing(arch):
    assert archive.load_weather("S19", DAY) == []


def test_sanctions_entries_are_dated_by_first_action(arch):
    def ids(as_of):
        return {e["item_id"] for e in archive.sanctions_entries(as_of)}

    assert ids("2026-08-11") == {"OFAC-SDN-9001"}  # 9002 designated 08-12: invisible before
    assert ids("2026-08-12") == {"OFAC-SDN-9001", "OFAC-SDN-9002"}
    old = next(e for e in archive.sanctions_entries(DAY) if e["sdn_uid"] == "9001")
    assert old["published_at"] == archive.PRE_WINDOW_DATE


def test_sdn_individuals_are_never_returned(arch):
    entries = archive.load_items("sanctions", "2026-09-12")
    assert all(e.get("sdn_type", "").lower() != "individual" for e in entries)
    assert "HAEUNDAE MOTORWORKS" not in json.dumps(entries)


def test_weather_items_cite_open_meteo_rows(arch):
    items = archive.load_items("weather", DAY, lookback_days=3)
    assert [i["item_id"] for i in items] == ["WX-S05-2026-08-08", "WX-S05-2026-08-09", "WX-S05-2026-08-10"]
    assert all(i["title"].startswith("Open-Meteo daily record for Kaohsiung") for i in items)


def test_weather_csv_with_wrong_columns_is_rejected(tmp_path, monkeypatch):
    arch = build_archive(tmp_path, monkeypatch, weather={"S05": weather_rows()})
    (arch / "weather" / "S05.csv").write_text("day,rain\n2026-08-01,3\n")
    with pytest.raises(archive.ArchiveError, match="S05.csv"):
        archive.load_weather("S05", DAY)


def test_archive_reads_go_through_safe_path(arch, monkeypatch):
    monkeypatch.setattr(archive, "ARCHIVE_DIR", arch / ".." / ".." / ".." / "..")
    with pytest.raises(AccessDenied):
        archive.manifest()


def test_archive_stores_metadata_only():
    """IP: no stored field longer than 1,000 characters except Federal Register abstracts."""
    for path in REAL_ARCHIVE.rglob("*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            for key, value in json.loads(line).items():
                if key != "abstract":
                    # a list (agencies, sanctioned names) is structured data: each entry is checked on its own
                    for text in value if isinstance(value, list) else [value]:
                        assert len(str(text)) <= 1000, (path.name, key)


def test_archive_is_under_25_mb():
    assert sum(p.stat().st_size for p in REAL_ARCHIVE.rglob("*") if p.is_file()) < 25 * 1024 * 1024


def _pick():
    import importlib.util
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    path = Path(__file__).resolve().parents[1] / "scripts" / "pick_disruptions.py"
    spec = importlib.util.spec_from_file_location("pick_disruptions", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_disruption_validator_accepts_a_valid_set_and_rejects_bad_ones():
    validate = _pick().validate
    good = [
        {"disruption_id": f"D{i}", "kind": k, "cause_item_id": None if k == "operational" else f"X{i}",
         "event_date": "2026-07-20", "hit_date": f"2026-08-{10 + i:02d}"}
        for i, k in enumerate(["weather", "weather", "export_control", "tariff", "logistics", "operational"], 1)
    ]  # fmt: skip
    window = ("2026-07-15", "2026-09-12")
    assert validate(good, window, {f"X{i}" for i in range(1, 6)}) == []
    bad = [dict(d) for d in good]
    bad[0]["hit_date"] = "2026-07-25"  # 5 days after the event
    bad[5]["cause_item_id"] = "X9"  # operational must have no cause
    problems = validate(bad, window, {f"X{i}" for i in range(1, 6)})
    assert any("D1" in p for p in problems) and any("operational" in p for p in problems)


def test_committed_disruptions_file_is_valid_when_present():
    path = SCENARIOS / "disruptions.json"
    if not path.is_file():
        pytest.skip("disruptions.json is written by scripts/pick_disruptions.py after the archive is fetched")
    disruptions = json.loads(path.read_text(encoding="utf-8"))  # evaluation-only file: tests may read it
    known = {i["item_id"] for s in ("news", "federal_register") for i in archive.load_items(s, "2026-12-31", 400)}
    assert _pick().validate(disruptions, archive.replay_window(), known) == []
