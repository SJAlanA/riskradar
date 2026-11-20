# Risk Radar design: state, messages, tools and provenance

Owner: Juee (inter-agent communication). This is the code-level companion to the shared contract. When this file and the code disagree, the code (and `tests/contract_snapshot.json`) wins and this file is a bug.

## 1. How agents communicate

Agents never call each other. Each agent is a LangGraph node `run(state) -> dict` that returns a **partial update**. Agents interact in three ways only:

1. **Shared state.** Each agent reads what upstream agents wrote and writes only the keys in `AGENT_OUTPUT_KEYS` (`src/state.py`).
2. **Messages.** `src/messages.py` appends `AgentMessage`s to `handoffs`: `handoff`, `send_back` (redo these targets because of these issue codes, optionally with analyst `updates`), `escalate`, `info`. Only the orchestrator routes, and it routes on these messages.
3. **HITL events.** `raise_hitl` (Alan) appends to `hitl`. The orchestrator pauses the day for any blocking open event.

Agents never set `status` or `next_agent`. Only orchestrator-owned nodes do.

## 2. State schema

| Key | Written by | Reducer |
| --- | --- | --- |
| `run_id`, `as_of`, `mode`, `context_strategy`, `fault_injection`, `qa.question` | initial input (`initial_state`) | – |
| `status`, `next_agent`, `rerun`, `revision`, `previous`, `quiet_day`, `outputs` | `orchestrator`, `human_review`, `finalize` | – |
| `route_history` | orchestrator | `operator.add` |
| `events` | `intel_one`, `intel_aggregate` | `merge_events` |
| `event_status`, `matches`, `new_event_ids` | `intel_aggregate` | – |
| `predictions` | `prediction` | `merge_predictions` |
| `assessments` | `risk`; `finalize` on quiet days | `merge_assessments` |
| `provenance` | `prediction`, `risk`, `briefing`, `qa`, `human_review` | `merge_provenance` |
| `brief` / `qa` | `briefing` / `qa` | – |
| `review`, `review_iterations` | `review` | – |
| `hitl` | any agent via `raise_hitl`; `human_review` | `merge_hitl` |
| `handoffs` | any agent via `src/messages.py` | `operator.add` |
| `token_log` | any agent that calls `src/llm.py` | `operator.add` |
| `node_log`, `errors` | node wrapper in `src/graph.py` | `operator.add` |

**Parallel-writer rule.** `intel_one` (x4) and `prediction` run in the same superstep, so they may write only keys that have a reducer. Two parallel writes to a key without a reducer raise `InvalidUpdateError` (`tests/test_stub_graph.py` shows both cases). That is why `raise_hitl` returns only `{"hitl": [...]}`.

**Plain types only.** Everything in state is JSON-serialisable (no numpy scalars, no datetimes, no Pydantic objects). `provenance.record` calls `json.dumps` on every record so a bad value fails at the source instead of inside the checkpointer.

## 3. Reducer rules

All reducers are pure, commutative and associative. `tests/test_reducers.py` folds 3-4 writes in every order with `itertools.permutations` and asserts one identical result.

**Rank.** For keyed records (`events`, `predictions`, `assessments`, `provenance`) the record with the highest `(as_of, revision)` wins. The orchestrator increments `revision` before every re-run and agents stamp it on what they write, so a re-run replaces stale records, including a bad citation, instead of unioning with them.

**Same rank, `events`** (the same event reported by several sources in one superstep) merges into one event:

| Field | Rule |
| --- | --- |
| `citations` | union by `ref_id`, sorted |
| `countries`, `hs_codes`, `entities`, `injection_flags` | sorted union |
| `severity`, `confidence` | max |
| `quarantined` | any |
| `classifier` | `llm` if any report used it |
| `source`, `title` | from the highest-priority source: federal_register > sanctions > weather > news |
| `verified` | recomputed with `src.security.is_verified(citations)` |
| `rate_pct`, `effective_date` | every stated value is kept in `field_sources`. If they disagree the field goes into `conflicts` and the shown value is the official one (then the most-reported, then the largest) |

```json
"conflicts": [{"field": "rate_pct", "values": [{"value": 25.0, "ref_id": "fr-2026-123"},
                                               {"value": 10.0, "ref_id": "gdelt-889"}]}]
```

`field_sources` (an optional field added to `Event`, written only by the reducer) records which report stated which value. Without it, a report with no rate merged first would make attribution depend on arrival order.

**Same rank, other records** must be identical, ignoring the `at` timestamp. If they are not, the largest canonical JSON (sorted keys) wins and each other version is listed:

```json
"conflicts": [{"field": "record", "value": {"claim_id": "C-2026-08-03-S04-days_of_cover", "value": 17.0, "...": "..."}}]
```

