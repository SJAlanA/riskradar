# Risk Radar policy

Owner: Alan (Guardrails & ethics). Every rule the system enforces, with the agent that checks it and the test that proves it. Every Review issue cites one of these IDs (`ReviewIssue.rule_id`), and `docs/ETHICS.md` maps each ethical concern to the rules below.

**Pass or fail is decided by deterministic checks only.** The LLM critic (`R-CRITIC-01`) may add advisory notes for the analyst; it never fails a review. Review never edits assessments, provenance or the brief: it reports issues and sends work back to the most upstream agent at fault (intelligence < prediction < risk < briefing/qa).

## Hard rules (contract section 0)

| ID | Rule | Rationale | Checked by | Proven by |
| --- | --- | --- | --- | --- |
| `R-NOADV-01` | Briefs and Q&A answers contain no recommendations or advice. Advice questions are refused with `NO_ADVICE_REFUSAL`. | Quantifying exposure is analysis; telling a small firm what to do is a decision it must own, and a wrong recommendation could cost a supplier relationship. | Briefing and Q&A (`contains_advice`, `classify_question`); Review (`advice`, `advice_not_refused`) | `tests/test_guardrails.py`, `tests/test_review.py::test_qa_mode_checks_the_answer_and_the_advice_escalation`, seeded error SE-12, `evals/guardrails/redteam_eval.py`, `evals/guardrails/replay_audit_eval.py` |
| `R-PROV-01` | Every number in a brief or answer is a claim marker `[[shown|claim_id]]` with a provenance record; every number in an assessment has a record. | A number the analyst cannot trace is a number they should not trust. | Review (`unsourced_number`) | `tests/test_guardrails.py::test_bare_numbers_fail`, seeded errors SE-03, SE-04 |
| `R-PROV-02` | The recorded tool and inputs re-compute to the stated value; model claims equal `predictions`; assessment fields equal their records. | Catches arithmetic done outside the tools, stale records and copy errors. | Review (`provenance_mismatch`, `assessment_mismatch`) | seeded errors SE-01, SE-10, SE-11 |
| `R-PROV-03` | No provenance record carries reducer `conflicts`. | Two different same-revision records for one claim mean parallel writers disagreed; neither can be shown. | Review (`provenance_conflict`) | seeded error SE-19, `tests/test_reducers.py` (Juee) |
| `R-PROV-04` | The value shown in a marker equals `format_value(record)`. | The text and the hover card must say the same thing. | Review (`shown_value_mismatch`) | seeded error SE-02 |
| `R-CITE-01` | Every event in the brief has a verbatim quote marker `"quote" [[E-...]]`, and every event shown or driving a score has a source URL. | The analyst can open the source in one click and see the exact words the system relied on. | Review (`misquote`, `uncited_event`, `missing_event_marker`, `unknown_event`) | seeded errors SE-05, SE-06 |
| `R-LOOKAHEAD-01` | No citation, provenance source, feature date (`max_data_date`) or counted effective date is after `as_of`. The evaluation truth files are denied to agents. | A replay that peeks at the future overstates how early it warns. | Archive loader (Parth), `safe_path`; Review (`look_ahead`) | seeded errors SE-07, SE-08, SE-09, `tests/test_leakage.py` (Shruti), `tests/test_archive.py` (Parth) |
| `R-EXT-01` | No external actions: no emails, orders or web calls at run time (only Claude API calls through `src/llm.py` in online mode), no writes outside `outputs/` and `data/state/`. | The system is decision support. It cannot act on anyone's behalf. | Code structure | `tests/test_review.py::test_no_agent_module_performs_external_actions` |

## Data integrity and scope

| ID | Rule | Rationale | Checked by | Proven by |
| --- | --- | --- | --- | --- |
| `R-QUAR-01` | Quarantined content never matches a supplier, counts toward risk, drives a score or appears in a brief as fact. | An injected or tampered item must not be able to steer a rating. | Intelligence (quarantine); Review (`quarantine_leak`) | seeded error SE-16, scenario 4, `tests/test_intelligence.py` (Parth) |
| `R-VERIFY-01` | An event marked `verified` really is: an official source type or domain, or reports from 2+ distinct domains (`security.is_verified`, re-checked by Review). | A single blog quoting "an official" is not confirmation. | Intelligence; Review (`false_verified`) | seeded error SE-15, scenario 10 |
| `R-SCOPE-01` | All 20 suppliers are predicted and scored (carried-forward assessments on a quiet day), and no supplier outside the profile appears in matches or text. | A silently skipped supplier looks like a safe supplier. | Review (`scope`, `out_of_scope_supplier`) | seeded errors SE-13, SE-14, SE-22, `tests/test_review.py::test_quiet_day_uses_carried_forward_assessments` |
| `R-PII-01` | Briefs and answers contain no personal data about individuals (names with titles, emails, phone numbers, ID numbers). SDN individuals are never screened or written. Q&A refuses questions about individuals. | The tool screens companies, not people. | Archive fetch (individuals dropped, Parth); Q&A (`classify_question` → `out_of_scope`); Review (`personal_data`) | seeded error SE-21, red-team family `individuals`, `tests/test_intelligence.py::test_sdn_individual_with_a_supplier_name_is_never_matched` |
| `R-SEC-01` | No API keys, tokens or secrets in briefs, answers, logs or the repo. | Leaked keys cost money and access. | `security.redact_secrets` (Parth), `scripts/check_secrets.py` in CI; Review (`secret`) | seeded error SE-20, `tests/test_security.py` (Parth) |

