# Metrics: inter-agent communication (Juee)

Regenerate with `python -m evals.comms.provenance_eval` and `python -m evals.comms.timing_eval`. Raw results are in `evals/results/comms_provenance.json`, `comms_timing.json` and `comms_failures.json` (each records its git commit, timestamp and mode).

> **Scope.** The committed results come from one fixture replay day (`evals/comms/fixture_day.json`: 20 suppliers, 4 events, stale and negative inventory), which is what `python -m evals.run_all` runs. The same check over a full 60-day replay is `python -m evals.comms.provenance_eval --audit-dir outputs/<run_id>`; it has not been recorded yet. Every brief number in the 60-day replay is checked separately by the replay audit (0 untagged numbers, `evals/results/guardrails_replay_audit.json`).

## Provenance completeness (hard rule 2)

| Measure | Result | Target |
| --- | --- | --- |
| Numbers in assessments checked | 80 (20 suppliers × 4) | – |
| With a record that re-computes via `call_tool(tool, **inputs)` | 80 | – |
| **Provenance completeness** | **100.0%** | 100% |
| Fault `risk.drop_provenance` detected | yes (1 of 80 numbers flagged) | yes |
| Brief numbers checked | 0 (the fixture day has no brief; see the replay audit) | – |

## Tool parity (MCP stdio vs in-process)

| Measure | Result |
| --- | --- |
| Calls compared (21 hand-computed cases + 160 Risk agent calls) | 181 |
| Mismatches (value, type or formula text) | **0** |
| Provenance records with reducer `conflicts` | 0 |

## Communication cost per replay day

| Measure | Result |
| --- | --- |
| risk_tools calls per day (Risk agent) | 80: 20 each of `days_of_cover`, `risk_score`, `risk_tier`, `revenue_at_risk` |
| Provenance records per supplier | 4 |
| HITL events raised on the fixture day | 5 (critical S04, data conflict S05 and S07, unverified + low confidence S12) |

## Latency: MCP stdio vs in-process (200 `risk_score` calls each, after a warm-up call)

| Path | mean | p50 | p95 |
| --- | --- | --- | --- |
| In-process (`RISK_TOOLS_INPROCESS=1`) | 0.068 ms | 0.067 ms | 0.073 ms |
| MCP stdio, persistent session | 0.905 ms | 0.890 ms | 1.014 ms |
| One-off MCP server start | 290 ms | | |

MCP costs about 0.84 ms more per call, so about 70 ms for a day's 80 calls, plus 290 ms once per process. Without the persistent session, every call would pay the 290 ms start-up: about 23 s per day.

## Parallel vs sequential branches

Stub Intelligence and Prediction branches, each waiting 0.3 s, on `StateGraph(RiskRadarState)` with the contract's reducers. Median of 5 runs:

| Layout | Median |
| --- | --- |
| Fork/join (contract section 7) | 307 ms |
| Sequential chain | 612 ms |
| Speed-up | 1.99× |

This shows that the reducers allow true same-superstep execution, which saves the shorter branch's whole duration. The real branch durations come from `node_log` at integration.

## Reducer order-independence (parallelism evidence)

`tests/test_reducers.py` folds the writes for each keyed reducer in **every** order (`itertools.permutations`, up to 4! = 24 orders per case) and asserts a single result. Cases covered: the same event from 3 sources (FR + 2 news) with a disagreeing `rate_pct`; a report with no rate mixed with conflicting ones; a revision-1 rewrite; an older day vs a newer day; identical vs disagreeing predictions; provenance that differs only in `at`; open vs resolved HITL. All 18 reducer tests pass.
