# Design notes: MLOps / DevOps and the Prediction agent (Shruti)

## Design choices

**One feature function.** `src/ml/features.build_features(supplier_id, as_of)` is the only place features are computed, and training, the backtest and the agent all call it, so there is no train/serve skew. It reads only what was knowable on `as_of`: a PO counts once it is delivered, a PO delivered later is still open (its lateness unknown), inventory is the latest row on or before `as_of`, and weather/news come through Parth's archive loader, which drops anything dated later. Files open through `safe_path`, which denies the two truth files.

**Target.** `y = 1` if any delivery promised in `(as_of, as_of + 28]` arrives 5 or more days late (`config.json` `disruption`). Training rows stop 29 days before the replay window, so no label looks inside it. The last quarter of the training days, after a 28-day gap, is the validation split: it chooses the hyperparameters (6-point grid) and both alert thresholds (best F1). The replay window is never used for a choice.

**Model.** `HistGradientBoostingClassifier` (seed 7, no early stopping, so it is deterministic) on 13-15 tabular features. It handles missing values natively (a supplier-day with no weather row stays usable). Explanations: contribution = P − P(feature at its training median), top three, with digit-free labels for the brief.

**Synthetic world.** A weekly order-up-to inventory policy, per-supplier base late rates, regional seasonality, label noise, 8 false-alarm blips, 20 past disruptions and the 6 planted ones, with weak precursors. Byte-identical for a seed. CI regenerates and fails if the committed data or model card change.

**Infra.** CI has six jobs (`lint`, `secrets`, `test`, `evals-quick`, `docker`, `stub-check`) with concurrency cancel and a pip cache. The Docker image builds the data and the model, so `docker compose up` needs nothing else. `release.yml` pushes to GHCR on merge.

## Trade-offs and failure modes

- A 28-day horizon with 1-3 week precursors makes the task hard by design: the model sees a weather or tariff disruption only once late deliveries start arriving. It flags 2 of 6 early (D4 and the operational D6); three planted disruptions hit on the first two days of the window, so no in-window warning is possible for them. The charter target needs the event side of the system.
- The threshold (best F1 under a 5-per-100 false-alarm budget on validation) trades recall for precision (3.8 false alarms per 100 supplier-days on the replay). An analyst may prefer fewer alerts. The threshold is in the model card and easy to change.
- Calibration shifts on the replay window: positives are about 17 % there against 13.5 % in training, because the six disruptions are packed into 60 days.
- Synthetic data: the model learns what the generator encodes. Results say nothing about real suppliers.

## Why AI here

Measured on the 60 replay days: model AUC 0.78 vs 0.67 for the trailing late rate, Brier 0.12 vs 0.14, recall 0.39 vs 0.04 at the chosen thresholds. Classical ML, not an LLM: the inputs are numbers, the output must be a calibrated probability that re-computes for provenance, it has to run offline in milliseconds, and it must be deterministic.

## Likely questions

1. *How do you know there is no look-ahead?* `tests/test_leakage.py` rewrites every delivery and inventory row after `as_of` and asserts the features are unchanged, checks `max_data_date ≤ as_of` across 500+ supplier-days, and spies on `open`/`safe_path` to prove `src/` never reads the truth files.
2. *Why is the model only modestly better?* The precursors are weak on purpose, and lateness is only known once a delivery arrives. A near-perfect score would mean the generator leaks the answer.
3. *What if the baseline is preferred?* `RISKRADAR_PREDICTOR=baseline` switches the whole system, and the provenance records name which predictor produced each number.

## AI tools used

Claude Code wrote the first drafts of the generator, features, training, backtest, agent, tests, CI/Docker files and these notes, and later the README's Docker instructions, the eval-harness fixes (parallel `make reproduce`, replay-audit and scenario isolation) and the integration docs. I reviewed and steered every step. The diagnosis of the inverted validation AUC (past disruptions clustered outside the validation split) came from inspecting per-feature AUCs together.

What I decided or changed: I kept the original fictional company and stopped a switch to another company once it had begun rewriting more than 40 files across every area. I kept the disruption picker as it was and reported that three disruptions land too early to warn about, instead of re-picking dates to hit the target. I decided online results come from each runner's own API key rather than a committed cache.

What didn't work at first: placing past disruptions at random, the default ruff assumptions (the repo's config is stricter), a CI step name that broke the YAML, reformatting of teammates' files (reverted), and a leakage test whose final assertion was wrong (rewritten to delay a real order by ten days and check it stays open). Ad-hoc runs that shared one memory database gave contaminated numbers (2 of 11 scenarios passing instead of 11 of 11) until each eval was isolated.