Review fails any record with `conflicts` (`R-PROV-03`), so a race is never silent.

**`merge_hitl`**: one entry per `event_id`, `resolved` beats `open`, nothing is deleted, output sorted by `(as_of, event_id)`.

**Append logs** (`handoffs`, `route_history`, `token_log`, `node_log`, `errors`) use `operator.add`. Their order follows LangGraph's deterministic task order, and consumers must not depend on the order between parallel writers.

## 4. risk_tools (MCP server `risk_tools`, `src/tools/`)

Every tool is deterministic and returns the same shape:

```json
{"value": 18.8, "formula": "(1,200 + 300) / 80 = 18.8 days",
 "inputs": {"on_hand_units": 1200, "in_transit_units": 300, "daily_usage_units": 80},
 "tool": "days_of_cover", "method_note": ""}
```

All rounding is round-half-up (`formulas.round_half_up`, `Decimal`), never Python's `round()`. Weights, horizon, tiers, the cover cap and delay days come from `config.json`.

| Tool | Value | Example |
| --- | --- | --- |
| `days_of_cover(on_hand_units, in_transit_units, daily_usage_units)` | float days, 1 decimal. Usage ≤ 0 → cap (999.0, note "zero usage, capped"); above the cap → 999.0 (note "above the cap, capped"); negative stock → 0.0 (note "negative inventory"; Risk raises `DATA_CONFLICT`) | `(1,200 + 300) / 80 = 18.8 days` |
| `revenue_at_risk(revenue_dependency_usd, expected_delay_days, days_of_cover, probability)` | int usd = dep / 365 × max(0, delay − cover) × probability | `28,800,000 / 365 × max(0, 10 - 4.0) × 0.8 = $378,740` |
| `risk_score(p_late, event_severity, match_confidence, days_of_cover, single_source)` | int 0-100 = 100 × (0.45·p_late + 0.35·(severity/5)·confidence + 0.20·max(0, 1 − cover/30)), +5 single source, cap 100 | `100 × (0.45 × 0.62 + 0.35 × 4/5 × 0.9 + 0.2 × max(0, 1 - 4.0/30)) = 70, +5 single source = 75` |
| `risk_tier(score)` | tier from `config.tiers` (40 elevated, 60 high, 80 critical) | `75 ≥ 60 and < 80 → high` |
| `what_if_delay(supplier_id, delay_days, as_of)` | int usd: revenue at risk with probability 1.0 and the latest inventory row ≤ `as_of`; `method_note` carries `days_short`, `days_of_cover` and `inventory_date` (for a days-short claim, call `compare(delay_days, days_of_cover)`) | `S04 delayed 21 days, cover (300 + 60) / 90 = 4.0 days (inventory 2026-08-03), 17.0 days short: … = $1,341,370` |
| `compare(a, b)` | numbers: a − b; text (tiers): 0 if equal else 1; note "equal" or "differs" | `18.8 - 18.7 = 0.1` |
| `count_items(label, item_ids)` | count of distinct ids | `count of suppliers at high or critical = 3 (S04, S06, S12)` |

`call_tool(name, **kwargs)` (`src/tools/risk_client.py`) uses one persistent stdio MCP session per process. `RISK_TOOLS_INPROCESS=1` calls `formulas.py` directly; both paths return identical dicts. Every call goes to `risk_client.CALL_LOG`. An unknown tool or a bad argument raises `ToolError`.

**No arithmetic outside the tools.** Risk, Briefing and Q&A never add, subtract, divide or count numbers that reach a brief. Each such number comes from a tool call and gets a provenance record.

## 5. Provenance format (`src/provenance.py`)

```json
{"claim_id": "C-2026-08-03-S04-revenue_at_risk", "value": 378740, "unit": "usd",
 "tool": "revenue_at_risk",
 "inputs": {"revenue_dependency_usd": 28800000, "expected_delay_days": 10, "days_of_cover": 4.0, "probability": 0.8},
 "formula": "28,800,000 / 365 × max(0, 10 - 4.0) × 0.8 = $378,740",
 "sources": [{"kind": "company", "ref_id": "S04", "url": null, "published_at": null, "quote": null, "field": "revenue_dependency_usd"},
             {"kind": "inventory", "ref_id": "S04:2026-08-03", "url": null, "published_at": "2026-08-03", "quote": null, "field": null}],
 "computed_by": "risk", "as_of": "2026-08-03", "at": "2026-11-19T15:02:11+00:00", "revision": 0}
```

