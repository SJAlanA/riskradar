# Risk Radar

A multi-agent supply-chain and trade risk early-warning system for small manufacturers (Cornell ENMGT 5405 final project).

Six LangGraph agents replay 60 days of real, frozen trade news, Federal Register notices, OFAC sanctions data and Open-Meteo weather against a fictional manufacturer with 20 suppliers. Each replay day produces a cited risk brief and updates a dashboard. **The system never gives advice, every number links to its source, and anything high-stakes goes to a human.**

> Status: repository skeleton. Code lands through each owner's PR; see the team's shared contract.

## Team

| Member | Agent | Focus area | Branch |
| --- | --- | --- | --- |
| Ishitha | Orchestrator | Task division & management | `orchestration/graph-and-dashboard` |
| Parth | Intelligence | Security | `security/archive-and-intel` |
| Shruti | Prediction | MLOps / DevOps | `devops/prediction-and-infra` |
| Juee | Risk & Impact | Inter-agent communication | `comms/state-and-risk-tools` |
| Alan | Review / Audit | Guardrails & ethics | `guardrails/review-and-hitl` |
| Iris | Briefing & Q&A | Agent memory | `memory/briefing-and-memory` |

## Layout

```
src/
  agents/      one module per agent (orchestrator, intelligence, prediction, risk, review, briefing, qa)
  tools/       risk_tools MCP server + client (deterministic calculations)
  intel/       prefilter, classifier, supplier matcher, sanctions screening
  ml/          features, training, baseline, backtest
  data/        frozen-archive loader
  brief/       brief rendering (markdown -> HTML with provenance)
  dashboard/   Flask dashboard (HITL queue, run history, supplier views)
data/
  company/     fictional company profile, 20 suppliers, config
  archive/     frozen public data snapshot (news, Federal Register, OFAC, weather)
  synthetic/   generated deliveries and inventory
  scenarios/   the six planted disruptions
models/        trained model + model card
tests/         unit, scenario and evaluation tests (golden/ holds labelled cases)
demo/scenarios/  scripted replay-day scenarios
scripts/       archive fetch scripts, secret scanner
docs/          notes/ (design notes per area), metrics/ (results per area)
```

## Setup (will be finalized at integration)

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # API key optional; empty = offline mode
pytest
docker compose up             # replay + dashboard at http://localhost:8000
```

## AI accreditation

Code in this repository was written with AI assistance (Claude). Commits containing AI-written code end with `AI-assisted: Claude`. The team reviewed and is responsible for all content.
