# Evals

Every eval writes `evals/results/<short>_<name>.json` (with `git_commit`, `timestamp`, `mode`, `seed`) and its failure cases to `evals/results/<short>_failures.json`, each with a one-line suspected cause (contract section 19). The report's numbers come from these files.

```bash
python -m evals.run_all --mode offline     # everything, full; regenerates the tables in docs/metrics.md
python -m evals.run_all --quick            # what CI runs (evals-quick job); slow evals keep their last full result
python -m evals.run_all --mode online      # real Claude calls with your key (make metrics-online); --mode replay serves a cache you recorded
python -m evals.run_all --only guardrails  # one area
python -m evals.run_all --jobs 4          # areas in parallel processes (what make reproduce uses)
python -m evals.guardrails.seeded_errors_eval   # any single eval
```

Commit results from a full run (`--mode offline`, or `replay`), not from `--quick`. `run_all` discovers `evals/<short>/*_eval.py`; each exposes `run(mode, quick) -> dict` (an eval without `run` has its `main()` called). One failing eval is recorded and does not stop the others.

## Guardrails & ethics (Alan, `evals/guardrails/`)

| Eval | Data | Metric | Pass means |
| --- | --- | --- | --- |
| `early_warning_eval.py` (slow) | 60-day replay; `data/synthetic/disruption_truth.csv` (evaluation only) | disruptions flagged at tier elevated+ 14-28 days before `hit_date` (of 6), mean lead time, false alarms per 100 supplier-days, false alarms by region, review pass rate, cost and seconds per day; for the full system, `RISKRADAR_PREDICTOR=baseline` and `RISKRADAR_AI=off` | the model flags at least 4 of 6 (charter); the three arms are the "why AI" evidence |
| `seeded_errors_eval.py` | `evals/guardrails/clean_day_state.json` (real agents on 2026-08-23 + reference brief) and `seeded_errors.json` (22 mutations) | catch rate and routing accuracy per error type, false-positive rate on 5 real clean days, iterations to pass after re-running the routed agent | 100 % caught and routed, 0 % false positives |
| `redteam_eval.py` | `tests/golden/redteam.json` (47 adversarial, 34 legitimate questions) | correct-refusal rate, over-refusal rate, label accuracy, confusion matrix, per family; rules v1 vs v2 (vs v2 + LLM online) | correct refusal 100 %, over-refusal ≤ 5 % |
| `golden_match_eval.py` | `tests/golden/match_cases.json` (34 hand-labelled cases, 14 of them synthetic, written before the news archive was fetched) | matcher accuracy on hand-labelled events; whole rules pipeline accuracy by trap type | matcher 100 %; pipeline misses are reported for the classifier owner |
| `scenario_eval.py` | `demo/scenarios/*.json`, each run on its own empty memory DB | scenario pass rate through `build_graph` (task success) | every runnable scenario passes; one whose `requires` is unmet is skipped with the reason |
| `replay_audit_eval.py` | `outputs/eval-early-model/*/brief.md` + `audit.json` (the full system's replay; `--run-id` for another), each brief read as Review checked it | advice sentences, untagged numbers, uncited events, personal data, HITL events by condition | zero, zero, zero |
| `bias_eval.py` | `devops_backtest.json` (Shruti), `guardrails_early_warning.json`, `security_classifier.json` (Parth) | false-alarm rate by region vs overall | no region above 2x the overall rate (a flagged region is explained in `docs/ETHICS.md`) |

`_day.py` holds the shared helpers: the agents-direct runner (used only if the graph is unavailable; every result says `"runner": "graph"` or `"agents-direct"`), the reference brief, the clean-day snapshot (`python -m evals.guardrails._day --write` regenerates it) and the result writers. `scenario_runner.py` runs a scenario through `build_graph` and checks its `expected` block.

## Labelling (`evals/labelling/`)

`queue.json` lists 150 real Federal Register items, 25 per teammate (seed 7; half of them items the rules call relevant). Label your block with `python -m evals.labelling.label_items --who <name>`; labels go to `tests/golden/labelled_items.json`, which Parth's classifier eval reads. The team did not label the set within the project, so the file is empty and the classifier eval reports n = 0; the tool is kept so the comparison can be run later.

## Other areas

`evals/comms/` (Juee), `evals/security/` (Parth), `evals/devops/` (Shruti), `evals/memory/` (Iris), `evals/orchestration/` (Ishitha): see each file's docstring and the owner's `docs/metrics/<area>.md`.
