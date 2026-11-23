# Iterations: MLOps / DevOps (Prediction agent)

## 1. The model had nothing to learn: add past disruptions to the training history

**What failed.** `python -m src.ml.train` at commit `5b21ae5`, then the walk-forward backtest over the replay window (`src/ml/backtest.py`, the eval now in `evals/devops/backtest_eval.py`):

| | Validation AUC | Replay AUC | Early (14-28 days, of 6) | False alarms / 100 supplier-days |
| --- | --- | --- | --- | --- |
| Model | 0.590 | **0.518** | 3 | 27.3 |
| Baseline (90-day late rate) | 0.479 | 0.621 | 5 | 62.1 |

The model was barely better than chance on the replay window and lost to the trailing late rate. Its three "early" flags came from alarming on more than a quarter of all supplier-days (the baseline's five came from alarming on almost two thirds).

**Why.** The planted disruptions are all in the replay window, and training stops before it. The 18 months of training history held only noise and false-alarm blips, so the model never saw a precursor drift followed by a real disruption. There was nothing for it to learn.

**First fix, which made it worse.** Adding 14 past disruptions at random dates put only **one** in the validation split. Validation positives became almost all random background lates, so the hyperparameters and threshold were picked on noise. Validation AUC fell to **0.35**, below chance. A per-feature check ruled out supplier memorisation as the cause: the dynamic features alone also inverted.

**What changed.** `data/generate_synthetic.py` (commit `53634bc`): 20 past disruptions, **one per equal time slot** of the training history, with the same precursor mechanics as the planted ones. They are not in `disruption_truth.csv`, which still lists only the six planted in the window.

**After** (same seed, same training procedure):

| | Validation AUC | Replay AUC | Brier | Precision / recall | Early (of 6) | False alarms / 100 |
| --- | --- | --- | --- | --- | --- | --- |
| Model | 0.565 | **0.669** | 0.181 | 0.63 / 0.38 | 2 | 5.9 |
| Baseline | 0.564 | 0.602 | 0.214 | 0.57 / 0.05 | 0 | 1.0 |

Replay AUC went from 0.52 to 0.67, and false alarms dropped from 27 to 6 per 100 supplier-days. The model now beats the baseline on AUC, Brier and recall. On the charter target it flags **2 of 6** early (D3 at 30 days, D6 operational at 29 days), down from 3 of 6 flagged by alarming on everything, and still short of the ≥ 4 target. The remaining four have no delivery signal until about two weeks before the hit; their warning has to come from the news/event side of the system (Risk agent), not this model.

**Old behaviour runnable:** `git checkout 5b21ae5 -- data/generate_synthetic.py && make train backtest` reproduces the "before" row.

## 2. Real weather data collapsed the alert threshold: choose it under a false-alarm budget

**What failed.** PR #9 committed the real Open-Meteo archive, so `weather_precip_7d` and `weather_max_gust_7d` went from unobserved (dropped) to real features. Retraining (`make train backtest`, seed 7) improved ranking but broke the alert threshold:

| | Replay AUC | Threshold | Precision / recall | Early (of 6) | False alarms / 100 |
| --- | --- | --- | --- | --- | --- |
| Before weather (iteration 1) | 0.669 | 0.315 | 0.63 / 0.38 | 2 | 5.9 |
| With weather, best-F1 threshold | 0.691 | **0.013** | 0.30 / 0.86 | 6 | **52.4** |

"6 of 6 early" was not a result: the model alarmed on over half of all supplier-days, so it could not miss.

**Why.** `choose_threshold` took the best F1 on validation. With weather, validation AUC is weak (0.586), and for a weak scorer F1 peaks at "flag everything" (F1 of flagging all = 2p / (1 + p) for positive rate p). The rule had only worked before because of where the old scores happened to fall.

**What changed.** `src/ml/train.py`: the threshold (model and baseline alike) is the best F1 **among thresholds with at most `FA_BUDGET_PER_100` = 5 false alarms per 100 supplier-days on validation**, the operating point iteration 1 reached. The rule is recorded in `model_card.json` (`threshold_rule`).

**After** (same seed, same data):

| | Replay AUC | Threshold | Precision / recall | Early (of 6) | False alarms / 100 |
| --- | --- | --- | --- | --- | --- |
| Model | 0.691 | 0.526 | 0.63 / 0.22 | 2 (D3, D6) | 3.3 |
| Baseline | 0.602 | 0.583 | 0.00 / 0.00 | 0 | 0.75 |

Weather improves ranking (AUC 0.669 → 0.691) at an honest operating point. The two weather disruptions (D1, D2) are not caught yet because their dates are still provisional (no `disruptions.json` until the GDELT news is fetched), so they don't line up with real storms; rerun `make backtest` once it lands.

**Old behaviour runnable:** `python -c "import src.ml.train as t; t.FA_BUDGET_PER_100 = float('inf'); t.train()"` then `python -m evals.devops.backtest_eval` reproduces the best-F1 row.

## 3. The real disruption schedule: one planted disruption never hit

**What failed.** With `data/scenarios/disruptions.json` committed (picked by `scripts/pick_disruptions.py` from the real archive), regenerating the history failed `tests/test_synthetic.py::test_disruptions_make_deliveries_late_and_normal_periods_mostly_are_not` with `AssertionError: D5`. D5 (S08, Chennai, logistics) lasts 10 days, and S08 had exactly one delivery due in it (PO-S08-0073, due 2026-07-22). The generator makes a delivery in a disruption late with probability 0.85, and that one landed in the 15 %: it arrived a day early, so the planted disruption never happened in the data.

**What changed.** `data/generate_synthetic.py`: the delivery due in a disruption's first week (`ORDER_CYCLE_DAYS`) is always late; later deliveries keep the 0.85 rate. The random stream is drawn the same way, so only that rule changes the output. Blips are unaffected.

**After** (seed 7, real schedule, retrained):

| | Replay AUC | Brier | Threshold | Precision / recall | Early (of 6) | False alarms / 100 |
| --- | --- | --- | --- | --- | --- | --- |
| Model | 0.783 | 0.118 | 0.421 | 0.63 / 0.39 | 2 (D4, D6) | 3.8 |
| Baseline | 0.672 | 0.137 | 0.583 | 0.42 / 0.04 | 0 | 0.9 |

Before the fix, on the same schedule: model AUC 0.778, 1 of 6 early. The real schedule also exposed a limit of the picker: it takes the earliest matching archive item, so D2, D3 and D5 hit on 2026-07-15/16, the first two days of the window, and no 14-28 day warning is possible for them inside the replay. The early-warning count is out of 6, but only D1, D4 and D6 can be caught in time.
