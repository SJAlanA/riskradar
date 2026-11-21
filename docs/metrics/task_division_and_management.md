# Metrics: task division and management

Owner: Ishitha. Regenerate with `python -m evals.orchestration.orchestration_eval` (full 60-day replay, about 3.5 minutes offline) or `--quick` (first week). Source files: `evals/results/orchestration_replay.json`, `evals/results/orchestration_failures.json`, traces in `evals/traces/`.

## Orchestration over the 60-day replay (offline, seed 7, `--hitl-mode auto-approve`, test only)

| Measure | Result |
| --- | --- |
| Days run through `build_graph` | 60 |
| Routing decisions per day | mean 4.92, max 5 |
| Quiet days skipped | 5 of 60 (8.3%), with `max_p_late_change` 0.15 (was 0 of 60 at 0.05) |
| `risk` runs saved by quiet days | 5 (about 40 ms; `risk` is deterministic, so no LLM cost is saved) |
| Review passes per day | mean 1, max 1 (first-pass rate 100%) |
| Days paused for a human | 0 |
| Loop guard fired | 0 days |
| Escalated days | 0 |
| End-to-end latency per day | median 2.7 s, max 2.9 s |
| LLM cost per day | $0 (offline) |

Planted archive items are off in the replay, and offline no supplier reaches high or critical, which is why no day pauses. The scenarios below exercise every HITL path instead.

## Scenario traces (scenarios 1-5, through the graph)

| Scenario | Result | Routing decisions |
| --- | --- | --- |
| 1 Quiet day | pass: the follow-up day is quiet and skips `risk` (see iteration 1) | 5, 4 |
| 2 Normal day | pass | 5 |
| 3 Critical risk | skipped offline: needs the news archive | |
| 4 Prompt injection | pass | 5 |
| 5 Review send-back | pass (one re-run of the fork, fixed within the bound) | 9 |
