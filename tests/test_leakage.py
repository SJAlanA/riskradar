"""No look-ahead in features, labels or training; src/ never opens the truth files. Owner: Shruti."""

import builtins
import csv
import io
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.agents import prediction
from src.data.archive import replay_days, replay_window
from src.ml import backtest, features, train
from src.provenance import load_config
from src.security import EVAL_ONLY_FILES, REPO_ROOT, AccessDenied

ROOT = Path(__file__).resolve().parents[1]
SUPPLIERS = [f"S{i:02d}" for i in range(1, 21)]
AS_OF = "2026-03-10"


@pytest.fixture(autouse=True)
def _fresh_caches():
    features.clear_caches()
    yield
    features.clear_caches()


def _csv(rel: str) -> list[dict]:
    with open(ROOT / rel, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _patch_data(monkeypatch, deliveries: list[dict], inventory: list[dict]) -> None:
    tables = {features.DELIVERIES_CSV: deliveries, features.INVENTORY_CSV: inventory}
    monkeypatch.setattr(features, "_read_csv", lambda rel: [dict(r) for r in tables[rel]])
    features.clear_caches()


def _shift_day(iso: str, days: int) -> str:
    return (date.fromisoformat(iso) + timedelta(days=days)).isoformat()


def test_changing_data_after_as_of_does_not_change_features(monkeypatch):
    """Shift-the-future: rewrite everything not yet known on as_of; every feature stays the same."""
    deliveries, inventory = _csv(features.DELIVERIES_CSV), _csv(features.INVENTORY_CSV)
    _patch_data(monkeypatch, deliveries, inventory)
    before = {s: features.build_features(s, AS_OF) for s in SUPPLIERS}

    future = []
    for r in deliveries:
        r = dict(r)
        if r["delivered_date"] > AS_OF:  # unknown on as_of: change when and how late it arrives
            r["delivered_date"] = _shift_day(r["delivered_date"], 30)
            r["late_days"] = str(int(r["late_days"]) + 30)
        if r["order_date"] > AS_OF:  # not even ordered yet
            r["qty"] = "1"
        future.append(r)
    inventory_future = [
        {**r, "on_hand_units": "0", "in_transit_units": "0"} if r["date"] > AS_OF else r for r in inventory
    ]
    _patch_data(monkeypatch, future, inventory_future)
    after = {s: features.build_features(s, AS_OF) for s in SUPPLIERS}
    for s in SUPPLIERS:
        assert after[s]["features"] == before[s]["features"], s
        assert after[s]["max_data_date"] == before[s]["max_data_date"]


def test_archive_reads_are_bounded_by_as_of(monkeypatch):
    """Weather and news are requested for as_of itself; the archive (Parth) filters anything later."""
    calls = []
    monkeypatch.setattr(features, "load_weather", lambda sid, as_of, lookback_days: calls.append(as_of) or [])
    monkeypatch.setattr(features, "load_items", lambda source, as_of, lookback_days: calls.append(as_of) or [])
    features.build_features("S04", AS_OF)
    assert calls and set(calls) == {AS_OF}


def test_max_data_date_never_after_as_of():
    start, _end = (date.fromisoformat(d) for d in replay_window())
    days = [start - timedelta(days=n) for n in range(0, 400, 9)] + [date.fromisoformat(d) for d in replay_days()[::5]]
    for day in days:
        for s in SUPPLIERS:
            assert features.build_features(s, day.isoformat())["max_data_date"] <= day.isoformat()


def test_po_delivered_the_day_after_as_of_is_open(monkeypatch):
    deliveries = _csv(features.DELIVERIES_CSV)
    po = next(r for r in deliveries if r["supplier_id"] == "S04" and r["delivered_date"] > "2026-01-01")
    as_of = _shift_day(po["delivered_date"], -1)
    on_day = features.build_features("S04", as_of)["features"]
    after = features.build_features("S04", po["delivered_date"])["features"]
    assert on_day["open_po_count"] >= 1
    # The day before delivery, when (and how late) it arrives is unknown: delaying it changes nothing that day.
    delayed = {"delivered_date": _shift_day(po["delivered_date"], 10), "late_days": str(int(po["late_days"]) + 10)}
    changed = [{**r, **delayed} if r["po_id"] == po["po_id"] else r for r in deliveries]
    _patch_data(monkeypatch, changed, _csv(features.INVENTORY_CSV))
    assert features.build_features("S04", as_of)["features"] == on_day
    # On its original delivery day it is now still open.
    assert (
        features.build_features("S04", po["delivered_date"])["features"]["open_po_count"] == after["open_po_count"] + 1
    )


def test_training_rows_and_labels_stay_before_the_replay_window():
    horizon = load_config()["disruption"]["horizon_days"]
    _first, last = train.history_bounds()
    window_start = date.fromisoformat(replay_window()[0])
    assert date.fromisoformat(last) + timedelta(days=horizon) < window_start
    card = train.load_model()
    assert card["features"]  # the committed model loads
    import json

    meta = json.loads((ROOT / train.CARD_PATH).read_text(encoding="utf-8"))
    assert date.fromisoformat(meta["training_range"]["last_as_of"]) + timedelta(days=horizon) < window_start
    assert meta["validation_range"]["last_as_of"] <= last


def test_label_window_starts_strictly_after_as_of():
    late = load_config()["disruption"]["late_days"]
    horizon = load_config()["disruption"]["horizon_days"]
    h = features.histories()
    for sid in SUPPLIERS:
        for i in range(len(h[sid].po_ids)):
            if h[sid].late_days[i] < late:
                continue
            promised = int(h[sid].promised[i])
            others = (h[sid].promised > promised) & (h[sid].promised <= promised + horizon)
            if (h[sid].late_days[others] >= late).any():
                continue  # another late PO would make the label 1 anyway
            due = date.fromordinal(promised)
            assert train.label(sid, (due - timedelta(days=1)).isoformat()) == 1
            assert train.label(sid, due.isoformat()) == 0  # due on as_of itself is not in (as_of, as_of + h]
            assert train.label(sid, (due - timedelta(days=horizon)).isoformat()) == 1
            return
    pytest.fail("no isolated late delivery to test with")


def test_safe_path_denies_the_truth_files_to_the_feature_reader():
    for rel in EVAL_ONLY_FILES:
        with pytest.raises(AccessDenied):
            features._read_csv(rel)


def test_src_never_opens_the_truth_files(monkeypatch):
    """Patch safe_path in every module that uses it, and open() itself, then run the agent and the backtest."""
    truth = {str((Path(REPO_ROOT) / rel).resolve()) for rel in EVAL_ONLY_FILES}
    requested: list[str] = []
    real_open = io.open

    def spy_open(file, *args, **kwargs):
        requested.append(str(Path(file).resolve()) if isinstance(file, (str, Path)) else str(file))
        return real_open(file, *args, **kwargs)

    for module in (features, train):
        original = module.safe_path
        monkeypatch.setattr(module, "safe_path", lambda p, _o=original: requested.append(str(_o(p))) or _o(p))
    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_open)
    features.clear_caches()
    train.load_model.cache_clear()
    for day in replay_days()[:3]:
        prediction.run({"as_of": day, "revision": 0})
    backtest.walk_forward(days=replay_days()[:2])
    assert requested, "the spies saw no file access"
    assert not truth & set(requested)
