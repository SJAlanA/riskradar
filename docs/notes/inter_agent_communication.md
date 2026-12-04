# Notes: inter-agent communication (Juee)

Scope: the shared state and reducers, agent messages, the LLM gateway, the provenance format, the company data, the `risk_tools` MCP server and client, and the Risk & Impact agent.

## Design choices, trade-offs and failure modes

**Agents share state, not calls.** Each agent is a LangGraph node that returns a partial update. Agents talk only through `handoffs` messages (`handoff`, `send_back`, `escalate`, `info`) and HITL events. Only orchestrator-owned nodes route. That makes every interaction an auditable record in `audit.json`, and lets any agent be swapped for a stub. The cost is indirection: a send-back reaches its target only through the orchestrator.

**Reducers instead of locks.** Intelligence (four `intel_one` branches) and Prediction write in the same superstep. Every key that two nodes can write has a reducer that is commutative and associative, and the tests prove it by folding the writes in every order. A `revision` counter decides who wins: a re-run writes a higher revision, so a stale record is *replaced*, not unioned. Without it, Review could never remove a bad citation and the loop would never converge. Within one revision, events from several sources merge, and disagreeing rates or dates go into `conflicts`. For other records, disagreements keep a deterministic winner and list the losers. Review fails any record with `conflicts`, so a race can never be silent. Getting attribution right needed a small contract addition (`Event.field_sources`). Without it, a source that stated no rate, merged first, made the result depend on arrival order.

**Deterministic numbers behind MCP.** Every number a reader sees comes from a `risk_tools` call and carries a `Provenance` record with the exact tool arguments, so Review can re-run it. The tools use `Decimal` and round half-up. Python's `round()` would fail hand-computed .5 cases (0.25 → 0.2). MCP adds about 0.84 ms per call over in-process (about 70 ms per day). Serving the tools over MCP keeps a clean boundary that another client (the dashboard, a future agent) can call. The risk is drift between the two paths: the parity test caught a lint autofix that changed `int | float` to `float` and made 19 of 21 cases disagree.

**One LLM gateway.** `src/llm.py` is the only module that imports `anthropic`. It enforces the current API rules: no sampling parameters, no `thinking`, no forced tool choice, effort and `max_tokens` from config per purpose, and stop-reason checks. Every failure returns `None` plus a `fallback_reason`, so agents fall back to rules and a day never crashes. Record/replay makes online runs reproducible without a key.

**Failure modes.** A stale or negative inventory row raises `DATA_CONFLICT` and scores with zero stock (the conservative choice), so a data error makes the system *more* cautious. A missing prediction raises, because silently scoring with `p_late = 0` would hide real risk. Remaining risks: the expected-delay table is a judgement call, and `max(p_late, event confidence)` treats classifier confidence as a probability of disruption, which it only approximates.

## Why AI here (and why not)

Risk is **deliberately not AI**. Days of cover, revenue at risk and the risk score are arithmetic on known inputs. A deterministic tool gets them right 100% of the time (21/21 hand-computed cases, 80/80 numbers re-compute), is free, and is explainable line by line. An LLM adds cost and error and makes "every number links to its source" harder to prove. AI earns its place upstream instead: classifying messy news and predicting lateness. Risk turns those uncertain inputs into auditable numbers. (Stretch, not done yet: asking the LLM to compute the hand-computed cases and reporting its error rate next to the tools' zero.)

## Likely questions

1. **What stops two parallel agents from overwriting each other?** Reducers on every shared key. They are order-independent (permutation-tested), keep conflicting versions in `conflicts` instead of dropping them, and use `(as_of, revision)` so that re-runs replace stale work.
2. **How do you know a number in the brief is right?** It is a claim marker pointing to a provenance record. Review re-runs `call_tool(tool, **inputs)` and compares. The completeness eval does the same for every number (100% on the fixture day; the full replay comes at integration).
3. **Why MCP if in-process is 13× faster?** The absolute cost is about 70 ms per day. MCP gives a real tool boundary (separate process, typed schema) that other clients can reuse, and a parity test keeps the two paths identical.

## AI tools used

Claude Code (Opus) wrote the first drafts of all the code, tests and docs in this area, following the team contract and Juee's prompt. Juee reviewed every change and owns the result.

What worked: designing the reducers around "every order must give the same result" exposed an order-dependence in conflict attribution before any agent depended on it. It was fixed with `field_sources` and is now permutation-tested. The parity test also caught a lint autofix that would otherwise have shipped. What didn't: an over-broad lint autofix was accepted at first and changed wire behaviour. One eval passed only because two fixtures shared a row, which a standalone run exposed. The hand-computed cases were worked in the session; Juee should re-check them in a spreadsheet before the report quotes them.

Changed by hand: reverted the over-broad lint autofix; re-checked the 21 hand-computed cases in a spreadsheet (all matched); edited the wording of the "Likely questions" answers.
