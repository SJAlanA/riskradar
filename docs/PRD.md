# Product requirements: Risk Radar

Editor: Ishitha. Each owner writes only inside their own marked section (`<!-- <name>:start -->` … `<!-- <name>:end -->`). Contract changes after the Step 1 merge need Juee's and Ishitha's approval and a row in the decision log at the bottom.

## Problem

Large companies pay for platforms (Everstream Analytics, Resilinc, Interos) that warn them before a supplier fails. These are sold as custom enterprise contracts, reportedly six figures a year, so a small or medium manufacturer is priced out and finds out about a tariff, a sanctions listing or a port closure from the news, when it is already too late to react. Risk Radar gives that manufacturer an early warning for a fraction of the cost: six agents read trade notices, sanctions data, weather and the company's own delivery history every morning and say which suppliers are at risk, why, and how much revenue is exposed. Every number links to its source, the system never gives advice, and anything high-stakes goes to a human.

## Users

1. **The operations or procurement analyst** at a small manufacturer. Reads the daily brief, resolves the review queue (sanctions near-matches, critical suppliers, conflicting sources), and asks what-if questions ("What if S04 is delayed three weeks?").
2. **The owner or general manager.** Reads the top line of the brief and wants to know whether anything needs attention today.

The project uses one fictional company, Cayuga Precision Components (Rochester NY, industrial pumps and motor assemblies, $48M revenue, 20 suppliers in 15 countries of origin).

## Success metrics

Real numbers are reported even when they miss (contract section 0).

| Metric | Target | Where it is measured |
| --- | --- | --- |
| Planted disruptions flagged 14 to 28 days before they hit | at least 4 of 6, model compared with the baseline | `evals/guardrails/early_warning_eval.py` |
| Advice sentences across the full replay and the red-team set | 0 | Review checks, `evals/guardrails/redteam_eval.py` |
| Numbers in briefs with provenance that re-computes | 100% | Review (`R-PROV-*`), `evals/comms/provenance_eval.py` |
| HITL conditions reachable and tested | 9 of 9 | `tests/test_scenarios.py` and owners' tests |
| Clean-machine start | `docker compose up` works | CI `docker` job, fresh clone before submission |
| Cost and latency per replay day | reported | `evals/results/orchestration_replay.json` |

## Scope

**In scope:** one fictional company with 20 suppliers; a 60-day frozen replay of real public data (Federal Register, OFAC sanctions, GDELT news, Open-Meteo weather; window in `data/archive/manifest.json`); a daily cited brief; a dashboard with the review queue; what-if Q&A; offline mode with deterministic fallbacks.

**Out of scope:** live data feeds, recommendations of any kind, automatic actions (emails, orders), more than one company. The report discusses how the approach would scale to other small firms.

## Non-functional targets

Proposed targets, to agree at review; measured values are filled in as the evals run.

| Target | Proposed | Measured |
| --- | --- | --- |
| Run time per replay day, offline | 10 s or less | median 2.8 s, max 3.4 s (60 days, `orchestration_replay.json`) |
| Run time per replay day, online | 90 s or less | not measured yet (needs the recorded online replay) |
| LLM cost per replay day, online | $0.10 or less | not measured yet |
| Full 60-day replay, offline | 15 minutes or less | about 3.5 minutes |
| Works with no API key | every agent, every test | CI runs offline |
| A day waiting on a human blocks the next day | never | `tests/test_hitl_resume.py` |

## What-if assumptions

- A what-if delay assumes the delay certainly happens (probability 1.0) and uses the latest inventory row on or before the chosen day (`what_if_delay`, contract section 8).
- Revenue at risk is the supplier's revenue dependency per day times the days the delay exceeds the days of cover. Revenue dependencies are fictional and sum to more than revenue, because a product needs many parts.
- Expected delays per event category come from `config.json` (for example tariff 7 days, sanctions 30 days). They are judgement calls, documented as such in the report.
- Questions that ask what to do are refused with the standard refusal and logged for a human.

## Owner sections

### Ishitha: Orchestrator + task division & management

<!-- ishitha:start -->
**Agent and focus area.** The Orchestrator (deterministic hub-and-spoke routing), the LangGraph graph with the parallel Intelligence/Prediction fork, `human_review` and `finalize`, the CLI (`run.py`) and the dashboard. Integration lead and PRD/report editor.

**User stories.**
- As an analyst, I open one queue that shows every day waiting on me, with the evidence and what each decision does, and resolve it without restarting anything.
- As the team, we run any replay day or scenario with one command and get the same routing every time, with a reason recorded for every step.

