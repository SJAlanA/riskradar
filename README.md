# Risk Radar

A multi-agent supply-chain and trade risk early-warning system for small manufacturers (Cornell ENMGT 5405 final project).

Six LangGraph agents replay 60 days of real, frozen public data (GDELT news, Federal Register notices, OFAC sanctions and Open-Meteo weather) against a fictional manufacturer, **Cayuga Precision Components** (Rochester, NY), and its 20 suppliers. Each replay day produces a cited risk brief, scores every supplier and updates a dashboard.

Three rules hold everywhere:

- **No advice.** The system measures exposure and explains it. It never tells the analyst what to do, and requests for advice are refused and logged.
- **Every number has a source.** Scores, probabilities and dollar figures come from deterministic tools, and each one links to its formula, inputs and dated sources.
- **High-stakes cases go to a human.** Critical risk, sanctions near-matches, conflicting data and similar cases pause the day until an analyst decides.

## Quick start

Python 3.11. No API key is needed: without one, everything runs offline with deterministic fallbacks.

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # optional: add ANTHROPIC_API_KEY to run online

make train                      # synthetic delivery history + the disruption model (seed 7)
python run.py --demo            # scripted demo, under 3 minutes
make dashboard                  # http://localhost:8000
```

### With Docker (nothing else to install)

Needs Docker Desktop (or Docker Engine with the Compose plugin). From a fresh clone:

```bash
git clone https://github.com/SJAlanA/riskradar.git && cd riskradar
docker compose up --build
```

- **Build** (about 6 minutes the first time, image about 1.1 GB): installs the pinned requirements, generates the synthetic history and trains the model (seed 7) inside the image.
- **`replay` service**: runs all 60 replay days once, offline, and exits with `replay replay: 60 days, 0 escalated` (about 9 minutes on a laptop). Each day logs a line such as `2026-08-14 complete: flagged S11=elevated; ...`. Cases for a human wait in the review queue.
- **`dashboard` service**: open http://localhost:8000 as soon as it starts. Days appear as the replay writes them; refresh to see more.

Run any command from the table below inside the same containers, sharing the replay's results:

```bash
docker compose run --rm replay python run.py --demo                                  # scripted demo, about 15 s
docker compose run --rm replay python run.py --scenario demo/scenarios/scenario_6.json
docker compose run --rm replay python run.py --pending                               # open review cases
docker compose run --rm replay python run.py --qa "What if S04 is delayed 3 weeks?" --as-of 2026-08-20
docker compose run --rm replay python run.py --backtest
```

After `--demo`, the dashboard is already running: go to http://localhost:8000, open the review queue and resolve the case it names.

- **Online mode (optional):** put your key in `.env` (see [Online mode](#online-mode-your-own-api-key) below), then `docker compose up`. Without a key everything stays offline.
- **Stop:** `Ctrl+C`, or `docker compose down`. **Start again from scratch** (clears the replay results and the review queue): `docker compose down -v`.
- Port 8000 busy? Stop whatever uses it, or change the left side of `"8000:8000"` in `docker-compose.yml`.

### Online mode (your own API key)

Everything above runs offline. With an Anthropic API key, the LLM parts run for real instead of their rules fallbacks:
- news classification and the injection second opinion use Claude Haiku 5.5
- brief prose, Q&A answers and the review critic use Claude Sonnet 5.5

Every number still comes from the deterministic tools.

1. **Add the key.** The repo ships `.env.example` with an empty placeholder. Copy it and paste your key after the `=`:
   ```bash
   cp .env.example .env
   # in .env:
   ANTHROPIC_API_KEY=<your key>
   RISKRADAR_OFFLINE=0
   ```
   `.env` is git-ignored and CI rejects it, so the key never gets committed.
2. **Run.** `run.py` and Docker read `.env` on their own:
   ```bash
   python run.py --demo
   python run.py --day 2026-08-03
   python run.py --qa "What if S04 is delayed 3 weeks?" --as-of 2026-08-20
   docker compose up                      # replay and dashboard, online
   ```
   `make` targets force offline mode, so pass `RISKRADAR_OFFLINE=0` (for example `make replay RISKRADAR_OFFLINE=0`). To run every eval online, use `make metrics-online`. It writes results marked `"mode": "online"` over the committed offline ones; don't commit those unless the team agrees.
3. **Check it is really online.** Open `outputs/<run_id>/<day>/audit.json`. In `token_log`, each call should have `"fallback_reason": null` and a non-zero `cost_usd`. `"fallback_reason": "offline"` means the key was not picked up.
4. **Cost.** Without the prefilter, classification would cost about $0.07 a day; the prefilter brings it to about $0.045 (`evals/results/security_prefilter.json`, estimated at listed prices). Briefs and answers add to that. The real per-call cost is in `token_log`, and prices are in `data/company/config.json`.

5. **Optional: record once, replay free.** No API cache is committed: online results come from whoever runs with their own key. To rerun your online results without paying again, record them once and replay them:
   ```bash
   RISKRADAR_LLM_CACHE=record make metrics-online   # real calls, saved to data/llm_cache/
   make reproduce-online                            # same results from the cache, no key or network
   ```

Without a key, any call that would go to a model falls back to rules and records why. Nothing fails.

## Using it

### Command line (`run.py`)

| Command | What it does |
| --- | --- |
| `python run.py --day 2026-08-03` | Run one replay day |
| `python run.py --replay [--from D --to D] [--run-id ID]` | Run the 60-day window; cases for a human wait in the queue |
| `python run.py --replay --resume ID` | Resume an interrupted replay |
| `python run.py --scenario demo/scenarios/scenario_6.json` | Run a scripted scenario and its expected checks |
| `python run.py --qa "What if S04 is delayed 3 weeks?" --as-of D` | Ask a what-if or factual question |
| `python run.py --pending` | List open cases waiting on a human |
| `python run.py --resolve H-1a2b3c4d --decision dismiss --note "..." --by NAME` | Decide a case; the paused day resumes |
| `python run.py --backtest [--predictor model\|baseline]` | Walk-forward backtest summary |
| `python run.py --demo` | Scripted live demo (resets the `demo` run) |

`--hitl-mode` chooses how cases are handled: `queue` (default), `interactive` or `auto-approve`. Exit codes: 0 done, 1 a day ended `escalated` or a resolution was rejected, 2 bad arguments, 3 the archive manifest does not verify.

### Dashboard (`python -m src.dashboard`)

A Flask app on http://localhost:8000, server-rendered and fully offline. It has the review queue (decide a case and the day resumes), run history with each day's brief and route trace, supplier pages with score history, and a question box. Every number opens its provenance inline.

### Human review

A case is raised for any of nine conditions: `CRITICAL_RISK`, `SANCTIONS_MATCH`, `UNVERIFIED_SOURCE`, `DATA_CONFLICT`, `LOW_CONFIDENCE`, `REVIEW_LIMIT`, `LOOP_GUARD`, `PROMPT_INJECTION` and `ADVICE_REQUEST`. Blocking cases pause that day only; the next day still runs. The analyst's decision (approve, dismiss, override, send back or stop, depending on the case) is remembered, so the same case is not raised again for the same evidence.

## How it works

`src/graph.py` builds one LangGraph `StateGraph`. The orchestrator is a deterministic hub: every agent returns to it, and it decides the next step from rules a test can check.

```
orchestrator ─┬─> Intelligence (news, Federal Register, sanctions, weather in parallel) ─┐
              └─> Prediction ────────────────────────────────────────────────────────────┴─> join
