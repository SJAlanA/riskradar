# Implementation notes

The design decisions behind Risk Radar, compiled from each owner's `docs/notes/<area>.md` (which have the full reasoning, "Why AI here" and likely questions). Measured results are in [`metrics.md`](metrics.md); every claim is traced in [`CLAIMS.md`](CLAIMS.md).

## Topology: hub and spoke with one parallel fork (Ishitha)

Every agent returns to one deterministic orchestrator, so one place decides what runs next and one audit trail (`route_history` plus a one-line reason per decision) explains it. Agents never call each other. Intelligence and Prediction share no inputs, so they run in parallel and meet at `branch_join`; Juee's timing eval measures about 2x on that stage. The hub costs extra steps (5 routing decisions on a normal day) but is the single place where the loop guard, the review bound and human pauses are enforced. Routing is a pure function of state with one test row per pattern (36 patterns): an LLM router could silently skip a human review.

## Parallel branches and reducers (Juee)

Every key two nodes can write has a commutative, associative reducer, and the tests fold the writes in every order. A `revision` counter decides who wins: a re-run writes a higher revision, so a corrected record replaces the stale one instead of being merged with it. Disagreeing sources are kept in `conflicts` rather than dropped, and Review fails any record with conflicts, so a race is never silent. `Event.field_sources` was added when conflict attribution turned out to depend on arrival order.

## Numbers only from deterministic tools (Juee)

Every number a reader sees comes from a `risk_tools` call over MCP and carries a `Provenance` record with the exact arguments, so Review can re-run it. The tools use `Decimal` with half-up rounding. MCP costs about 70 ms per day over in-process; a parity test keeps the two paths identical. Risk is deliberately not AI: arithmetic on known inputs is exact, free and explainable.

## Quiet-day skip (Ishitha)

After the join, if yesterday has all 20 assessments, no counted event is new or takes effect today, every `p_late` moved less than `max_p_late_change` (0.15) and nothing is pending, `risk` is skipped and yesterday's scores carry forward. At the original 0.05 almost no day qualified (iteration log row 11). Trade-off: a one-day `p_late` move of up to 0.15 waits for the next scored day.

## Review loop and loop guard (Alan, Ishitha)

Review is deterministic: it re-runs every provenance record, checks every quote is verbatim, compares every date with `as_of` and re-derives `verified`. It never edits; it sends work back to the most upstream agent at fault. Two bounds stop a loop: `REVIEW_LIMIT` after three failed passes, and the orchestrator's `LOOP_GUARD` after 40 decisions or a repeat send-back with unchanged output. Both hand the day to a human. The online critic can add advisory notes only.

## Human review (Alan, Ishitha)

Nine conditions raise a case. A blocking case pauses only that day's checkpoint thread (`<run_id>:<as_of>`); the replay moves on, and the analyst resolves it later from the dashboard or `run.py --resolve` with the same resume payload. Decisions are remembered by evidence key, so a dismissed sanctions near-match is not asked again; override, dismiss and stop need a note, and an override becomes analyst provenance.

## Memory and context strategy (Iris)

SQLite holds the event registry, alert history, analyst decisions, day snapshots and the replay window, all keyed by run id so demo, eval and analyst runs never share decisions. Checkpoints and business memory are separate files. Selective recall caps rolling headlines, decisions and open events, so prompt tokens stay roughly flat across the replay instead of growing with every prior brief; repeated headlines are kept once (iteration log row 17).

## Leakage controls (Shruti, Parth)

One function builds features for training, backtest and the live agent, and reads only data dated on or before `as_of`; a delivery after `as_of` counts as still open. Tests rewrite every row after `as_of` and check the features do not change. Training stops before the replay window, and the alert threshold is chosen on a validation split before it. The archive loader never returns an item published after `as_of`, sanctions entries are dated by their first OFAC action, and `safe_path` denies `src/` access to the evaluation-only truth files.

## Injection defence (Parth)

Every archive item is scanned before any model reads it: normalise, decode, then regex families. A flagged item becomes a quarantined event that is never matched or scored, with a non-blocking `PROMPT_INJECTION` case for the analyst. Text that reaches a model is escaped and wrapped as untrusted data, and every value the classifier returns needs a verbatim quote from the item. A day with and without an injected item gives identical events and scores.

## Ethics in code (Alan)

Each concern maps to a policy rule, the code that enforces it and a test (`docs/ETHICS.md`): no advice (detector, question classifier, refusals logged), provenance on every number, the single-source rule for unverified news, no personal data in briefs, bias slices by region, and the decision-support header on every brief.

## Known failure cases and limitations

Compiled from `evals/results/*_failures.json`.

| Area | Failure | Count | Suspected cause | Source |
| --- | --- | --- | --- | --- |
| Early warning | Planted disruptions not flagged 14-28 days early by the full system | 4 of 6 (D1, D2, D3, D5) | D2, D3 and D5 hit on the first two days of the replay, so the warning window lies before it; D1 (S04, weather) peaked at score 35, below elevated (40) | `guardrails_failures.json` `early_warning`, `devops_failures.json` |
| Prediction | False alarms | 3.8 per 100 supplier-days (model) | recent late deliveries that were background noise; Europe's rate is 25 % vs at most 2.2 % elsewhere (suspected seasonal confound) | `devops_failures.json`, `guardrails_bias.json` |
| Matching (rules classifier) | Golden cases the full pipeline gets wrong | 6 of 34 | the rules classifier reads a country or category a human would not (for example Hamilton, New Zealand matched the Hamilton, Canada supplier); one Section 301 notice found no event | `guardrails_failures.json` `golden_match` |
| Injection | Red-team injections missed by regex | 2 of 25 (RT-19, RT-20) | semantic attacks with no fixed phrase; only the LLM second opinion can catch them | `security_failures.json` |
| Q&A rules v1 | Missed refusal and over-refusals | 1 and 3 of 81 (all fixed in v2) | no pattern for "choose between … which one"; domain patterns too broad | `guardrails_failures.json` `redteam` |
| Context strategy | Days outside the ±20 % token band | 21 of days 11-60 | daily fact sheets and recent evidence still vary in size | `memory_failures.json` |
| Classifier, LLM vs rules | Not measured | n = 0 | the team did not hand-label the 150-item set within the project; the LLM arm also needs an API key | `security_classifier.json` |

Limits of the evidence as a whole: one fictional company, six planted disruptions, a synthetic delivery history from one seed, and headline-only news. The results show the system works as designed on this data; they do not show how often it would be right for a real firm.
