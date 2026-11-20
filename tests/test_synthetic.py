"""Synthetic history: deterministic, the six disruptions where they belong, consistent inventory. Owner: Shruti."""

import csv
import hashlib
import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.data.archive import replay_window
from src.provenance import load_config, load_suppliers

ROOT = Path(__file__).resolve().parents[1]
FILES = ("deliveries.csv", "inventory.csv", "disruption_truth.csv")


def _load_generator():
    spec = importlib.util.spec_from_file_location("generate_synthetic", ROOT / "data" / "generate_synthetic.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while the file executes
    spec.loader.exec_module(module)
    return module


gen = _load_generator()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture(scope="module")
def out(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("synthetic")
    gen.generate(7, path)
    return path


@pytest.fixture(scope="module")
def deliveries(out) -> list[dict]:
    rows = _rows(out / "deliveries.csv")
    for r in rows:
        for k in ("order_date", "promised_date", "delivered_date"):
            r[k] = date.fromisoformat(r[k])
        r["qty"], r["late_days"] = int(r["qty"]), int(r["late_days"])
    return rows


@pytest.fixture(scope="module")
def inventory(out) -> list[dict]:
    rows = _rows(out / "inventory.csv")
    for r in rows:
        r["date"] = date.fromisoformat(r["date"])
        for k in ("on_hand_units", "in_transit_units", "daily_usage_units"):
            r[k] = int(r[k])
    return rows


def test_same_seed_gives_byte_identical_files(out, tmp_path):
    gen.generate(7, tmp_path)
    assert [_sha(tmp_path / f) for f in FILES] == [_sha(out / f) for f in FILES]


def test_different_seed_gives_different_history(out, tmp_path):
    gen.generate(8, tmp_path)
    assert _sha(tmp_path / "deliveries.csv") != _sha(out / "deliveries.csv")


def test_committed_files_are_the_seed_7_output(out):
    committed = ROOT / "data" / "synthetic"
    if not (committed / "deliveries.csv").exists():
        pytest.skip("no committed synthetic data")
    stale = [f for f in FILES if _sha(committed / f) != _sha(out / f)]
    assert not stale, f"{stale} differ from `python data/generate_synthetic.py --seed 7`; run `make data` and commit"


def test_columns_follow_the_contract(out):
    for name, columns in (
        ("deliveries.csv", gen.DELIVERY_COLUMNS),
        ("inventory.csv", gen.INVENTORY_COLUMNS),
        ("disruption_truth.csv", gen.TRUTH_COLUMNS),
    ):
        header = (out / name).read_text(encoding="utf-8").splitlines()[0]
        assert header == ",".join(columns)


def test_history_spans_eighteen_months_before_the_window_to_its_end(deliveries, inventory):
    start, end = (date.fromisoformat(d) for d in replay_window())
    first = gen.months_before(start, 18)
    assert min(r["order_date"] for r in deliveries) == first
    assert min(r["date"] for r in inventory) == first
    assert max(r["date"] for r in inventory) == end
    horizon = load_config()["disruption"]["horizon_days"]
    # Deliveries are generated far enough past the window for the label to exist on its last day.
    assert max(r["promised_date"] for r in deliveries) > end + timedelta(days=horizon - 7)


def test_every_supplier_has_regular_orders_and_a_full_inventory_series(deliveries, inventory):
    ids = {s["supplier_id"] for s in load_suppliers()}
    assert {r["supplier_id"] for r in deliveries} == ids
    days = len({r["date"] for r in inventory})
    for sid in ids:
        assert sum(r["supplier_id"] == sid for r in inventory) == days
        assert sum(r["supplier_id"] == sid for r in deliveries) > 70  # about weekly over 18+ months


def test_late_days_is_delivered_minus_promised(deliveries):
    assert all(r["late_days"] == (r["delivered_date"] - r["promised_date"]).days for r in deliveries)
    assert all(r["delivered_date"] > r["order_date"] and r["qty"] > 0 for r in deliveries)
    assert len({r["po_id"] for r in deliveries}) == len(deliveries)


def test_six_disruptions_at_the_planned_suppliers_and_dates(out):
    truth = _rows(out / "disruption_truth.csv")
    planned = sorted(gen.load_disruptions(), key=lambda d: d["disruption_id"])
    assert len(truth) == 6
    for row, d in zip(truth, planned, strict=True):
        end = date.fromisoformat(d["hit_date"]) + timedelta(days=int(d["duration_days"]) - 1)
        assert (row["disruption_id"], row["supplier_id"], row["hit_date"], row["end_date"]) == (
            d["disruption_id"],
            d["supplier_id"],
            d["hit_date"],
            end.isoformat(),
        )
    assert sum(d["kind"] == "operational" for d in planned) == 1


def test_disruptions_make_deliveries_late_and_normal_periods_mostly_are_not(out, deliveries):
    late = load_config()["disruption"]["late_days"]
    in_disruption = []
    for t in _rows(out / "disruption_truth.csv"):
        hit, end = date.fromisoformat(t["hit_date"]), date.fromisoformat(t["end_date"])
        due = [r for r in deliveries if r["supplier_id"] == t["supplier_id"] and hit <= r["promised_date"] <= end]
        assert due, f"{t['disruption_id']}: no delivery due during the disruption"
        assert any(r["late_days"] >= late for r in due), t["disruption_id"]
        in_disruption += due
    hit_rate = sum(r["late_days"] >= late for r in in_disruption) / len(in_disruption)
    background = [r for r in deliveries if r not in in_disruption]
    background_rate = sum(r["late_days"] >= late for r in background) / len(background)
    assert hit_rate >= 0.6
    assert 0.0 < background_rate < 0.05  # label noise exists but is rare


def test_precursors_are_weak(out, deliveries):
    """In the three weeks before a hit, lateness drifts up but stays below the disruption threshold on average."""
    late = load_config()["disruption"]["late_days"]
    for t in _rows(out / "disruption_truth.csv"):
        hit = date.fromisoformat(t["hit_date"])
        pre = [
            r["late_days"]
            for r in deliveries
            if r["supplier_id"] == t["supplier_id"] and hit - timedelta(days=21) <= r["promised_date"] < hit
        ]
        assert pre and sum(pre) / len(pre) < late, t["disruption_id"]


def test_inventory_is_never_negative_and_balances(deliveries, inventory):
    received: dict[tuple[str, date], int] = {}
    for r in deliveries:
        key = (r["supplier_id"], r["delivered_date"])
        received[key] = received.get(key, 0) + r["qty"]
    previous: dict[str, dict] = {}
    for row in inventory:
        assert row["on_hand_units"] >= 0 and row["in_transit_units"] >= 0
        prev = previous.get(row["supplier_id"])
        if prev is not None:
            available = prev["on_hand_units"] + received.get((row["supplier_id"], row["date"]), 0)
            consumed = min(available, row["daily_usage_units"])
            assert row["on_hand_units"] == available - consumed
        previous[row["supplier_id"]] = row


def test_in_transit_is_what_was_ordered_and_not_yet_delivered(deliveries, inventory):
    sample = [r for r in inventory if r["date"].day == 1]
    for row in sample:
        expected = sum(
            d["qty"]
            for d in deliveries
            if d["supplier_id"] == row["supplier_id"] and d["order_date"] <= row["date"] < d["delivered_date"]
        )
        assert row["in_transit_units"] == expected


def test_disruptions_draw_inventory_down(out, inventory):
    """At least half of the planted disruptions push on-hand below its pre-disruption level."""
    drawn = 0
    truth = _rows(out / "disruption_truth.csv")
    for t in truth:
        hit, end = date.fromisoformat(t["hit_date"]), date.fromisoformat(t["end_date"])
        series = [r for r in inventory if r["supplier_id"] == t["supplier_id"]]
        before = [r["on_hand_units"] for r in series if hit - timedelta(days=28) <= r["date"] < hit]
        during = [r["on_hand_units"] for r in series if hit <= r["date"] <= end]
        if during and min(during) < min(before):
            drawn += 1
    assert drawn >= len(truth) // 2
