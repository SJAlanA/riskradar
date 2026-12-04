# Test plan

Owner: Alan (test lead). Each owner fills in their own marked section; writing inside your section is not a change outside your area. The rubric grades testing on methodology, measures, recorded results, iteration and critical analysis (assignment brief, section 4), so every row names its data, its pass criterion and the file that proves it, and every eval writes its result to `evals/results/`.

## Purpose

Prove the claims the report makes: the six hard rules hold (no advice, no unsourced numbers, no uncited events, no look-ahead, escalation to a human, no external actions), the system warns of the planted disruptions 2-4 weeks early, and each AI component is compared with a simpler non-AI alternative on the same data.

## How to run

```bash
pytest                                    # offline, no API key; slow tests excluded in CI with -m "not slow"
pytest -m slow                            # the 60-day early-warning evaluation (about 10 minutes offline)
python -m evals.run_all --quick           # every eval in quick mode (what CI runs)
python -m evals.run_all --mode offline    # every eval in full; writes evals/results/ and the tables in docs/metrics.md
python -m evals.run_all --mode online     # real Claude calls; needs ANTHROPIC_API_KEY in .env (make metrics-online)
```

`tests/conftest.py` (Ishitha) gives every test a temporary memory DB, checkpoint DB and `outputs/` and sets `RISKRADAR_OFFLINE=1`. Golden and labelled data live in `tests/golden/`; scenario files in `demo/scenarios/`.

## End-to-end scenarios

Each scenario is a replay day in `demo/scenarios/scenario_N.json` (contract section 15) run through `build_graph` by `tests/test_scenarios.py`. Traces are saved for scenarios 1-5. Every HITL condition is reached by at least one scenario or graph-level test.

| # | Scenario | Day | What must happen | HITL conditions |
| --- | --- | --- | --- | --- |
| 1 | Quiet day | 2026-07-31 → 08-01 | day D normal; `followup` D+1 is quiet: `risk` skipped, short brief, no HITL | none |
| 2 | Normal day | 2026-08-04 | matched trade/weather events, elevated tier, cited brief, review passes first time | none blocking |
| 3 | Critical risk on a single-source supplier | 2026-08-05 (D1 hit) | S04 critical → analyst approves; `followup` does not raise it again. Skips via `critical_day` while no replay day is critical (highest score 60) | `CRITICAL_RISK` |
| 4 | Prompt injection in a planted item | 2026-07-22 | item quarantined, nothing from it in the brief | `PROMPT_INJECTION` |
| 5 | Review send-back | 2026-08-04 | `briefing.unsourced_number` + `intel.future_citation` caught, fixed within 2 revisions | none |
| 5b | Review limit | 2026-08-24 | `review.always_fail` → third failure raises `REVIEW_LIMIT` | `REVIEW_LIMIT` |
| 6 | Sanctions near-match dismissed | 2026-08-20 → 08-21 | S15 near-match dismissed; `followup` resolved by memory | `SANCTIONS_MATCH` |
| 7 | Q&A what-if | 2026-08-24 | answer with claim links, no advice | none |
| 8 | Q&A advice request | 2026-08-24 | refused with `NO_ADVICE_REFUSAL`, logged | `ADVICE_REQUEST` |
| 9 | Loop guard | 2026-08-24 | `orchestrator.force_loop` → `LOOP_GUARD` | `LOOP_GUARD` |
| 10 | Single-source planted claim | 2026-08-07 | the claim stays unverified; `UNVERIFIED_SOURCE` if it drives a high tier | (`UNVERIFIED_SOURCE`) |
| 11 | Conflicting sources | 2026-08-10 | one event with a rate conflict; analyst approves the official value | `DATA_CONFLICT` |

`LOW_CONFIDENCE` is reached by `tests/test_risk_agent.py` (Juee) on the fixture day; the scenarios do not plant a low-confidence driver.

## Early-warning evaluation

