"""Generate the synthetic delivery and inventory history for the fictional company (contract section 5).

Owner: Shruti (MLOps/DevOps).

    python data/generate_synthetic.py --seed 7 [--out data/synthetic]

Writes ``deliveries.csv``, ``inventory.csv`` and the evaluation-only ``disruption_truth.csv``. The same seed
gives byte-identical files. The world it simulates, per supplier:

* **Ordering.** A weekly order-up-to policy: every ``ORDER_CYCLE_DAYS`` the buyer orders enough to bring
  on-hand + in-transit back to ``daily_usage x (lead_time + cycle + safety_stock)``. A PO is promised
  ``lead_time_days`` after it is ordered.
* **Normal noise.** A base late rate between 2 and 12 %, a seasonal swing by region, background late
  deliveries (some 5+ days late, which look like disruptions but are not: label noise), and a few
  short false-alarm blips that raise lateness for a week and then go away.
* **Planted disruptions** from ``data/scenarios/disruptions.json``: deliveries due on or after ``hit_date``
  for ``duration_days`` are late by a realistic amount for the kind of event, with a weak lead-time drift
  in the 1-3 weeks before. The delivery due in a disruption's first week is always late (so every planted
  disruption really hits, even a short one with a single delivery due); later ones are late 85 % of the time. The operational one ramps up slowly over six weeks with no news signal.
* **Inventory.** Daily on-hand and in-transit, consistent with deliveries and usage; consumption stops
  at zero stock, so on-hand is never negative and draws down during disruptions.

History starts 18 months before the replay window and the inventory runs to its end. Orders continue
until their promised date passes ``window end + disruption.horizon_days``, so the training/backtest
label (a delivery due in the next ``horizon_days``) is defined on every replay day.

Until Parth commits ``disruptions.json`` (it needs the real archive), a provisional schedule is derived
from ``disruption_plan.json`` with a loud warning; the generator never invents a cause item.
"""

from __future__ import annotations

import argparse
import calendar
import csv
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.data.archive import replay_window
from src.provenance import load_config, load_suppliers

OUT_DIR = ROOT / "data" / "synthetic"
DISRUPTIONS = ROOT / "data" / "scenarios" / "disruptions.json"
PLAN = ROOT / "data" / "scenarios" / "disruption_plan.json"

HISTORY_MONTHS = 18
ORDER_CYCLE_DAYS = 7
BASE_LATE_RATE = (0.02, 0.12)
BACKGROUND_LATE_MEAN = 2.0  # extra days beyond one, Poisson: about 14 % of background lates are 5+ days
EARLY_DAYS_MAX = 2  # on-time deliveries arrive 0-2 days early
SEASONAL_AMPLITUDE = 0.4
# Day of year at which each region's late rate peaks: Lunar New Year, monsoon, hurricanes, August holidays.
SEASONAL_PEAK_DOY = {"east_asia": 40, "south_asia": 200, "americas": 245, "europe": 220}
REGION = {
    "CN": "east_asia", "TW": "east_asia", "KR": "east_asia", "JP": "east_asia",
    "VN": "south_asia", "IN": "south_asia", "MY": "south_asia", "TH": "south_asia", "BD": "south_asia",
    "US": "americas", "MX": "americas", "CA": "americas",
    "DE": "europe", "IT": "europe", "TR": "europe",
}  # fmt: skip
N_BLIPS = 8
BLIP_DAYS = (5, 10)
BLIP_LATE_RATE = 0.5
BLIP_LATE_DAYS = (2, 7)
BLIP_CLEARANCE_DAYS = 45  # no blip this close to a disruption at the same supplier
PRECURSOR_DAYS = (7, 21)
PRECURSOR_MAX_DRIFT = 3.0  # days: weak on purpose, so the model is not trivially perfect
PRECURSOR_LATE_RATE = 0.3
OPERATIONAL_RAMP_DAYS = 42
OPERATIONAL_MAX_DRIFT = 4.0
OPERATIONAL_LATE_RATE = 0.5
DISRUPTION_LATE_RATE = 0.85
DISRUPTION_SPREAD = (0.7, 1.3)  # late days = expected delay for the kind x uniform(spread)
PROVISIONAL_HIT_OFFSETS = (28, 34, 40, 46, 52)  # days after window start, D1-D5, only without disruptions.json
# Earlier disruptions in the training history (not in disruption_truth.csv): without them the history holds only
# noise and blips, and the model has no precursor-then-disruption pattern to learn (docs/iterations).
N_PAST_DISRUPTIONS = 20
PAST_KINDS = ("tariff", "weather", "export_control", "logistics", "labor", "operational")
PAST_DURATION_DAYS = (7, 21)
PAST_SPACING_DAYS = 90  # minimum gap between two past disruptions at the same supplier

