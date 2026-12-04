# Notes: Guardrails & ethics (Alan) and the Review / Audit agent

## Design choices, trade-offs and failure modes

**Pass or fail is deterministic; the LLM only advises.** Review re-runs every provenance record's tool with its recorded inputs, checks every quote against the event's citations, compares every date with `as_of` and re-derives `verified` from the URLs. None of that needs a model, and a model in the pass/fail path would make the safety gate itself unreliable and unrepeatable. The online critic can add at most five advisory notes for the analyst (implied recommendations, overstated certainty) and never fails a day. Trade-off: rules cannot judge whether a notice was *read* correctly; that is the classifier eval's job, and the notes say so rather than claiming Review proves truth.

**Review never edits.** It reports `ReviewIssue`s with a policy rule and sends work back to the most upstream agent at fault, because re-entering upstream re-runs everything downstream. Fixing text in place would hide the faulty agent and break the provenance chain. The cost is a wasted re-run when routing guesses wrong; `REVIEW_LIMIT` after three passes bounds it.

**Rules have the last word on advice.** `classify_question` asks the fast model only when the rules did not already refuse, and the model can turn an answer into a refusal but never the reverse. Going online can only make the system more cautious. The price is over-refusal, so the red-team eval reports both rates, and the first iteration was driven by over-refusal (8.8 % → 0 %), not just misses.

**HITL decisions are remembered by evidence, not by day.** The `evidence_key` (for example `sanctions:S15:PL-SDN-01`) means a dismissed near-match is not asked again, which addresses alert fatigue. Only approve, dismiss and acknowledge are reused; override, send-back and stop are day-specific. Override, dismiss and stop need a note, and an override becomes an analyst provenance record, so a human change is as traceable as a computed one.

**Evaluation is honest about its runner.** Every result records its runner: `"graph"` (the compiled graph, used for all final results) or `"agents-direct"` (the real agents in graph order, used before the graph was merged). The reference brief used for Review tests is labelled as a stand-in for Iris's Briefing agent.

**Failure modes.** Advice phrased outside the patterns ("the obvious move is…") passes offline; the critic and new red-team cases are the mitigation. The red-team numbers are optimistic because v2 was fixed on the same set. `untagged_numbers` is strict by contract, so a numbered markdown list in a brief fails review. Scenario 1 needed the quiet-day threshold raised from 0.05 to 0.15 before it could pass. Scenario 3 is skipped with its measured score: on the committed data no supplier reaches critical on its day, and the runner reports that instead of faking it.

## Why AI here

Measured end to end on the 60-day replay (`docs/metrics/guardrails_and_ethics.md`, section 1): the full system flags **2 of 6** planted disruptions 14-28 days early (mean lead 24 days), against **0 of 6** for the trailing-rate baseline and **0 of 6** for the rules-only system (`RISKRADAR_AI=off`), with 4.4 false alarms per 100 supplier-days (5.2 for both the baseline and the rules-only system). One of the two (D6, operational) has no news signal at all and is visible only to the delivery-history model. The charter target of 4 of 6 is not met: three of the four misses (D2, D3, D5) hit on the first two days of the replay, so their 14-28 day window lies before it, and D1 never reached elevated. In my own area, AI is deliberately *not* the gate: the online question classifier is an extra layer that can only add refusals.

## Likely questions

1. *How do you know the system never gives advice?* Three layers: the advice detector on every brief and answer (Review fails the day), the question classifier with a standard refusal and an `ADVICE_REQUEST` for a human, and the red-team set: 100 % of 47 adversarial questions refused, 0 % of 34 legitimate ones, plus the replay audit (zero advice sentences) once real briefs exist.
2. *What does Review actually check, and what can it miss?* Consistency: every number re-computes from its record, every quote is verbatim, nothing is dated after the replay day, quarantined items never count, every escalation that should fire did. On 22 seeded errors it caught and correctly routed 22, with no false positives on 5 real days. It cannot tell whether the classifier read a notice correctly or whether the model is calibrated; those have their own evals.
3. *Why not let an LLM review the brief?* A safety gate must be repeatable and explainable. The LLM critic is there for what rules can't see, but its notes are advisory; making it decide would mean a pass could change between two runs of the same day.

## AI tools used

- **What Claude (Claude Code) wrote:** the first drafts of everything in this area from the shared contract and my task brief: `src/guardrails.py`, `src/hitl.py`, `src/agents/review.py`, the two review prompts, the tests, the golden data (match cases, red-team set, seeded errors, scenario files, labelling queue and CLI), the evaluation harness (`evals/run_all.py`, `evals/guardrails/`), `data/policy.md`, `docs/TEST_PLAN.md`, `docs/ETHICS.md`, `demo/eval_case_2.md`, the metrics and iteration docs and these notes. It also ran the real agents over the whole replay window to choose scenario days and to find the quiet-day and critical-tier problems above before the graph exists.
- **What worked:** writing the red-team set before tuning the rules gave an honest v1 baseline and a real iteration. Mutating a real passing day (instead of a hand-made fixture) for the seeded errors found one case where the mutation itself was wrong (SE-15 changed only one of three citations) rather than hiding a gap.
- **What didn't:** the golden matching cases include 14 synthetic news items because they were written before the GDELT archive was fetched; they should be swapped for real items. The labelled set's 150 items are queued but **not labelled**: labels must come from people, so my block (101-125) is still to do with the CLI.
- **Changed by hand:** all design choices, analysis and manual testing of the code are mine; I also managed the project's version control on GitHub.
