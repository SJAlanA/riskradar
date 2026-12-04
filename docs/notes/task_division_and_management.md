# Notes: task division and management (Ishitha)

Scope: the Orchestrator agent, the graph (`src/graph.py`), the CLI (`run.py`), the dashboard, the test fixture in `tests/conftest.py`, traces and orchestration metrics.

## Design choices, trade-offs and failure modes

**Hub and spoke with one parallel fork.** Every agent returns to one orchestrator, so there is a single place that decides what runs next and a single audit trail (`route_history` plus an `info` handoff with a one-line reason per decision). Agents never call each other. The one exception to strict sequence is the fork: Intelligence and Prediction share no inputs, so they run in parallel and meet at `branch_join`, which waits for both. Juee's timing eval measures the gain at about 2x on that stage. The cost of a hub is extra steps (a normal day is 5 routing decisions), and a send-back must pass through the orchestrator. That cost buys one place where the loop guard, the review bound and HITL pauses are enforced.

**Deterministic routing.** No LLM decides where the day goes. Routing is one pure function of the state, with a docstring table and a test row per pattern, so the same state always routes the same way and a grader can check every decision. An LLM router could be wrong silently, for example skipping a human review, and would add cost to every step for no measurable benefit: the decision points are all rules ("a blocking event is open", "review failed and named risk").

**Re-runs replace, not append.** Before any re-run the orchestrator bumps `revision`, and the reducers keep the highest revision, so a corrected citation replaces the bad one. A send-back to intelligence or prediction re-runs both branches, because the join only fires when both have run again.

**Failure modes and their guards.**
- An agent raises: the node wrapper records it in `errors`, and the orchestrator ends the day `escalated` with a "results withheld" brief; the next day still runs.
- A runaway loop: the loop guard fires on the step budget (40) or on a repeat send-back whose target produced the same output, and asks a human. It fires long before LangGraph's recursion limit (150).
- A bad analyst decision (not allowed, or a missing note): `human_review` pauses again with the reason instead of crashing.
- A killed process: every superstep is checkpointed, so the day resumes from the last finished node.
- The quiet-day rule fired on almost no day at the original 0.05 threshold. At 0.15 it skipped `risk` on 5 of 60 days when it was chosen and on 1 of 60 with the final data and model; the trade-off is that a one-day `p_late` move of up to 0.15 waits for the next scored day (see the iteration log).

## Why AI here (and why not)

The Orchestrator is deliberately not AI. Its comparison is the rubric's "simpler alternative" in the other direction: the deterministic router routes all 36 routing-table patterns correctly, costs nothing, and its decisions are reproducible. AI earns its place in the agents the orchestrator calls: classifying messy news (Parth) and writing readable briefs (Iris), each measured against a rules version.

## Likely questions

1. **Why not let an LLM pick the next agent?** Every decision point is a rule over state. A rule is free, reproducible and testable; an LLM could skip a mandatory human review, and a wrong route is hard to detect.
2. **What stops an infinite review loop?** Two bounds. Review raises `REVIEW_LIMIT` on its third failed pass, and the orchestrator's loop guard raises `LOOP_GUARD` after 40 decisions or on a repeat send-back with no change. Both hand the day to a human.
3. **What happens if a day is waiting on a human?** It is a paused checkpoint thread. The replay moves on to the next day; the analyst resolves it later in the dashboard or with `run.py --resolve`, and that day resumes where it stopped.

## AI tools used

Claude Code (Opus) wrote the first drafts of the graph, orchestrator, CLI, stubs, tests and these docs, following the team contract and Ishitha's prompt.

Changed by hand: I worked on branches with PRs and approved each phase and push; reviewed the dashboard screenshots (light and dark, desktop and phone) before its PR; chose the quiet-day threshold of 0.15 after measuring 0 of 60 quiet days at 0.05; found the loop-guard versus `REVIEW_LIMIT` conflict by tracing scenario 5b by hand; pinned the real inventory in my eval after another eval broke CI; reviewed and approved Juee's Risk & Impact PR (#3).

What worked: the routing-table tests caught a floating-point boundary bug (0.25 - 0.20 < 0.05), and running the real graph found a SQLite checkpointer deadlock that the in-memory checkpointer used by the other tests never showed. What didn't: the quiet-day rule never fired until both the threshold and the memory stub's event registry were fixed, and one iteration-log draft claimed a failure that had only been foreseen in design and had to be corrected.