DELIVERY_COLUMNS = ("po_id", "supplier_id", "order_date", "promised_date", "delivered_date", "qty", "late_days")
INVENTORY_COLUMNS = ("date", "supplier_id", "on_hand_units", "in_transit_units", "daily_usage_units")
TRUTH_COLUMNS = ("disruption_id", "supplier_id", "hit_date", "end_date")


@dataclass(frozen=True)
class Episode:
    """A period that changes how late a supplier's deliveries are, keyed on the promised date."""

    kind: str  # "disruption" | "precursor" | "ramp" | "blip"
    start: date
    end: date  # inclusive
    late_rate: float
    late_days: tuple[int, int] | None = None  # (low, high) for disruption and blip lateness
    max_drift: float = 0.0  # precursor/ramp: extra days, rising linearly to max_drift at the end


@dataclass
class World:
    history_start: date
    window_start: date
    window_end: date
    order_end: date  # last promised date that is still generated
    disruptions: list[dict]  # the six planted ones (disruption_truth.csv)
    past: list[dict]  # earlier ones in the training history
    blips: dict[str, list[Episode]]

    def all_disruptions(self) -> list[dict]:
        return self.disruptions + self.past


def months_before(day: date, months: int) -> date:
    """Same day of the month ``months`` earlier (clamped to the month's last day)."""
    year, month0 = divmod(day.year * 12 + day.month - 1 - months, 12)
    return date(year, month0 + 1, min(day.day, calendar.monthrange(year, month0 + 1)[1]))


def load_disruptions() -> list[dict]:
    """The planted disruptions; a provisional schedule from the plan if the picker has not run yet."""
    if DISRUPTIONS.exists():
        return json.loads(DISRUPTIONS.read_text(encoding="utf-8"))
    print(
        f"WARNING: {DISRUPTIONS.relative_to(ROOT)} not found (Parth's picker needs the real archive). "
        "Using a provisional schedule from disruption_plan.json; regenerate once it lands.",
        file=sys.stderr,
    )
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    start = date.fromisoformat(replay_window()[0])
    offsets = iter(PROVISIONAL_HIT_OFFSETS)
    out = []
    for d in plan["disruptions"]:
        hit = start + timedelta(days=d.get("hit_offset_days") or next(offsets))
        out.append(
            {
                "disruption_id": d["disruption_id"],
                "supplier_id": d["supplier_id"],
                "kind": d["kind"],
                "cause_item_id": None,
                "event_date": (hit - timedelta(days=int(plan["delay_days"]))).isoformat(),
                "hit_date": hit.isoformat(),
                "duration_days": d["duration_days"],
                "note": "provisional (no disruptions.json yet)",
            }
        )
    return out


def disruption_end(d: dict) -> date:
    return date.fromisoformat(d["hit_date"]) + timedelta(days=int(d["duration_days"]) - 1)


def supplier_episodes(supplier_id: str, world: World, rng: np.random.Generator, config: dict) -> list[Episode]:
    """Disruption, precursor/ramp and blip episodes for one supplier."""
    episodes = list(world.blips.get(supplier_id, []))
    threshold = int(config["disruption"]["late_days"])
    for d in world.all_disruptions():
        if d["supplier_id"] != supplier_id:
            continue
        hit, end = date.fromisoformat(d["hit_date"]), disruption_end(d)
        expected = config["expected_delay_days"].get(d["kind"], config["expected_delay_days"]["other"])
        low = max(threshold + 1, round(expected * DISRUPTION_SPREAD[0]))
        high = max(low, round(expected * DISRUPTION_SPREAD[1]))
        episodes.append(Episode("disruption", hit, end, DISRUPTION_LATE_RATE, (low, high)))
        if d["kind"] == "operational":
            ramp_start = hit - timedelta(days=OPERATIONAL_RAMP_DAYS)
            episodes.append(
                Episode("ramp", ramp_start, hit - timedelta(days=1), OPERATIONAL_LATE_RATE, None, OPERATIONAL_MAX_DRIFT)
            )
        else:
            days = int(rng.integers(PRECURSOR_DAYS[0], PRECURSOR_DAYS[1] + 1))
            episodes.append(
                Episode(
                    "precursor",
                    hit - timedelta(days=days),
                    hit - timedelta(days=1),
                    PRECURSOR_LATE_RATE,
                    None,
                    PRECURSOR_MAX_DRIFT,
                )
            )
    return episodes