join ─> orchestrator ─> Risk & Impact ─> Briefing (or Q&A) ─> Review ─> [human review] ─> finalize
```

| Agent | Does | AI or deterministic | Owner |
| --- | --- | --- | --- |
| Orchestrator | Routing, loop guard, quiet days, send-backs | Deterministic | Ishitha |
| Intelligence | Classifies archive items into cited events, matches them to suppliers, screens sanctions, quarantines prompt injections | LLM classifier with a rules fallback | Parth |
| Prediction | Probability that a supplier's next deliveries are late | Gradient-boosting model, compared with a baseline | Shruti |
| Risk & Impact | Risk score, tier, days of cover and revenue at risk for all 20 suppliers | Deterministic, through the `risk_tools` MCP server | Juee |
| Briefing / Q&A | The daily brief and answers to questions, with claim markers | LLM prose with a template fallback | Iris |
| Review / Audit | Checks provenance, advice language, citations and escalations; sends work back | Deterministic checks | Alan |

Each replay day is its own checkpoint thread (`<run_id>:<as_of>`) in SQLite, so a paused day survives restarts and can be resumed from the CLI or the dashboard. Memory keeps decisions and events across days. Diagram: [`docs/graph.png`](docs/graph.png). Details: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and [`docs/DESIGN.md`](docs/DESIGN.md).

## Data

| Source | Where | Notes |
| --- | --- | --- |
| Company and suppliers | `data/company/` | Fictional. 20 suppliers, one per purchased part |
| News | `data/archive/news/gdelt.jsonl` | GDELT, 2026-06-10 to 2026-09-12 (`scripts/fetch_gdelt_bulk.py`) |
| Federal Register, OFAC, weather | `data/archive/` | Real public data, frozen with checksums in `manifest.json` |
| Planted test items | `data/archive/planted/` | Labelled injections and near-matches; only loaded by scenarios and tests |
| Delivery and inventory history | `data/synthetic/` | Generated (`make data`), deterministic for a seed |

The replay window is 60 days. An agent never sees an item published after the day it is replaying.

## Testing and evaluation

```bash
make test          # offline test suite, as CI runs it
make lint          # ruff check and format
make metrics       # every eval offline -> docs/metrics.md
make reproduce     # fresh clone -> data -> model -> all evals, offline
make metrics-online  # every eval with real Claude calls (needs your key, see Online mode)
```

- **Tests** (`tests/`): unit, graph, HITL resume, security and end-to-end scenario tests. Scenarios live in `demo/scenarios/`; a scenario that needs data not in the checkout (for example picked disruptions) skips with the reason.
- **Evals** (`evals/`): one folder per area. Results are in `evals/results/`, compiled into [`docs/metrics.md`](docs/metrics.md) with each area's discussion in `docs/metrics/`.
- **CI** (`.github/workflows/ci.yml`): lint, secret scan, stub check, tests, quick evals and the Docker build on every PR.

## Configuration

All settings are environment variables, listed with comments in [`.env.example`](.env.example). The ones most often changed:

| Variable | Default | Meaning |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | empty | Empty runs offline |
| `RISKRADAR_OFFLINE` | `0` | `1` forces offline even with a key |
| `RISKRADAR_PREDICTOR` | `model` | `model` or `baseline` |
| `RISKRADAR_AI` | `on` | `off` is the rules-only system |
| `RISKRADAR_LLM_CACHE` | `off` | `record` saves online calls to `data/llm_cache/`; `replay` serves them later without a key |
| `CHECKPOINT_DB`, `MEMORY_DB` | `data/state/*.sqlite` | Where paused days and memory are stored |

## Repository layout

```
src/
  agents/      one module per agent (orchestrator, intelligence, prediction, risk, review, briefing, qa)
  tools/       risk_tools MCP server and client (deterministic calculations)
  intel/       prefilter, classifier, event keys, supplier matcher, sanctions screening
  ml/          features, training, baseline, backtest
  data/        frozen-archive loader
  brief/       brief rendering (markdown to HTML with provenance)
  dashboard/   Flask dashboard
  graph.py     the LangGraph graph, human review and finalize
data/          company/, archive/, synthetic/, scenarios/
models/        trained model and model card
tests/         tests (golden/ holds labelled cases)
evals/         evaluations and their results
demo/          scenarios and eval-case walkthroughs
scripts/       archive fetch scripts, disruption picker, secret scanner
docs/          architecture, design, ethics, test plan, metrics, per-area notes
run.py         command line
```

## Documentation

| Document | Contents |
| --- | --- |
| [`docs/PRD.md`](docs/PRD.md) | Problem, users and requirements |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Graph, components and routing rules |
| [`docs/IMPLEMENTATION_NOTES.md`](docs/IMPLEMENTATION_NOTES.md) | Design decisions and known failure cases |
| [`docs/DESIGN.md`](docs/DESIGN.md) | State, messages and reducers |
| [`docs/ETHICS.md`](docs/ETHICS.md) | Risks, safeguards and the tests behind them |
| [`docs/TEST_PLAN.md`](docs/TEST_PLAN.md) | Test methodology and results |
| [`docs/metrics.md`](docs/metrics.md) | Compiled evaluation results |
| [`docs/CLAIMS.md`](docs/CLAIMS.md) | Every claim, its measured value and the file that proves it |
| [`docs/ITERATION_LOG.md`](docs/ITERATION_LOG.md) | Every test-driven change, before → after |
| [`docs/REPORT.md`](docs/REPORT.md) | Report outline with an owner per section |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Branches, commits, ownership and PR rules |
| [`AI_DISCLOSURE.md`](AI_DISCLOSURE.md) | How AI was used to build the project |

## Team

| Member | Agent | Focus area |
| --- | --- | --- |
| Ishitha | Orchestrator | Task division and management |
| Parth | Intelligence | Security |
| Shruti | Prediction | MLOps and DevOps |
| Juee | Risk & Impact | Inter-agent communication |
| Alan | Review / Audit | Guardrails and ethics |
| Iris | Briefing & Q&A | Agent memory |

Ownership of every path is in `.github/CODEOWNERS`.

## AI accreditation

Code in this repository was written with AI assistance (Claude). Commits containing AI-written code end with `AI-assisted: Claude`. The team reviewed and is responsible for all content. See [`AI_DISCLOSURE.md`](AI_DISCLOSURE.md).
