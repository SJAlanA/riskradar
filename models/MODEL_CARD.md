# Model card: `disruption_gbm`

Machine-readable version: [`model_card.json`](model_card.json) (version, seed, ranges, features, threshold, validation metrics, hyperparameter search). Full evaluation: [`docs/metrics/mlops_devops.md`](../docs/metrics/mlops_devops.md). Owner: Shruti.

| | |
| --- | --- |
| Version | `gbm-6c1d029c` (hash of the training data, seed and hyperparameters) |
| Algorithm | scikit-learn 1.9.1 `HistGradientBoostingClassifier`, seed 7, 200 iterations, learning rate 0.1, 31 leaves |
| Output | P(a delivery due in the next 28 days arrives 5 or more days late), per supplier per day |
| Alert threshold | 0.421 (best F1 on the validation split with at most 5 false alarms per 100 supplier-days) |
| Rebuild | `make train` (about 30 s on a laptop; byte-identical model card for the same data and seed) |

## Intended use

Decision support for the operations analyst at the fictional Cayuga Precision Components. `p_late` is one input to the Risk agent's score (weight 0.45) and appears in the daily brief with its top three drivers and a provenance link. A human reads it next to the cited news events.

## Out-of-scope use

- **Not for automatic supplier termination, penalties or reallocation of orders.** The system never recommends actions, and a high `p_late` is a reason to look, not a verdict on a supplier.
- Not for real suppliers: the model is trained on synthetic data only.
- Not a forecast of *how* late or *why*. It does not read news; the Intelligence and Risk agents cover causes.

## Training data

Synthetic (`data/generate_synthetic.py --seed 7`): 20 fictional suppliers, weekly POs over 18 months before the replay window, background lateness with regional seasonality, label noise, 8 false-alarm blips and 20 past disruptions with weak precursors. Rows are supplier-days from 2025-04-15 to 2026-06-16 (8,560 rows, 13.5 % positive). No label reaches into the replay window. Validation is the last quarter of those days after a 28-day gap (2,140 rows), used for hyperparameters and thresholds only.

Features (one function for training and serving, data on or before `as_of` only): late rates over 30/90 days, lead-time mean, spread and 14-day trend, open and overdue POs, days of cover, weather extremes and country news volume from the archive, and static supplier fields. All 15 features are observed in training (weather and news come from the committed archive).

The six planted disruptions come from `data/scenarios/disruptions.json` (picked by `scripts/pick_disruptions.py` from real archived events). Three of them hit on the first two days of the replay window (D2, D3, D5), so a 14-28 day warning for those cannot happen inside the window; the early-warning count below is out of 6 but only D1, D4 and D6 can be caught in time.

## Metrics (walk-forward over the 60 replay days, 1,200 supplier-days)

| | Model | Baseline (trailing 90-day late rate) |
| --- | --- | --- |
| AUC | 0.783 | 0.672 |
| Brier score | 0.118 | 0.137 |
| Precision / recall at threshold | 0.63 / 0.39 | 0.42 / 0.04 |
| False alarms per 100 supplier-days | 3.8 | 0.9 |
| Planted disruptions flagged 14-28 days early | 2 of 6 | 0 of 6 |

The charter target (≥ 4 of 6) is **not met by this model alone**. It catches D4 (tariff on Canadian steel, S10: first flagged 34 days before the hit and again inside the 14-28 day window) and the operational decline D6 (S11, 24 days early). D1 (Houston weather) shows no delivery signal before it hits, and D2, D3 and D5 hit on the first two days of the window, before any in-window warning is possible.

## Fairness slices

False-alarm rate / recall at the threshold, replay window:

| Slice | Model | Baseline |
| --- | --- | --- |
| East Asia (420 supplier-days) | 0.006 / 0.74 | 0.032 / 0.11 |
| Europe (180) | **0.250** / 0.35 | 0.000 / 0.00 |
| North America (300) | 0.022 / 0.03 | 0.000 / 0.00 |
| South and Southeast Asia (300) | 0.024 / 0.45 | 0.000 / 0.00 |
| Single-source (300) | 0.012 / 0.16 | 0.000 / 0.00 |
| Multi-source (900) | 0.058 / 0.46 | 0.015 / 0.05 |

**European suppliers still get far more false alarms** (S09, S14, S17). Suspected cause: the generator's European late-rate peak (August holidays) falls inside the replay window. Lateness rises without becoming 5-day delays, and the model has no seasonality feature to explain it away. In a real deployment this pattern, a region flagged more often for a seasonal reason, would erode trust in those suppliers unfairly. Candidate fix (next iteration): a day-of-year/season feature, then re-check this slice. North American suppliers have the lowest recall (0.03): their lead times are short, so a disruption shows in the delivery history only days before it hits.

## Known limitations

- Synthetic data: the model learns the generator's assumptions, nothing about real suppliers.
- A 28-day horizon with 1-3 week precursors: early warning from delivery history alone is limited by design.
- Calibration shifts on the replay window (17 % positives vs 13.5 % in training, because six disruptions are packed into 60 days). The model under-predicts at low probabilities there (`docs/calibration.png`).
- The threshold is the best F1 under a budget of 5 false alarms per 100 supplier-days on validation. An analyst who wants fewer alerts should raise it, and the trade-off is visible in the JSON card.
- Explanations (P minus P at the training median) are one-at-a-time, not exact attributions. Correlated features can share credit.