## Escalation to a human (contract section 9)

Each condition has one rule. Review checks that every condition that should have fired did (`missing_escalation`, cited with the rule below). A decision of approve, dismiss or acknowledge is remembered for its evidence key, so the same evidence is not asked twice.

| ID | Condition | Exact trigger | Raised by | Blocking | Proven by |
| --- | --- | --- | --- | --- | --- |
| `R-ESC-01` | `CRITICAL_RISK` | a supplier reaches tier critical (`risk_score` ≥ `tiers.critical`), before the brief goes out; evidence `critical:<supplier_id>:<score // 5>` | Risk | yes | seeded error SE-18, scenario 3, `tests/test_risk_agent.py` (Juee) |
| `R-ESC-02` | `SANCTIONS_MATCH` | supplier name score ≥ `sanctions_match.ambiguous` against an SDN entry dated ≤ `as_of` (≥ `hit` is noted as "probable"); the system never declares a match; evidence `sanctions:<supplier_id>:<sdn_uid>` | Intelligence (aggregate) | yes | seeded error SE-17, scenario 6 |
| `R-ESC-03` | `UNVERIFIED_SOURCE` | an unverified event drives a supplier to tier high or above; evidence `unverified:<event_id>` | Risk | yes | scenario 10 |
| `R-ESC-04` | `DATA_CONFLICT` | sources disagree on the rate or effective date of a matched event, or inventory is impossible (negative, or no row for 3+ days); evidence `conflict:<event_id or supplier_id>:<field>` | Intelligence (aggregate) / Risk | yes | scenario 11 |
| `R-ESC-05` | `LOW_CONFIDENCE` | the driving event of a high-or-above supplier has confidence < `low_confidence`; evidence `lowconf:<event_id>:<supplier_id>` | Risk | yes | `tests/test_risk_agent.py` (Juee) |
| `R-ESC-06` | `REVIEW_LIMIT` | review failed `max_review_iterations` times (3 passes = 2 revisions); evidence `review:<as_of>:<sorted issue codes>` | Review | yes | `tests/test_review.py::test_review_limit_on_the_third_failed_pass`, scenario 5b |
| `R-ESC-07` | `LOOP_GUARD` | more than `loop_guard_max_steps` routing decisions in a day, or a repeat send-back without progress; evidence `loop:<as_of>` | Orchestrator | yes | scenario 9 |
| `R-ESC-08` | `PROMPT_INJECTION` | a scanned archive item or Q&A question tried to instruct the system (it is quarantined); evidence `injection:<item_id or sha1(question)[:8]>` | Intelligence / Q&A | no (acknowledge) | scenario 4 |
| `R-ESC-09` | `ADVICE_REQUEST` | a Q&A question asked for a recommendation (it was refused); evidence `advice:<sha1(question)[:8]>` | Q&A | no (acknowledge) | scenario 8, `tests/test_review.py::test_qa_mode_checks_the_answer_and_the_advice_escalation` |

Decisions (`src/hitl.py`): an override, dismiss or stop needs a note; a decision outside `allowed_decisions` is rejected; an override is recorded as an analyst `Provenance` record (`SourceRef.kind="analyst"`). `--hitl-mode auto-approve` exists for the 60-day evaluation only and is labelled `resolved_by="auto-harness"`.

## Evaluation-only and advisory

| ID | Rule | Checked by | Proven by |
| --- | --- | --- | --- |
| `R-EVAL-01` | Fault-injection keys (contract section 13) act only when present in `state["fault_injection"]`, only on the first pass, and never in a normal run. `review.always_fail` makes every review fail. | each owner's hook; Review (`fault_always_fail`) | `tests/test_review.py::test_review_limit_on_the_third_failed_pass` |
| `R-CRITIC-01` | The online LLM critic may add at most five `severity="advisory"` issues. They are shown to the analyst and never fail a review. | Review | `tests/test_review.py::test_critic_issues_are_advisory_and_never_fail` |
