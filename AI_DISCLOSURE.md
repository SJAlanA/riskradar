# AI disclosure

Compiled from every owner's `docs/notes/<area>.md` "AI tools used" section. Assignment brief, section 8: document the AI tools used and what worked and what did not.

## 1. AI used to build the project

Five teammates used **Claude Code** (Anthropic) and one (Iris) used **Codex** (OpenAI) as a coding partner, one session per area, each working from the same shared contract and the owner's task brief. Commits that contain AI-written code end with the line `AI-assisted: Claude`; each owner reviewed, ran and is accountable for what was merged. The charter's wording was edited with Claude Sonnet 5.5 for clarity only (see the charter's AI use statement).

| Area (owner) | What Claude wrote | What the owner changed or decided | What worked / what didn't |
| --- | --- | --- | --- |
| Inter-agent communication, Risk & Impact (Juee) | First drafts of all code, tests and docs in the area | Steered every step; kept the risk tools deterministic so no model computes a number; published the state schema, tool contracts and provenance format in week 1 and reviewed later changes; chose order-independent reducers and traced the bug they exposed; reverted the lint autofix the parity test caught | Order-independent reducers exposed a conflict-attribution bug early; an over-broad lint autofix changed wire behaviour before the parity test caught it |
| Security, Intelligence (Parth) | First draft of the security module, archive loader, fetch scripts, intel package, agent, prompts, tests, evals, docs; proposed quarantine-not-drop, the effective-date sibling rule, the US-importer rule | Ran the planted items through the pipeline early, which found two real bugs (security iterations 3 and 4); built the frozen-archive loader, its checksum manifest and the labelled planted items | Planted items found two real bugs; the fetch scripts could not reach the live APIs from Claude's environment, so the archive was fetched outside it; the OFAC recent-actions parser is heuristic |
| MLOps/DevOps, Prediction (Shruti) | First drafts of the synthetic generator, features, training, baseline, backtest, Prediction agent, leakage and synthetic tests, CI/CD workflows, Dockerfile, compose file, Makefile, model card and notes; later the Docker instructions in the README, the eval-harness fixes (parallel `make reproduce`, replay-audit and scenario isolation) and the integration docs (claims, iteration log, implementation notes, report outline) | Steered every step and reviewed each change; diagnosed the inverted validation AUC with Claude; kept the original fictional company and stopped a switch that had begun rewriting more than 40 files across every area; kept the disruption picker unchanged and reported its early dates instead of re-picking them; decided that online results come from each runner's own API key, not a committed cache; dropped unfilled placeholders rather than back-fill them | Leakage tests and a fresh-clone `make reproduce` caught real problems. Random placement of past disruptions, a leakage-test assertion that tested nothing, wrong lint-rule guesses, a CI step name that broke the YAML and reformatting of teammates' files had to be fixed or reverted; ad-hoc runs that shared one memory database gave contaminated numbers (2 of 11 scenarios instead of 11 of 11) until each eval was isolated |
| Guardrails & ethics, Review (Alan) | First drafts of guardrails, HITL, the Review agent, prompts, tests, golden data, scenarios, the evaluation harness, policy, test plan, ethics and docs | All design choices, analysis and manual testing of the code are mine; I also managed the project's version control on GitHub. This includes keeping pass/fail deterministic and the LLM critic advisory only; writing the red-team set before tuning; driving the over-refusal iteration (8.8 % to 0 %); fetching the GDELT news archive from the raw GKG files (PR #18); and fixing the eval harness so one eval's settings no longer leak into the next | Writing the red-team set before tuning gave an honest baseline; mutating a real passing day for seeded errors exposed a wrong mutation (SE-15); 14 golden news cases are synthetic; labels must be done by people |
| Agent memory, Briefing & Q&A (Iris) | **Codex** (not Claude Code): implementation, prompts, tests, evaluation and the notes for memory, Briefing and Q&A | Kept memory per run id so demo, eval and analyst runs never share decisions; a model draft that drops or changes verified text is replaced by the template | The scenario regression exposed the difference between an audit observation and an event safe to recall later; model drafting quality needs a key or the recorded cache |
| Task division, Orchestrator (Ishitha) | First drafts of the graph (src/graph.py), the Orchestrator agent and its routing rules, run.py (CLI and --demo), the dashboard and its design notes, the routing, graph, HITL-resume, loop-guard, error, CLI and dashboard tests, the orchestration eval, stubs for other areas, the PRD, the ideation record and the area's docs | Worked on branches with PRs and approved each phase and push; reviewed the dashboard screenshots before its PR; chose the quiet-day threshold of 0.15 (0 of 60 replay days quiet at 0.05, 5 of 60 at 0.15), pending approval from Shruti and Juee; found the loop-guard versus REVIEW_LIMIT conflict by tracing scenario 5b by hand; pinned the real inventory in my eval after another eval broke CI | Routing-table tests caught a floating-point boundary bug (0.25 - 0.20 < 0.05); running the graph found a SQLite checkpointer deadlock; the quiet-day rule never fired until both the threshold and the memory stub's event registry were fixed; one iteration-log draft claimed a failure that was only foreseen in design and had to be corrected |

## 2. AI used at run time

All model calls go through `src/llm.py` (the only module that imports the `anthropic` SDK). Every agent works offline with deterministic rules when there is no key; the committed results are offline, and online results come from running with your own key (README, "Online mode"). `RISKRADAR_LLM_CACHE=record` then `replay` lets one online run be replayed later without new calls.

| Model | Default id (env var) | Used for |
| --- | --- | --- |
| Claude Sonnet 5.5 | `claude-sonnet-5-5` (`RISKRADAR_MODEL`) | brief prose, Q&A answers, the review critic |
| Claude Haiku 5.5 | `claude-haiku-5-5` (`RISKRADAR_FAST_MODEL`) | news classification, injection second opinion, question classification |

Prices used for cost reporting are in `data/company/config.json` (`llm_prices_per_mtok`, as listed on 2026-11-03).

| Prompt file | Version | Owner | Purpose | Can it change a decision? |
| --- | --- | --- | --- | --- |
| `src/prompts/intel_classifier.md` | v1 | Parth | classify an archive item into an event with verbatim quotes | fields are validated against quotes; falls back to rules |
| `src/prompts/intel_injection_check.md` | v1 | Parth | second opinion on prompt injection | can only add a quarantine |
| `src/prompts/review_question_classifier.md` | v1 | Alan | label a Q&A question | can only add a refusal |
| `src/prompts/review_critic.md` | v1 | Alan | advisory second read of a brief or answer | no: advisory notes only |
| `src/prompts/briefing_writer.md` | v1 | Iris | organise verified supplier facts into the daily brief | no: a draft that drops or alters a verified fact is replaced by the template |
| `src/prompts/qa_parse.md` | v1 | Iris | extract a supplier id and a literal delay from a what-if question | no: the exposure comes from `risk_tools`; the delay is a separate traceable input |
| `src/prompts/qa_answer.md` | v1 | Iris | phrase a grounded answer about supplier exposure | no: numbers come from claim markers; advice is refused by the rules first |

Non-AI components that make every number: the deterministic `risk_tools` MCP server (`src/tools/`) and a scikit-learn gradient-boosting model with a trailing-rate baseline (`src/ml/`, `models/MODEL_CARD.md`).

## 3. Data sources

Real public data, frozen in `data/archive/` (metadata only, see `data/archive/README.md`): US Federal Register, OFAC SDN list and recent actions, Open-Meteo historical weather and GDELT news (2026-06-10 to 2026-09-12, from the raw GKG files). Company, suppliers and delivery history are fictional (`data/company/`, `data/synthetic/`). Planted test items are synthetic and labelled `"planted": true`.
