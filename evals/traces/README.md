# Scenario traces

Written by `python -m evals.orchestration.orchestration_eval` (also part of `python -m evals.run_all`): one file per scenario 1 to 5, run through the graph, with each day's route history, handoffs, human-review events and per-node timings.

| File | Scenario |
| --- | --- |
| `scenario_1.json` | Quiet day |
| `scenario_2.json` | Normal day |
| `scenario_4.json` | Prompt injection |
| `scenario_5.json` | Review sends work back |

**There is no `scenario_3.json`, on purpose.** Scenario 3 needs a day on which a single-source supplier reaches tier critical, and the committed data has none: across the 60 replay days the highest score is tier high, and S04 is low on its planted hit day. The runner checks this (`critical_day` in the scenario's `requires`) and skips with the measured score instead of faking a critical day; the reason is recorded in `evals/results/orchestration_replay.json` and `evals/results/guardrails_scenarios.json`. The critical-risk handoff itself is exercised on a fixture day in `tests/test_risk_agent.py`.