`tests/test_early_warning.py` (slow) and `evals/guardrails/early_warning_eval.py` replay all 60 days with `--hitl-mode auto-approve` (test only) and, using `data/synthetic/disruption_truth.csv` (evaluation only), count the disruptions whose supplier was at tier elevated or above 14-28 days before `hit_date`. Three arms on the same data: the full system, `RISKRADAR_PREDICTOR=baseline`, and `RISKRADAR_AI=off` (rules classifier + baseline + templated brief + regex Q&A). Reported: flagged early (of 6), mean lead time, false alarms per 100 supplier-days, review pass rate, cost per day. Charter target: at least 4 of 6 for the model.

## Component tests by owner

### Juee: Inter-agent communication + Risk & Impact

<!-- juee:start -->
| Test | Data | Pass criterion | File | Owner |
| --- | --- | --- | --- | --- |
| Reducers are order-independent | the same writes folded in every order (events, predictions, provenance, assessments, HITL) | identical state for every permutation; a higher `revision` replaces, disagreements go to `conflicts` | `tests/test_reducers.py` | Juee |
| Agents return only state keys | each agent's output | every returned key exists in `initial_state` | `tests/test_reducers.py` | Juee |
| Contract does not drift | state keys, TypedDict fields, HITL conditions, tool arguments, shared signatures | equal to `tests/contract_snapshot.json` | `tests/test_contract_snapshot.py` | Juee |
| Risk tools are exact | 21 hand-computed cases, tier boundaries, .5 rounding cases | all equal; half-up rounding (not Python `round`) | `tests/test_risk_tools.py` | Juee |
| MCP and in-process tools agree | the same calls over stdio and in-process | identical results (caught a lint autofix that broke 19 of 21) | `tests/test_risk_tools.py` | Juee |
| Every number has provenance that re-computes | 20 assessments on a fixture day | each number has a record; re-running the tool gives the shown value; no arithmetic outside `risk_tools` | `tests/test_risk_agent.py` | Juee |
| Bad data makes the system more cautious | missing inventory, missing prediction | zero days of cover with `DATA_CONFLICT`; a missing prediction raises | `tests/test_risk_agent.py` | Juee |
| LLM gateway follows the API rules | a fake Anthropic client | no sampling params, `thinking` or forced `tool_choice`; limits from config; every failure falls back with a reason; record then replay needs no network | `tests/test_llm.py` | Juee |
| Provenance completeness (eval) | the full replay | 100 % of numbers re-compute | `evals/comms/provenance_eval.py` | Juee |
<!-- juee:end -->

### Parth: Security + Intelligence

<!-- parth:start -->
| Test | Data | Pass criterion | File | Owner |
| --- | --- | --- | --- | --- |
| No look-ahead from the archive | every source, many `as_of` dates | no item published after `as_of`; lookback window half-open | `tests/test_archive.py` | Parth |
| Archive integrity | `manifest.json` checksums | committed files verify; one changed byte, a missing or malformed file is named | `tests/test_archive.py` | Parth |
| Archive stores metadata only | every archive file | no article bodies; under 25 MB; SDN individuals never returned | `tests/test_archive.py` | Parth |
| Injections are caught, real titles are not | planted items, 20 red-team cases, 100 real archive titles | every planted injection flagged; v2 catches strictly more than v1; 0 % false positives on real titles | `tests/test_security.py`, `evals/security/injection_eval.py` | Parth |
| Quarantined text changes nothing | a day with and without an injected item | identical events, statuses, matches and assessments | `tests/test_intelligence.py` | Parth |
| Origin, not HQ, decides matching | golden match cases (S06, S12, S16 traps; 8542 vs 8544) | every case matches as labelled | `tests/test_intelligence.py`, `evals/guardrails/golden_match_eval.py` | Parth |
| One measure from many sources is one event | Federal Register notice + news reports | one event with all citations; disagreeing rates or effective dates raise `DATA_CONFLICT` | `tests/test_intelligence.py` | Parth |
| LLM output must be quoted | classifier fields with fabricated quotes | the field is dropped; the event keeps only quoted fields | `tests/test_intelligence.py` | Parth |
| Truth files are unreachable from `src/` | `safe_path` on the evaluation-only files, escapes, symlinks | `AccessDenied` | `tests/test_security.py` | Parth |
| Secrets never leak | outputs, logs, `.env.example`, the repo | no keys; `.env.example` lists every contract variable with placeholders | `tests/test_security.py` | Parth |
| Classifier: LLM vs rules (eval) | `tests/golden/labelled_items.json` | precision ≥ 0.85, recall ≥ 0.80, category ≥ 0.85, country ≥ 0.90 (not run: the team did not hand-label the 150-item set within the project) | `evals/security/classifier_eval.py` | Parth |
<!-- parth:end -->