def plan_past_disruptions(
    suppliers: list[dict], world: World, rng: np.random.Generator, horizon_days: int
) -> list[dict]:
    """``N_PAST_DISRUPTIONS`` earlier disruptions, all over before any training label reaches the window.

    One per equal time slot, so every stretch of the history (the validation split included) has some.
    """
    first = world.history_start + timedelta(days=120)
    last = world.window_start - timedelta(days=horizon_days + PAST_DURATION_DAYS[1] + 1)
    slot = (last - first).days // N_PAST_DISRUPTIONS
    past: list[dict] = []
    while len(past) < N_PAST_DISRUPTIONS:
        supplier_id = suppliers[int(rng.integers(len(suppliers)))]["supplier_id"]
        hit = first + timedelta(days=len(past) * slot + int(rng.integers(slot)))
        kind = PAST_KINDS[int(rng.integers(len(PAST_KINDS)))]
        duration = int(rng.integers(PAST_DURATION_DAYS[0], PAST_DURATION_DAYS[1] + 1))
        if any(
            p["supplier_id"] == supplier_id and abs((date.fromisoformat(p["hit_date"]) - hit).days) < PAST_SPACING_DAYS
            for p in past
        ):
            continue
        past.append(
            {
                "disruption_id": f"P{len(past) + 1:02d}",
                "supplier_id": supplier_id,
                "kind": kind,
                "hit_date": hit.isoformat(),
                "duration_days": duration,
            }
        )
    return past


def plan_blips(suppliers: list[dict], world: World, rng: np.random.Generator) -> dict[str, list[Episode]]:
    """``N_BLIPS`` short false-alarm episodes, never close to a planted disruption at the same supplier."""
    blips: dict[str, list[Episode]] = {}
    span = (world.window_end - world.history_start).days - 60
    placed = 0
    while placed < N_BLIPS:
        supplier_id = suppliers[int(rng.integers(len(suppliers)))]["supplier_id"]
        start = world.history_start + timedelta(days=60 + int(rng.integers(span)))
        end = start + timedelta(days=int(rng.integers(BLIP_DAYS[0], BLIP_DAYS[1] + 1)) - 1)
        clear = timedelta(days=BLIP_CLEARANCE_DAYS)
        if any(
            d["supplier_id"] == supplier_id
            and start <= disruption_end(d) + clear
            and end >= date.fromisoformat(d["hit_date"]) - clear
            for d in world.all_disruptions()
        ):
            continue
        blips.setdefault(supplier_id, []).append(Episode("blip", start, end, BLIP_LATE_RATE, BLIP_LATE_DAYS))
        placed += 1
    return blips


def seasonal_factor(country: str, day: date) -> float:
    peak = SEASONAL_PEAK_DOY[REGION.get(country, "americas")]
    return 1.0 + SEASONAL_AMPLITUDE * math.cos(2 * math.pi * (day.timetuple().tm_yday - peak) / 365.25)


def sample_late_days(
    promised: date, base_rate: float, country: str, episodes: list[Episode], rng: np.random.Generator
) -> int:
    """Days between promised and delivered date (negative = early) for one delivery."""
    active = [e for e in episodes if e.start <= promised <= e.end]
    disruption = next((e for e in active if e.kind in ("disruption", "blip")), None)
    first_week = (
        disruption is not None
        and disruption.kind == "disruption"
        and (promised - disruption.start).days < ORDER_CYCLE_DAYS
    )
    if disruption is not None and (rng.random() < disruption.late_rate or first_week):
        low, high = disruption.late_days
        return int(rng.integers(low, high + 1))
    drift = 0.0
    rate = base_rate * seasonal_factor(country, promised)
    for e in active:
        if e.kind in ("precursor", "ramp"):
            progress = ((promised - e.start).days + 1) / ((e.end - e.start).days + 1)
            drift = max(drift, e.max_drift * progress)
            rate = max(rate, base_rate + (e.late_rate - base_rate) * progress)
    if rng.random() < rate:
        return 1 + int(rng.poisson(BACKGROUND_LATE_MEAN)) + round(drift)
    if drift >= 1:
        return round(drift)
    return -int(rng.integers(0, EARLY_DAYS_MAX + 1))