- `claim_id = make_claim_id(as_of, subject, metric)`, where subject is a supplier_id, an event_id, `brief` or `qa`.
- `inputs` are the **exact keyword arguments** of `tool`, so Review can re-run `call_tool(tool, **inputs)` and `compare` the result.
- `tool` is a risk_tools name, `model:<version>` (Prediction), `archive`, `direct_input` (a number the user typed, from `direct_input_record`) or `analyst` (a HITL override).
- `record(value, unit, tool_result, sources, computed_by, as_of, revision, *, claim_id)`. `claim_id` is keyword-only (a contract addition, since the record must be keyed). `tool_result` is a risk_tools result or a dict of the same shape.
- `lookup_claim(state, claim_id)` looks in today's provenance first, then `state["previous"]["provenance"]`.
- Units and how `format_value` shows them: `usd` → `$412,000`; `days` → `18.8 days`; `score` → `72`; `prob` → `0.42`; `tier` → `high`; `count` → `3`.

## 6. Claim and event markers

- Number: `[[<shown>|<claim_id>]]`, e.g. `[[$378,740|C-2026-08-03-S04-revenue_at_risk]]`. `<shown>` must equal `format_value(record)` (`R-PROV-04`).
- Event: `"<verbatim quote>" [[E-1a2b3c4d]]`. The quote must be a verbatim substring of one of the event's citation quotes or its title.
- Untagged digits are allowed only in ISO dates, ids (`S04`, `E-…`, `C-…`, `H-…`, run ids), `HS 8542`-style codes and the fixed header. The parsers live in `src/guardrails.py` (Alan).

## 7. LLM calls (`src/llm.py`)

`invoke(prompt_name, variables, *, agent, as_of, schema=None, fast=False, effort=None, max_tokens=None) -> (output | None, usage)`.

- Prompts live in `src/prompts/<name>.md`: header lines `version: vN`, `purpose: ...` and optionally `untrusted: yes` (the system prompt then starts with `UNTRUSTED_PREAMBLE`), followed by `## system` and `## user` sections with `{placeholders}`. Literal JSON braces are left alone, and a missing placeholder raises.
- `effort`, `max_tokens` and the timeout come from `config.llm.*[purpose]`, where purpose = `llm.purpose_by_prompt[prompt_name]`. An unmapped prompt raises.
- `None` output means "use your rules". `usage["fallback_reason"]` says why: `offline`, `ai_off`, `cache_miss`, `refusal`, `max_tokens`, `schema_invalid` or `api_error:<Class>`.
- Never sent: `temperature`, `top_p`, `top_k`, `thinking`, a forced `tool_choice` or an assistant prefill (`tests/test_llm.py` checks every request).
- `RISKRADAR_LLM_CACHE=record|replay` uses `data/llm_cache/<sha256>.json`. The key is model + prompt name + version + schema name + effort + max_tokens + rendered messages. `replay` works without a key and never touches the network.

## 8. How to change a contract

1. **Never rename or remove.** Add an optional field, an optional keyword argument or a new tool instead.
2. Make the change in the owner's file and regenerate the snapshot in the same PR: `UPDATE_CONTRACT_SNAPSHOT=1 pytest tests/test_contract_snapshot.py`. Commit `tests/contract_snapshot.json`.
3. List it under "Contract additions" in the PR description and post it in the team chat.
4. A change to `src/state.py`, `src/provenance.py`, `src/messages.py` or `data/company/config.json` needs Juee's and Ishitha's approval plus a row in the decision log at the bottom of `docs/PRD.md`.
5. If a removal really is unavoidable, the snapshot test will fail with the removed item. Get both approvals, update every caller in the same PR, then regenerate the snapshot.

### Contract additions so far

| Addition | Where | Why |
| --- | --- | --- |
| `Event.field_sources` (optional, reducer-owned) | `src/state.py` | which report stated which `rate_pct`/`effective_date`, so conflict attribution is order-independent |
| keyword-only `claim_id` on `provenance.record` | `src/provenance.py` | the record must carry its key, and the contract signature had no subject/metric |
| `state.SHARED_KEYS` | `src/state.py` | the keys any agent may append to (`hitl`, `handoffs`, `token_log`), kept out of the per-agent output hash |
| `usage` also carries `agent`, `as_of`, `prompt_name` | `src/llm.py` | so callers can pass usage straight to `memory.log_tokens` |
| `RISKRADAR_AI=off` makes `invoke` fall back with `ai_off` | `src/llm.py` | one switch for Alan's rules-only comparison system |
| `RISKRADAR_INVENTORY_CSV` (optional; default `data/synthetic/inventory.csv`) | `src/tools/inventory.py` | lets tests and evals point the tools (and the MCP server process) at a fixture |
| Analyst tier override in a risk send-back: `updates = {"<supplier_id>": {"tier", "event_id", "note"}}` | `src/agents/risk.py` | the shape Alan's `apply_resolution` should send; Risk writes an `analyst` provenance record |
| `untrusted: yes` prompt header | `src/prompts/*.md` | lets `invoke` prepend `UNTRUSTED_PREAMBLE` instead of every caller remembering to |