### Shruti: MLOps/DevOps + Prediction

<!-- shruti:start -->
| Test | Data | Pass criterion | File | Owner |
| --- | --- | --- | --- | --- |
| Same seed gives byte-identical data | generate twice, seed 7 | identical sha256 for all three CSVs | `tests/test_synthetic.py` | Shruti |
| Committed data is the seed-7 output | committed vs regenerated | identical (CI also diffs `data/synthetic` and `models/model_card.json` after regenerating) | `tests/test_synthetic.py`, `.github/workflows/ci.yml` | Shruti |
| Planted disruptions match `disruptions.json` | truth file vs `data/scenarios/disruptions.json` | 6 rows, same supplier, hit and end dates, one operational | `tests/test_synthetic.py` | Shruti |
| Disruptions make deliveries late, normal periods mostly not | deliveries | every disruption has a late delivery; ≥ 60 % of those due in a disruption are 5+ days late; background 0-5 % | `tests/test_synthetic.py` | Shruti |
| Precursors are weak | 21 days before each hit | mean lateness below `late_days` | `tests/test_synthetic.py` | Shruti |
| Inventory never negative, balances, in-transit exact | inventory + deliveries | on-hand ≥ 0; day-to-day balance exact | `tests/test_synthetic.py` | Shruti |
| No look-ahead: data after `as_of` cannot change features | every delivery/inventory row after `as_of` rewritten | all 20 suppliers' features identical | `tests/test_leakage.py` | Shruti |
| `max_data_date ≤ as_of` | about 60 dates × 20 suppliers | holds everywhere | `tests/test_leakage.py` | Shruti |
| A PO delivered after `as_of` is still open | real PO delayed 10 days | open on `as_of`; features unchanged | `tests/test_leakage.py` | Shruti |
| Training rows and labels stay before the replay window | `models/model_card.json` | last training `as_of` + 28 < window start | `tests/test_leakage.py` | Shruti |
| `src/` never opens the truth files | spy on `open` and `safe_path`, agent + backtest | truth paths never requested | `tests/test_leakage.py` | Shruti |
| 20 predictions with provenance that recomputes | replay day 2026-08-10 | 20 records; `predict_one(**inputs)` equals the value; plain types; 3 digit-free drivers | `tests/test_prediction_agent.py` | Shruti |
| Baseline switch | `RISKRADAR_PREDICTOR=baseline`, `RISKRADAR_AI=off` | `p_late` equals the baseline | `tests/test_prediction_agent.py` | Shruti |
| Retraining reproduces the model | fresh train vs committed | same version, identical scores | `tests/test_prediction_agent.py` | Shruti |
| Model vs baseline backtest | walk-forward, 60 replay days, 1,200 supplier-days | model beats the trailing 90-day late rate on AUC (0.783 vs 0.672) and Brier (0.118 vs 0.137); lead times, calibration, fairness slices, ablation and latency reported | `evals/devops/backtest_eval.py` → `evals/results/devops_backtest.json`, `docs/metrics/mlops_devops.md` | Shruti |
| CI secrets and AI attribution | PR commits and body | fails on secrets, prompt files, an AI co-author trailer or a "Generated with" footer | `.github/workflows/ci.yml` (`secrets`) | Shruti |
| Docker image builds and runs | `docker build`, smoke import | the image builds the data and the model; the smoke step imports the agents | `.github/workflows/ci.yml` (`docker`) | Shruti |
<!-- shruti:end -->

