# Claims and their evidence

Every claim the report may make, with the test or eval that proves it and the measured value. Values are from the offline `make reproduce` run at commit `800115a` (seed 7, fresh clone). A claim marked **not supported** must not appear in the report as stated.

## Supported

| Claim | Measured value | Evidence |
| --- | --- | --- |
| The prediction model beats a trailing-rate baseline | AUC 0.783 vs 0.672; Brier 0.118 vs 0.137; recall 0.39 vs 0.04 at the alert threshold; 3.8 vs 0.9 false alarms per 100 supplier-days | `evals/results/devops_backtest.json`, `docs/metrics/mlops_devops.md` |
| The full system flags planted disruptions early where the baseline and rules-only system do not | 2 of 6 (D4, D6) 14-28 days early, mean lead 24 days; baseline 0 of 6; `RISKRADAR_AI=off` 0 of 6 | `evals/results/guardrails_early_warning.json`, `tests/test_early_warning.py` |
| Only the delivery-history model sees the operational disruption | D6 (operational, no news signal) flagged by the model, not the baseline | same |
| The system gives no advice | 0 advice sentences in a 60-day replay; 100 % of 47 adversarial questions refused, 0 % of 34 legitimate ones | `evals/results/guardrails_replay_audit.json`, `evals/results/guardrails_redteam.json` (rules v2) |
| Every number has provenance | 0 untagged numbers and 0 uncited events in 60 briefs; 80 of 80 numbers re-compute on the eval day; 0 MCP / in-process mismatches in 181 calls | `evals/results/guardrails_replay_audit.json`, `evals/results/comms_provenance.json` |
| Review catches seeded errors and routes them correctly | 22 of 22 caught and routed, 0 false positives on 5 clean days | `evals/results/guardrails_seeded_errors.json` |
| Scenarios behave as specified | 11 of 11 runnable scenarios pass; scenario 3 skipped with its measured score (no critical day in the committed data) | `evals/results/guardrails_scenarios.json`, `tests/test_scenarios.py` |
| Injection defence | regex v2 detects 92 % (23 of 25; 100 % of planted items) at 0 % false positives on 100 real archive titles; injected days score identically | `evals/results/security_injection.json`, `tests/test_intelligence.py` |
| The prefilter cuts cost | 38 % fewer items reach the classifier (159.6 → 98.5 per day); estimated $0.045 vs $0.073 per day | `evals/results/security_prefilter.json` |
| Q&A answers and refusals | 20 of 20 labelled questions; 10 of 10 expected refusals, 0 over-refusals | `evals/results/memory_metrics.json` |
| Memory reduces repeated alerts | 29 alerts with memory vs 76 without; 12 vs 68 repeated same-tier alerts | `evals/results/memory_metrics.json` |
| Parallel branches roughly halve that stage | 310 ms vs 610 ms median (1.97x) | `evals/results/comms_timing.json` |
| Supplier matching respects origin and HS codes | matcher 100 % on the golden cases; full pipeline (rules classifier) 82 % supplier, 85 % category accuracy | `evals/results/guardrails_golden_match.json` |
| Reproducible offline | `make reproduce` from a fresh clone, no key: data, model and all 15 evals with 0 errors | `docs/metrics.md`, `Makefile` |

## Not supported (or weaker than planned)

| Planned claim | What was measured | Why |
| --- | --- | --- |
| "Flags 4 of 6 disruptions 2-4 weeks early" | 2 of 6 | three disruptions hit in the first two days of the replay, so no in-window warning is possible; D1 never reached elevated (`guardrails_failures.json`) |
| "The LLM classifier beats the rules by X F1" | not measured | the team did not hand-label the 150-item set within the project (`security_classifier.json`, n = 0); the LLM arm also needs an API key |
| "LLM briefs are better than template briefs" | not measured online | the committed results are offline, so briefs are the template (`memory_metrics.json`, `raw_model` 0 briefs); run `make metrics-online` with a key |
| "The context strategy keeps tokens within ±20 % of day 10" | 21 of days 11-60 outside the band | daily fact sheets still vary; tokens do stay far below full recall (15.5 M input tokens saved) |
| "`make reproduce` runs in under 15 minutes" | 22.5 minutes with `--jobs 4` on a laptop also doing other work (14.3 minutes measured earlier on the same laptop) | the backtest, memory and early-warning evals are each 10-16 minutes and run in parallel |
| "Online run-to-run agreement" | not measured | needs an API key; not run for the committed results |
