"""Early warning over the full 60-day replay (slow; nightly and before the feature freeze).

The scoring is unit-tested on a small hand-made replay so CI checks it on every push. The full replay
runs only with ``pytest -m slow``: the model, the baseline and the rules-only system on the same data,
with ``disruption_truth.csv`` read only here (evaluation-only file). The charter target (at least 4 of 6
flagged 14-28 days early) is reported as an expected failure until it is met, so the real number is
always visible instead of being hidden by a loosened assertion.
"""

import pytest

from evals.guardrails import early_warning_eval as ew
from src.provenance import load_config, load_suppliers

CFG = load_config()
COUNTRIES = {s["supplier_id"]: s["country"] for s in load_suppliers()}
TRUTH = [{"disruption_id": "D1", "supplier_id": "S04", "hit_date": "2026-08-30", "end_date": "2026-09-05"}]


def rows(flags: dict[str, list[str]], days: list[str]) -> list[dict]:
    return [{"day": d, "tiers": {sid: ("elevated" if d in flags.get(sid, []) else "low") for sid in ("S04", "S09")},
             "scores": {}, "review_passed": True, "hitl": [], "cost_usd": 0.0, "seconds": 1.0} for d in days]  # fmt: skip


DAYS = [f"2026-08-{d:02d}" for d in range(1, 32)] + [f"2026-09-{d:02d}" for d in range(1, 13)]


def test_a_flag_inside_the_14_to_28_day_window_counts():
    metrics, failures = ew.score(rows({"S04": ["2026-08-10"]}, DAYS), TRUTH, CFG, COUNTRIES)
    assert metrics["flagged_early"] == 1 and metrics["flagged_ids"] == ["D1"] and failures == []
    assert metrics["per_disruption"]["D1"]["lead_days"] == 20 and metrics["mean_lead_days"] == 20.0


@pytest.mark.parametrize("day", ["2026-08-01", "2026-08-20", "2026-08-29"])
def test_flags_outside_the_window_do_not_count_as_early(day):
    metrics, failures = ew.score(rows({"S04": [day]}, DAYS), TRUTH, CFG, COUNTRIES)
    assert metrics["flagged_early"] == 0 and failures[0]["kind"] == "missed_disruption"


def test_false_alarms_are_flags_outside_every_disruption_window():
    metrics, _ = ew.score(rows({"S09": ["2026-08-10", "2026-08-11"], "S04": ["2026-08-10"]}, DAYS), TRUTH, CFG,
                          COUNTRIES)  # fmt: skip
    supplier_days = 2 * len(DAYS)
    assert metrics["false_alarms_per_100_supplier_days"] == round(100 * 2 / supplier_days, 2)
    assert metrics["false_alarm_rate_by_region"]["Europe"]["false_alarm_rate"] == round(2 / len(DAYS), 4)
    assert metrics["false_alarm_rate_by_region"]["North America"]["false_alarm_rate"] == 0.0


@pytest.fixture(scope="module")
def full_replay():
    return ew.run("offline")


@pytest.mark.slow
def test_full_replay_reports_all_three_arms(full_replay):
    arms = full_replay["arms"]
    assert set(arms) == {"model", "baseline", "ai_off"}
    for metrics in arms.values():
        assert metrics["of"] == 6 and 0 <= metrics["flagged_early"] <= 6
        assert metrics["false_alarms_per_100_supplier_days"] is not None
        assert metrics["review_pass_rate"] is not None
    assert full_replay["replay_days"] == 60


@pytest.mark.slow
def test_charter_target_model_flags_at_least_four_of_six(full_replay):
    flagged = full_replay["arms"]["model"]["flagged_early"]
    if flagged < ew.TARGET_FLAGGED:
        pytest.xfail(
            f"charter target not met yet: model flagged {flagged} of 6 (see docs/metrics/guardrails_and_ethics.md)"
        )
    assert flagged >= ew.TARGET_FLAGGED