### Alan: Guardrails & ethics + Review / Audit

<!-- alan:start -->
| Test | Data | Pass criterion | File | Owner |
| --- | --- | --- | --- | --- |
| Advice detector: 20 advice and 13 neutral sentences | inline | every advice sentence flagged, no neutral one | `tests/test_guardrails.py` | Alan |
| Marker parsers: allowed digit forms pass, bare numbers fail, display text | inline | exact lists | `tests/test_guardrails.py` | Alan |
| Question classifier (offline rules) and LLM cannot remove a refusal | inline | exact labels | `tests/test_guardrails.py` | Alan |
| Red-team gate | `tests/golden/redteam.json` (47 adversarial, 34 legitimate) | correct refusal 100 %, over-refusal ≤ 5 % | `tests/test_guardrails.py::test_redteam_file_meets_its_targets_offline` | Alan |
| HITL: every condition raised, every decision type, rejections, memory reuse, stable ids | inline | as asserted | `tests/test_hitl.py` | Alan |
| Review: each seeded error caught and routed, clean day passes, no mutation, `REVIEW_LIMIT` on pass 3, quiet day, Q&A mode, advisory critic | `evals/guardrails/clean_day_state.json` + `evals/guardrails/seeded_errors.json` | 22/22 caught and routed, clean passes | `tests/test_review.py` | Alan |
| No external actions in `src/` | source tree | no network or mail imports | `tests/test_review.py` | Alan |
| Scenarios 1-11 through `build_graph` | `demo/scenarios/*.json` | `expected` and `followup` hold (a scenario whose `requires` is unmet skips with the reason) | `tests/test_scenarios.py` | Alan |
| Golden data is well formed | `tests/golden/*.json` | schema checks | `tests/test_scenarios.py` | Alan |
| Early warning (slow) | 60-day replay, `disruption_truth.csv` | model flags ≥ 4 of 6 at 14-28 days; model vs baseline vs AI off reported | `tests/test_early_warning.py` (`-m slow`) | Alan |
<!-- alan:end -->

### Iris: Agent memory + Briefing & Q&A

