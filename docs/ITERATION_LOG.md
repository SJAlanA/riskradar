# Iteration log

Every test-driven change the team made, compiled from `docs/iterations/<area>.md` (contract section 19.8). Each row names what failed, what changed and the metric before → after. The full entry, with commands and the way to run the old behaviour, is in the linked file.

| # | Area (owner) | What failed | What changed | Before → after |
| --- | --- | --- | --- | --- |
| 1 | Prediction (Shruti) | Backtest: the model had nothing to learn; all planted disruptions sit in the replay window, after training | 20 past disruptions, one per equal slot of the training history (`53634bc`) | Replay AUC 0.52 → 0.67; false alarms 27 → 6 per 100 supplier-days |
| 2 | Prediction (Shruti) | Real weather features collapsed the F1-chosen alert threshold to "flag everything" | Threshold chosen under a false-alarm budget on validation (5 per 100) | AUC 0.669 → 0.691 at an honest operating point |
| 3 | Prediction (Shruti) | With the real disruption schedule, D5's only delivery arrived on time (`test_synthetic` failed) | The delivery due in a disruption's first week is always late | 1 → 2 of 6 flagged early; AUC 0.778 → 0.783 |
| 4 | Security (Parth) | Injection eval: v1 regex missed encoded and obfuscated attacks | Normalise and decode before matching (v2) | Detection 0.52 → 0.92 (planted 0.60 → 1.00); false positives 0 → 0 |
| 5 | Security (Parth) | Spaced-out "I g n o r e …" overrides still passed v2 (joined letters break word boundaries) | A letters-only check for the common override phrase | Detection 0.88 → 0.92 (23 of 25) |
| 6 | Security (Parth) | "September" was rewritten to "Sepember", so a conflicting notice got its own event and no `DATA_CONFLICT` | Only a standalone "Sept" is rewritten | Conflict not raised → `DATA_CONFLICT` with the official 15 % |
| 7 | Security (Parth) | US trade measures matched the US suppliers by country | US measures never put "US" in `countries` | `PL-CONF-01` matched US suppliers → only TH |
| 8 | Guardrails (Alan) | Red-team set written before tuning: rules v1 over-refused 3 of 34 legitimate questions | Question rules v2 (`b3f3864`) | Correct refusal 97.9 % → 100 %; over-refusal 8.8 % → 0 % |
| 9 | Inter-agent communication (Juee) | A lint autofix (`int \| float` → `float`) broke MCP / in-process parity | Annotations restored, rule ignored with its reason (`ff8d180`) | Parity failures 19 → 0 of 21 cases |
| 10 | Inter-agent communication (Juee) | The parity check read the wrong inventory file when run on its own | Fixture set before any MCP session starts (`a91e6d0`) | Errored standalone → 0 mismatches either way |
| 11 | Orchestrator (Ishitha) | The quiet-day rule almost never fired (1 of 59 transitions at 0.05) | `max_p_late_change` 0.05 → 0.15 and first-seen events recorded (`5beec20`) | Quiet days 0 → 5 of 60 at the time (1 of 60 on the final data) |
| 12 | Orchestrator (Ishitha) | Traced by hand: the loop guard would pre-empt `REVIEW_LIMIT` in scenario 5b | Review's own bound wins when Review has a pass left | Scenario 5b fails → passes |
| 13 | Orchestrator (Ishitha) | Listing paused days deadlocked on SQLite (test hung) | Thread ids materialised before reading state (`ff96b0a`) | Hang → passes in about 7 s |
| 14 | Memory (Iris) | A recalled quarantined item raised `missing_escalation` and hit `REVIEW_LIMIT` | Quarantined observations kept for audit but filtered at Intelligence recall | Dashboard flow blocked → completes |
| 15 | Q&A (Iris) | A generic weather question was treated as factual | Factual intent needs a named supplier or exposure topic | Q&A 19 → 20 of 20 |
| 16 | Briefing (Iris) | A model draft missing its claim markers | Post-check rejects it; the template is published | Dropped markers published → `post_check_failed`, template used |
| 17 | Memory (Iris) | 45 of days 10-60 outside the ±20 % token band | Repeated headlines kept once | 45 → 17 days out of band, same claims and fact sheets |
| 18 | Evaluation harness (Alan, Shruti) | Comms evals left `RISKRADAR_INVENTORY_CSV` set, so later evals scored the fixture inventory (901 false `DATA_CONFLICT`s) | Each eval's environment restored, risk_tools server restarted (#26, this PR) | 10 of 12 scenarios erroring → 11 of 11 pass (one skipped) |
| 19 | Evaluation harness (Shruti) | Replay audit counted URL digits in `[Source](<url>)` links and escaped quotes (`&amp;`) as rule breaks | Audit reads the brief as Review checked it | Untagged numbers 442 → 0; uncited events 3 → 0 |

Detail: [MLOps/DevOps](iterations/mlops_devops.md) (1-3), [security](iterations/security.md) (4-7), [guardrails and ethics](iterations/guardrails_and_ethics.md) (8), [inter-agent communication](iterations/inter_agent_communication.md) (9-10), [task division and management](iterations/task_division_and_management.md) (11-13), [agent memory](iterations/agent_memory.md) (14-17). Rows 18-19 are described in the PRs that made them.
