# Metrics: task division and management

Owner: Ishitha. Regenerate with `python -m evals.orchestration.orchestration_eval` (full 60-day replay, about 3.5 minutes offline) or `--quick` (first week). Source files: `evals/results/orchestration_replay.json`, `evals/results/orchestration_failures.json`, traces in `evals/traces/`.

## Orchestration over the 60-day replay (offline, seed 7, `--hitl-mode auto-approve`, test only)

| Measure | Result |
| --- | --- |
| Days run through `build_graph` | 60 |
| Routing decisions per day | mean 5.02, max 6 |
| Quiet days skipped | 1 of 60 (2026-08-01), with `max_p_late_change` 0.15 (5 of 60 when the threshold was chosen; 0 of 60 at 0.05) |
| `risk` runs saved by quiet days | 1 (about 22 ms; `risk` is deterministic, so no LLM cost is saved) |
| Review passes per day | mean 1, max 1 (first-pass rate 100%) |
| Days paused for a human | 11 (all `UNVERIFIED_SOURCE`) |
| Loop guard fired | 0 days |
| Escalated days | 0 |
| End-to-end latency per day | median 6.3 s, max 47.3 s (measured while the other eval areas ran in parallel) |
| LLM cost per day | $0 (offline) |

Planted archive items are off in the replay. With the GDELT news archive, 11 days pause for an analyst on `UNVERIFIED_SOURCE` (a single-source news item); no supplier reaches critical. The scenarios below exercise every other HITL path.

## Scenario traces (scenarios 1-5, through the graph)

| Scenario | Result | Routing decisions |
| --- | --- | --- |
| 1 Quiet day | pass: the follow-up day is quiet and skips `risk` (see iteration 1) | 5, 4 |
| 2 Normal day | pass | 5 |
| 3 Critical risk | skipped: S04 is not critical on 2026-08-05 with the committed data (score 16, tier low) | |
| 4 Prompt injection | pass | 5 |
| 5 Review send-back | pass (one re-run of the fork, fixed within the bound) | 9 |