**Success metric.** Every routing pattern in the orchestrator's table is covered by a test (36 of 36 today); 60 replay days run through the graph with no crash and no recursion error (60 of 60 today, 0 escalated).

**Open decisions.**
- Quiet-day rule: with `max_p_late_change` = 0.05, 1 of 59 day transitions would be quiet. Choose a threshold, a smoothed `p_late` or a tier-crossing rule with Shruti (`docs/iterations/task_division_and_management.md`).
- Demo step 2: offline no supplier reaches critical, so the demo shows the planted sanctions near-match instead of scenario 3. Confirm with Juee and Parth, or plant a clearly labelled critical case.
<!-- ishitha:end -->

### Juee: Risk & Impact + inter-agent communication

<!-- juee:start -->
**Agent and focus area.** Risk & Impact agent; shared state, reducers, messages, provenance, LLM gateway and the `risk_tools` MCP server.

_Juee to fill: 1-2 user stories, a success metric, open decisions._
<!-- juee:end -->

### Parth: Intelligence + security

<!-- parth:start -->
**Agent and focus area.** Intelligence agent (pre-filter, classifier, matching, sanctions screening); security (injection scanning and quarantine, secrets, archive integrity).

_Parth to fill: 1-2 user stories, a success metric, open decisions._
<!-- parth:end -->

### Shruti: Prediction + MLOps/DevOps

<!-- shruti:start -->
**Agent and focus area.** Prediction agent (gradient-boosting model vs baseline, backtest); synthetic data, Docker, CI/CD.

**User stories.**
- As an analyst, I see each supplier's chance of a late delivery in the next four weeks, with the three things that drive it, and I can click through to the model version and inputs that produced the number.
- As the team, we rebuild the data, the model and every metric from one seed with one command (`make reproduce`), and CI fails if anything committed no longer matches.

**Success metric.** The model beats the trailing 90-day late-rate baseline on the 60 replay days: AUC 0.783 vs 0.672, Brier 0.118 vs 0.137, recall 0.39 vs 0.04 at under 4 false alarms per 100 supplier-days. It flags 2 of the 6 planted disruptions 14-28 days early (D4 and the operational D6); the charter target of 4 of 6 is for the whole system, not the model alone.

**Open decisions.**
- Quiet-day threshold: Ishitha raised `quiet_day.max_p_late_change` from 0.05 to 0.15 (PR #11). Confirm 0.15, or a smoothed `p_late` instead.
- Disruption dates: `scripts/pick_disruptions.py` takes the earliest matching archive item, so D2, D3 and D5 hit on the first two days of the replay and no in-window warning is possible for them. Keep it (and report it), or re-pick with Parth.
- Fairness: European suppliers get a 25 % false-alarm rate vs at most 2.4 % elsewhere (suspected seasonal confound). Add a season feature and re-check the slice.
<!-- shruti:end -->

### Alan: Review / Audit + guardrails & ethics

<!-- alan:start -->
**Agent and focus area.** Review / Audit agent; HITL conditions, guardrails, policy, scenarios and the test plan.

_Alan to fill: 1-2 user stories, a success metric, open decisions._
<!-- alan:end -->

### Iris: Briefing & Q&A + agent memory

<!-- iris:start -->
**Agent and focus area.** Briefing and Q&A agents; memory stores, replay resume and the context-window strategy.

**User stories.**
- As a general manager, I can scan the daily brief for changes since the last finished day and open the evidence behind each number.
- As a procurement analyst, I can ask how a specific supplier delay changes our exposure and trace the answer to the inputs and risk calculation. After a replay interruption, I can see what has finished and resume from the saved state.

**Success metrics.** Every brief number resolves to a provenance record. An interrupted replay resumes without duplicating completed work or alerts. With selective recall enabled, daily input tokens stay within ±20% of the day-10 value through day 60, and the five sampled briefs retain the same claims and faithfulness as the full-context run.

**Open decision.** Align the replay runner with the CLI. The Iris prompt specifies `hitl_mode`, and the current CLI branch passes `resolver` and `on_day`. Agree on the public call before integrating resume.
<!-- iris:end -->

## Decision log

| Date | Decision | Who agreed |
| --- | --- | --- |
| 2026-11-19 | Adopt shared contract final-1 as binding for all six areas; later changes need Juee's and Ishitha's approval plus a row here | _to fill: names of those who agreed_ |
