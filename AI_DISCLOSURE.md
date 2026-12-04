# AI disclosure

Compiled by Alan (Step 5; this version is a working draft and is completed from every owner's `docs/notes/<area>.md` "AI tools used" section before submission). Assignment brief, section 8: document the AI tools used and what worked and what did not.

## 1. AI used to build the project

Every teammate used **Claude Code** (Anthropic) as a coding partner, one session per area, each working from the same shared contract and the owner's task brief. Commits that contain AI-written code end with the line `AI-assisted: Claude`; each owner reviewed, ran and is accountable for what was merged. The charter's wording was edited with Claude Sonnet 5.5 for clarity only (see the charter's AI use statement).

| Area (owner) | What Claude wrote | What the owner changed or decided | What worked / what didn't |
| --- | --- | --- | --- |
| Inter-agent communication, Risk & Impact (Juee) | First drafts of all code, tests and docs in the area | _from Juee's notes: to be completed_ | Order-independent reducers exposed a conflict-attribution bug early; an over-broad lint autofix changed wire behaviour before the parity test caught it |
| Security, Intelligence (Parth) | First draft of the security module, archive loader, fetch scripts, intel package, agent, prompts, tests, evals, docs; proposed quarantine-not-drop, the effective-date sibling rule, the US-importer rule | _from Parth's notes: to be completed_ | Planted items found two real bugs; the fetch scripts could not reach the live APIs from Claude's environment |
| MLOps/DevOps, Prediction (Shruti) | First drafts of the generator, features, training, backtest, agent, tests, CI/Docker and notes | Steered every step; diagnosed the inverted validation AUC with Claude | Random placement of past disruptions and a wrong leakage-test assertion had to be fixed |
| Guardrails & ethics, Review (Alan) | First drafts of guardrails, HITL, the Review agent, prompts, tests, golden data, scenarios, the evaluation harness, policy, test plan, ethics and docs | All design choices, analysis and manual testing of the code are mine; I also managed the project's version control on GitHub | Writing the red-team set before tuning gave an honest baseline; 14 golden news cases are synthetic until the news archive lands; labels must be done by people |
| Agent memory, Briefing & Q&A (Iris) | _pending_ | | |
| Task division, Orchestrator (Ishitha) | First drafts of the graph (src/graph.py), the Orchestrator agent and its routing rules, run.py (CLI and --demo), the dashboard and its design notes, the routing, graph, HITL-resume, loop-guard, error, CLI and dashboard tests, the orchestration eval, stubs for other areas, the PRD, the ideation record and the area's docs | Worked on branches with PRs and approved each phase and push; reviewed the dashboard screenshots before its PR; chose the quiet-day threshold of 0.15 (0 of 60 replay days quiet at 0.05, 5 of 60 at 0.15), pending approval from Shruti and Juee; found the loop-guard versus REVIEW_LIMIT conflict by tracing scenario 5b by hand; pinned the real inventory in my eval after another eval broke CI | Routing-table tests caught a floating-point boundary bug (0.25 - 0.20 < 0.05); running the graph found a SQLite checkpointer deadlock; the quiet-day rule never fired until both the threshold and the memory stub's event registry were fixed; one iteration-log draft claimed a failure that was only foreseen in design and had to be corrected |

## 2. AI used at run time

All model calls go through `src/llm.py` (the only module that imports the `anthropic` SDK). Every agent works offline with deterministic rules when there is no key; online results are reproducible from the recorded cache (`RISKRADAR_LLM_CACHE=replay`).

| Model | Default id (env var) | Used for |
| --- | --- | --- |
| Claude Sonnet 5.5 | `claude-sonnet-5-5` (`RISKRADAR_MODEL`) | brief prose, Q&A parsing and answers, the review critic |
| Claude Haiku 5.5 | `claude-haiku-5-5` (`RISKRADAR_FAST_MODEL`) | news classification, injection second opinion, question classification |

Prices used for cost reporting are in `data/company/config.json` (`llm_prices_per_mtok`, as listed on 2026-11-03).

All seven prompts in `src/prompts/` are loaded by name by `src/llm.py`. Each runs on Claude only when a key is set (or the recorded cache is replayed), and each has a deterministic fallback, so no decision depends on a model being available.

| Prompt file | Version | Owner | Runs on | Purpose | Can it change a decision? | How the prompt was written |
| --- | --- | --- | --- | --- | --- | --- |
| `src/prompts/intel_classifier.md` | v1 | Parth | Haiku 5.5 | classify an archive item into an event with verbatim quotes | fields are validated against quotes; falls back to rules | drafted with Claude Code; reviewed by Parth (commit `b512ba8`, `AI-assisted: Claude`) |
| `src/prompts/intel_injection_check.md` | v1 | Parth | Haiku 5.5 | second opinion on prompt injection | can only add a quarantine | drafted with Claude Code; reviewed by Parth (commit `b512ba8`, `AI-assisted: Claude`) |
| `src/prompts/review_question_classifier.md` | v1 | Alan | Haiku 5.5 | label a Q&A question as what-if, factual, advice or out of scope | can only add a refusal | drafted with Claude Code; reviewed by Alan (commit `b3f3864`, `AI-assisted: Claude`) |
| `src/prompts/review_critic.md` | v1 | Alan | Sonnet 5.5 | advisory second read of a brief or answer | no: advisory notes only | drafted with Claude Code; reviewed by Alan (commit `93a42bf`, `AI-assisted: Claude`) |
| `src/prompts/briefing_writer.md` | v1 | Iris | Sonnet 5.5 | arrange the verified fact sheet into the daily brief | no: the draft is used only if every fact line, number marker and quote matches the verified template; otherwise the template is published | _Iris to confirm_ (commit `c3f6718` has no `AI-assisted` line) |
| `src/prompts/qa_parse.md` | v1 | Iris | Sonnet 5.5 | pull one supplier and one delay out of a what-if question | no: used only if it agrees with the rule-based parse of the same question | _Iris to confirm_ (commit `c3f6718`) |
| `src/prompts/qa_answer.md` | v1 | Iris | Sonnet 5.5 | lay out an answer from the verified sentences only | no: same post-check as the brief; otherwise the verified sentences are shown as they are | _Iris to confirm_ (commit `c3f6718`) |

Non-AI components that make every number: the deterministic `risk_tools` MCP server (`src/tools/`) and a scikit-learn gradient-boosting model with a trailing-rate baseline (`src/ml/`, `models/MODEL_CARD.md`).

## 3. Data sources

Real public data, frozen in `data/archive/` (metadata only, see `data/archive/README.md`): US Federal Register, OFAC SDN list and recent actions, Open-Meteo historical weather, GDELT news (to be fetched). Company, suppliers and delivery history are fictional (`data/company/`, `data/synthetic/`). Planted test items are synthetic and labelled `"planted": true`.
