# Architecture

Owner: Ishitha. The code-level contract for state, messages and reducers is in `docs/DESIGN.md` (Juee); this page shows how the pieces run together.

## The graph

`src/graph.py` builds one LangGraph `StateGraph` per process. The diagram below is generated from the compiled graph (`build_graph().get_graph().draw_mermaid()`), so it cannot drift from the code. Dashed edges are routing decisions; solid edges are fixed.

```mermaid
graph TD;
	__start__([start]) --> orchestrator;
	orchestrator -.-> intel_dispatch;
	orchestrator -.-> prediction;
	intel_dispatch -.->|Send x4| intel_one;
	intel_one --> intel_aggregate;
	intel_aggregate --> branch_join;
	prediction --> branch_join;
	branch_join --> orchestrator;
	orchestrator -.-> risk --> orchestrator;
	orchestrator -.-> briefing --> orchestrator;
	orchestrator -.-> qa --> orchestrator;
	orchestrator -.-> review --> orchestrator;
	orchestrator -.-> human_review --> orchestrator;
	orchestrator -.-> finalize --> __end__([end]);
```

The raw export is `docs/graph.mmd`; `docs/graph.png` is rendered from it with the Mermaid CLI on a laptop (`npx @mermaid-js/mermaid-cli -i docs/graph.mmd -o docs/graph.png`), not by LangGraph's renderer, which calls a web service.

**Hub and spoke with one parallel fork.** Intelligence (one `intel_one` per source: news, Federal Register, sanctions, weather) and Prediction do not depend on each other, so they run in the same supersteps and meet at `branch_join`, which waits for both. Everything after the join depends on both, so it runs in sequence, and every agent returns to the orchestrator. One day takes 3 to 4 seconds offline.

**Threads.** Each replay day is its own checkpoint thread (`<run_id>:<as_of>`), each question too (`<run_id>:qa:<n>`). A day that waits on a human is a paused thread; the next day starts its own thread and runs. `CHECKPOINT_DB` (SQLite) keeps paused days across process restarts, so the dashboard and `run.py --resolve` can resume them later.

## Components

| Component | Inputs | Outputs | AI or deterministic, and why | Owner |
| --- | --- | --- | --- | --- |
| Orchestrator (`src/agents/orchestrator.py`) | the whole state | `next_agent`, `route_history`, an `info` handoff per decision, `status`, `revision`, `rerun`, `previous`, `quiet_day` | Deterministic. Routing must be reproducible and auditable, and every decision point has a rule that a test can check. An LLM router would add cost and could skip a human review. | Ishitha |
| Intelligence (`intel_dispatch`, `intel_one`, `intel_aggregate`) | frozen archive for `as_of` | cited events, event status, supplier matches, `SANCTIONS_MATCH`, `DATA_CONFLICT`, `PROMPT_INJECTION` | LLM classifier with a rules fallback; injection scan and matching are deterministic | Parth |
| Prediction | synthetic delivery history up to `as_of` | `p_late` per supplier with provenance | Gradient-boosting model, compared against a trailing-rate baseline | Shruti |
| Risk & Impact | events, matches, predictions, inventory | 20 assessments, every number from a `risk_tools` call | Deterministic: arithmetic on known inputs | Juee |
| Briefing / Q&A | assessments, events, provenance | brief or answer with claim and event markers | LLM prose with a template fallback | Iris |
| Review / Audit | everything above | pass or send-backs, `REVIEW_LIMIT` | Deterministic checks; an optional LLM critic adds advisory notes only | Alan |
| `human_review` (`src/graph.py`) | oldest blocking open HITL event | `interrupt`, then the analyst's resolution | Human | Ishitha |
| `finalize` (`src/graph.py`) | merged state | final `status`, `outputs/`, `memory.save_day` | Deterministic | Ishitha |
| Node wrapper (`src/graph.py`) | every node call | `node_log`, `errors` | Deterministic: an exception ends the day `escalated`, never the replay | Ishitha |
| CLI (`run.py`) and dashboard (`src/dashboard/`) | the checkpointer and memory | days, replays, questions, resolutions | Deterministic; both resume with the same payload | Ishitha |

## Routing decision points

The routing function is `orchestrator.route(state)`; its docstring holds the full table, and `tests/test_routing.py` has one row per pattern.

1. **Errors first.** An `errors` entry ends the day `escalated`, even if a HITL event is open (it stays in the queue). A failing agent must not loop.
2. **Loop guard.** More than `loop_guard_max_steps` (40) decisions in a day, or a send-back to the same agent for the same issue codes while that agent's output hash is unchanged, raises `LOOP_GUARD`. A normal day takes 5 decisions, so 40 leaves room for every legitimate re-run. Review's own loop is bounded by `REVIEW_LIMIT`; when Review has one pass left, the loop guard leaves the repeat to it, because `REVIEW_LIMIT` names the open issues.
3. **Blocking HITL.** Any blocking open event routes to `human_review`, one event per interrupt, oldest first.
4. **Send-backs.** The orchestrator re-enters at the most upstream agent named (intelligence < prediction < risk < briefing < qa) and increments `revision`, so re-written records replace stale ones. A send-back to intelligence or prediction re-runs the whole fork, because the join waits for both branches.
5. **Quiet day.** After the join: if yesterday has all 20 assessments, no counted matched event is new or takes effect today, every `p_late` moved less than `max_p_late_change`, and nothing is pending, `risk` is skipped and yesterday's assessments are carried forward. The threshold is 0.15: at the original 0.05 almost no day could be quiet. Over the 60-day replay 1 day is quiet on the final data (5 when the threshold was chosen) (see `docs/iterations/task_division_and_management.md`).
6. **Pass → finalize.** Review passed, or the analyst approved a `REVIEW_LIMIT` or `LOOP_GUARD`; `stop` ends the day `escalated` with a "results withheld" brief.