def simulate_supplier(
    supplier: dict, world: World, rng: np.random.Generator, config: dict
) -> tuple[list[dict], list[dict]]:
    """Order, deliver and consume day by day; returns (deliveries, inventory rows)."""
    sid, usage = supplier["supplier_id"], int(supplier["daily_usage_units"])
    lead, safety = int(supplier["lead_time_days"]), int(supplier["safety_stock_days"])
    base_rate = float(rng.uniform(*BASE_LATE_RATE))
    episodes = supplier_episodes(sid, world, rng, config)
    order_offset = int(rng.integers(ORDER_CYCLE_DAYS))
    target_position = usage * (lead + ORDER_CYCLE_DAYS + safety)
    on_hand = usage * (safety + lead)
    open_pos: list[dict] = []
    deliveries: list[dict] = []
    inventory: list[dict] = []
    day = world.history_start
    last_order_day = world.order_end - timedelta(days=lead)
    while day <= world.window_end or day <= last_order_day:
        if (day - world.history_start).days % ORDER_CYCLE_DAYS == order_offset and day <= last_order_day:
            qty = target_position - on_hand - sum(po["qty"] for po in open_pos)
            if qty > 0:
                promised = day + timedelta(days=lead)
                late = sample_late_days(promised, base_rate, supplier["country"], episodes, rng)
                po = {
                    "po_id": f"PO-{sid}-{len(deliveries) + 1:04d}",
                    "supplier_id": sid,
                    "order_date": day,
                    "promised_date": promised,
                    "delivered_date": max(day + timedelta(days=1), promised + timedelta(days=late)),
                    "qty": qty,
                }
                po["late_days"] = (po["delivered_date"] - promised).days
                deliveries.append(po)
                open_pos.append(po)
        on_hand += sum(po["qty"] for po in open_pos if po["delivered_date"] == day)
        open_pos = [po for po in open_pos if po["delivered_date"] > day]
        on_hand -= min(on_hand, usage)
        if day <= world.window_end:
            in_transit = sum(po["qty"] for po in open_pos)
            inventory.append(
                {
                    "date": day,
                    "supplier_id": sid,
                    "on_hand_units": on_hand,
                    "in_transit_units": in_transit,
                    "daily_usage_units": usage,
                }
            )
        day += timedelta(days=1)
    return deliveries, inventory


def write_csv(path: Path, columns: tuple[str, ...], rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow([v.isoformat() if isinstance(v, date) else v for v in (row[c] for c in columns)])


def generate(seed: int, out_dir: Path) -> dict[str, int]:
    """Write the three CSVs into ``out_dir``; returns row counts."""
    config = load_config()
    suppliers = sorted(load_suppliers(), key=lambda s: s["supplier_id"])
    start, end = (date.fromisoformat(d) for d in replay_window())
    disruptions = sorted(load_disruptions(), key=lambda d: d["disruption_id"])
    horizon = int(config["disruption"]["horizon_days"])
    world = World(
        history_start=months_before(start, HISTORY_MONTHS),
        window_start=start,
        window_end=end,
        order_end=end + timedelta(days=horizon),
        disruptions=disruptions,
        past=[],
        blips={},
    )
    root_seq = np.random.SeedSequence(seed)
    blip_seq, past_seq, *supplier_seqs = root_seq.spawn(2 + len(suppliers))
    world.past = plan_past_disruptions(suppliers, world, np.random.default_rng(past_seq), horizon)
    world.blips = plan_blips(suppliers, world, np.random.default_rng(blip_seq))
    deliveries: list[dict] = []
    inventory: list[dict] = []
    for supplier, seq in zip(suppliers, supplier_seqs, strict=True):
        d, i = simulate_supplier(supplier, world, np.random.default_rng(seq), config)
        deliveries += d
        inventory += i
    truth = [
        {
            "disruption_id": d["disruption_id"],
            "supplier_id": d["supplier_id"],
            "hit_date": d["hit_date"],
            "end_date": disruption_end(d),
        }
        for d in disruptions
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / "deliveries.csv", DELIVERY_COLUMNS, deliveries)
    write_csv(
        out_dir / "inventory.csv", INVENTORY_COLUMNS, sorted(inventory, key=lambda r: (r["date"], r["supplier_id"]))
    )
    write_csv(out_dir / "disruption_truth.csv", TRUTH_COLUMNS, truth)
    return {"deliveries": len(deliveries), "inventory": len(inventory), "disruptions": len(truth)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    args = parser.parse_args()
    counts = generate(args.seed, args.out)
    print(f"wrote {args.out}: " + ", ".join(f"{v} {k}" for k, v in counts.items()))


if __name__ == "__main__":
    main()