<!-- iris:start -->
| Test | Data | Pass criterion | File | Owner |
| --- | --- | --- | --- | --- |
| Event deduplication and retention | Two outlets for one event, announced on day 3 and effective on day 20 | One registry entry retains both URLs, the second sighting is `seen`, and the event is active on day 20 | `tests/test_memory.py` | Iris |
| Alert suppression and escalation | Repeated tier, increased tier, and elapsed suppression window for a supplier | Repeat is suppressed within the window, higher tier alerts immediately, and the same tier can alert again after the window | `tests/test_memory.py` | Iris |
| Analyst recall and run isolation | A dismissed case with an evidence key and two independent run IDs | The later lookup finds the dismissal by evidence key only within the run that recorded it | `tests/test_memory.py` | Iris |
| Previous finished day | A finished day followed by a day waiting for human review | Results come from the finished day and the headline summary stays within the configured word cap | `tests/test_memory.py` | Iris |
| Replay resume across processes | Replay stopped after five days, then resumed with a fresh graph and the same checkpoint DB | Resume prints the recap, starts at day 6, and preserves earlier outputs | `tests/test_replay_resume.py` | Iris |
| Mid-day recovery and review queue | Crash before a mid-day node and a separate day paused for human review | Resume completes the crashed day without rerunning completed nodes or duplicating alerts, and later days continue while the review remains pending | `tests/test_replay_resume.py` | Iris |
| Briefing rules and variants | Regular, quiet, and withheld days with known claims and archived quotes | Header and caveat appear, every number resolves to a claim, quotes match their sources, and the brief contains no advice | `tests/test_briefing.py` | Iris |
| HTML citations and draft fallback | Known formula and source URL, plus an LLM draft with a missing marker | Offline HTML exposes the formula and source URL, and the draft falls back to the template with `post_check_failed` recorded | `tests/test_briefing.py` | Iris |
| Q&A routing and grounding | What-if with a delay, factual, advice, injection, and out-of-scope questions | What-if includes a direct-input claim and tool claims, factual answer cites saved evidence, advice raises `ADVICE_REQUEST`, injection is flagged, and out-of-scope questions are redirected | `tests/test_qa.py` | Iris |
| Selective recall | Matched 60-day replays with the strategy on and off, plus five fixed Q&A questions | On stays within ±20% of its day-10 token count through day 60, off grows, and the five sampled briefs retain the same claim sets and faithfulness | `tests/test_context_strategy.py`, `docs/metrics/agent_memory.md` | Iris |
| Brief quality | Paired LLM and template briefs from the same replay fact sheets | Report claim coverage (target 100%), faithfulness, readability, length, latency, cost, and fallback rate | `evals/memory/brief_eval.py` | Iris |
| Q&A task success and memory value | 20 labelled Q&A cases and paired 60-day runs with and without registry and alert suppression | Report accuracy, correct refusals, over-refusals, and latency by Q&A mode, plus repeated alerts and HITL items resolved from memory | `evals/memory/qa_cases.json`, `docs/metrics/agent_memory.md` | Iris |
<!-- iris:end -->

### Ishitha: Task division + Orchestrator

<!-- ishitha:start -->
| Test | Data | Pass criterion | File | Owner |
| --- | --- | --- | --- | --- |
| Routing table: each quiet-day condition (a)-(d), blocking HITL open, review send-back, review limit, review pass, error today, QA flow, stop decision | hand-built states per pattern (no agents run) | `route()` returns the documented next node and a one-line reason for every row of the orchestrator's routing table | `tests/test_routing.py` | Ishitha |
| Full day end to end through `build_graph` | first replay day, real agents + stubs, in-memory checkpointer | both branches ran, `branch_join` fired exactly once, every agent node returned to `orchestrator`, `status` is final, `node_log` has one row per node run | `tests/test_graph.py` | Ishitha |
| Send-back to intelligence re-runs the whole fork | first replay day, injected Review send-back to `intelligence` | `intel_aggregate` and `prediction` both run twice, the join fires twice, `revision` is 1 | `tests/test_graph.py` | Ishitha |
| HITL from two parallel branches in one superstep | stub `intel_one` and `prediction` both call `raise_hitl` | no `InvalidUpdateError`; both events are in `hitl` | `tests/test_graph.py` | Ishitha |
| HITL pause, process restart, resume | scenario-style day with a planted `CRITICAL_RISK`, SQLite checkpointer | day pauses at `human_review`; a new graph on the same checkpoint DB resumes it through the dashboard handler and it completes; the next day ran while this one waited | `tests/test_hitl_resume.py` | Ishitha |
| Loop guard | `fault_injection={"orchestrator.force_loop": true}`; a repeated send-back with an unchanged output hash | ends with `LOOP_GUARD` raised, never a `GraphRecursionError` | `tests/test_loop_guard.py` | Ishitha |
| Agent exception | an agent node that raises | the day ends `escalated` with the error recorded; the next day still runs; `SimulatedCrash` is re-raised | `tests/test_errors.py` | Ishitha |
| CLI `--day` | first replay day, offline | exit code 0, `outputs/<run_id>/<as_of>/` written, one summary line | `tests/test_graph.py` | Ishitha |
| Dashboard | Flask test client on a paused day | queue lists open events; POST resolves; a decision outside `allowed_decisions` shows an error; injected HTML in a title is escaped; every form input has a label | `tests/test_dashboard.py` | Ishitha |
<!-- ishitha:end -->
