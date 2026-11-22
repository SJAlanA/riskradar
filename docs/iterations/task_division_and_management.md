# Iterations: task division and management

Owner: Ishitha. One entry per test-driven change (contract section 19.8). Keep the old behaviour runnable (a `v1` prompt file, a version argument or a config flag) so the eval can show both versions side by side.

## 1. The quiet-day rule almost never fired

- **What failed.** `tests/test_scenarios.py::test_scenario_through_the_graph[scenario_1]` as soon as the graph ran it: `followup: quiet_day False, expected True`, `followup: route has 'risk'`. On 2026-07-19 S06's `p_late` moved +0.071 and S12's −0.074 against `quiet_day.max_p_late_change` = 0.05 (rule (c)).
- **Measured.** Over the 59 day-to-day transitions of the replay, the share in which every supplier's `p_late` moved less than the threshold: 0.05 → 1 of 59, 0.10 → 7, 0.15 → 15, 0.20 → 23; a 3-day trailing mean at 0.05 → 3 of 57. The median move is 0.003, but the 90th percentile is 0.084 and the largest 0.618, so with 20 suppliers some supplier almost always crosses 0.05. A second cause: the memory stub called every event "new" every day, which on its own failed rule (b).
- **What changed.** `max_p_late_change` 0.05 → 0.15 in `data/company/config.json` (chosen by Ishitha, sent to Shruti and Juee for approval), and the memory stub records the first day each event is seen. Commit `5beec20`. The test was not changed. The old behaviour stays runnable by setting the config value back to 0.05.
- **Effect.** `evals/results/orchestration_replay.json`, 60 days offline: quiet days 0 → 5 (0% → 8.3%: 07-19, 07-27, 08-01, 08-15, 08-29), each passing review on the first pass; scenario 1 passes. The rate is below the 15 of 59 that the `p_late` test alone allows because rule (b) still holds a day open when a counted matched event is new or takes effect that day. Trade-off for the report: a supplier whose `p_late` moves by up to 0.15 in one day is not re-scored that day; its next non-quiet day scores it.

## 2. The loop guard would have pre-empted REVIEW_LIMIT

- **What would have failed.** Found while writing the loop guard, before its first run, by tracing scenario 5b (`review.always_fail`) by hand. 5b expects `REVIEW_LIMIT` on the third review pass. With the contract's repeat rule applied to every send-back, the second send-back to Briefing (same issue code, same unchanged brief) would raise `LOOP_GUARD` first, and the scenario runner would stop on an unexpected blocking event. (Not observed in a run; the guard was written with the exemption.)
- **What changed.** The repeat-without-progress check leaves a Review send-back to Review's own bound when Review has one pass left (`orchestrator._repeat_without_progress`), because `REVIEW_LIMIT` names the open issues for the analyst. With the contract's bound of 3 passes this means Review's loop is always ended by `REVIEW_LIMIT`. If the bound is raised, the loop guard still catches a no-progress review loop. Commit `21b08eb`.
- **Effect.** Scenario 5b passes (`REVIEW_LIMIT`, stop → `escalated`); `tests/test_loop_guard.py::test_repeat_send_back_without_progress_fires_before_the_review_bound` shows the loop guard still firing at review iteration 2 when `max_review_iterations` is 10.

## 3. Listing paused days deadlocked on SQLite

- **What failed.** `tests/test_hitl_resume.py::test_pause_restart_resume_and_the_next_day_runs_meanwhile` hung. The stack dump (`pytest -o faulthandler_timeout=60`) pointed at `src/graph.py::pending`: it called `get_state` while still iterating `checkpointer.list()`, and `SqliteSaver` holds its lock for the whole iteration.
- **What changed.** `threads()` materialises the thread ids before reading any state. Commit `ff96b0a`.
- **Effect.** The test passes in about 7 seconds; the in-memory checkpointer used by the other tests never showed the problem.
