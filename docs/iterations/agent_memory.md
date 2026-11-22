# Agent memory iterations

## Keep quarantined observations out of later risk runs

In the dashboard integration test, dismissing a sanctions near-match should have completed the day. An earlier quarantined item was recalled without its original HITL event, so Review raised `missing_escalation` and reached `REVIEW_LIMIT`. The expected flow was blocked.

The registry now retains the audit observation while filtering it at the Intelligence recall boundary. `test_quarantined_event_is_kept_in_registry_but_never_recalled_by_intelligence` reproduced the problem and verifies the boundary. This change preserves both the stored evidence and the original injection decision.

## Keep factual Q&A within the supplier scope

The initial offline labelled set passed 19 of 20 questions. The broad domain rules treated a generic Paris weather question as factual. Q&A now checks for a named supplier or a company exposure topic before following a factual classification. The same fixed set passed 20 of 20 afterward. The original case is retained in `evals/memory/qa_cases.json`.

## Preserve claim and event markers during drafting

The response writer test supplies a draft missing all of its claim markers. The post-check rejects the draft and records `post_check_failed`. Published evidence then comes from the same template used for the offline comparison. `test_dropped_marker_falls_back_to_template` verifies the full writer path through its audit log.
