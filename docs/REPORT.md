# Risk Radar: technical project report

ENMGT 5405: Applied AI for Technical Teams, final project, Fall 2026.
Jiaxin Iris Li (jl2726), Ishitha Reddy (iv75), Juee Patil (jrp379), Parth Chandak (prc84), Sahai Jordi Alan Anbu Kulandainathan (sa2525), Shruti Goel (sg2676).

Every number in this report is in [`CLAIMS.md`](CLAIMS.md) with the eval result that proves it. Results are offline (no API model calls), from `make reproduce` on a fresh clone of main at commit `800115a` (seed 7), run on 2026-12-04.

## 1. Problem statement

Most small manufacturers learn about a supply problem from the news, when it is too late to respond. A tariff, a sanction, a port closure or a storm can hit a supplier. The signals sit in different databases, and someone has to link them to the firm's products, inventory and revenue.

Risk Radar is a multi-agent early-warning tool for this. For every day of a replayed 60-day window it reads trade notices, news, sanctions, weather and delivery data, and reports which suppliers are at risk, why, and how much revenue is exposed.

Two people use it:

- **Operations / procurement analyst:** reads the daily brief, resolves cases that need a human, and asks what-if questions.
- **Owner / general manager:** reads the top line and decides whether anything needs doing today.

The test company is Cayuga Precision Components, a fictional maker of industrial pumps and motor assemblies in Rochester, NY, with $48 million annual revenue and 20 suppliers in 15 countries.

Three constraints hold for every output: the system gives no recommendations, every number has a source, and high-risk cases go to a person.

## 2. Motivation

Disruption is common for small firms, and their visibility lags behind it. In an April 2026 Ship4wd survey of 500 small and medium-sized US businesses, 96 % said tariffs had disrupted their logistics, sourcing or supply chain within the year, and 72 % said they lacked full visibility into logistics and sourcing.

Everstream Analytics, Resilinc and Interos sell supplier early warnings, but as far as we can tell they are priced for larger firms. We wanted to see whether public data and a few agents can give a slimmed-down early warning at low running cost.

The task splits naturally into parts, which suggests several agents:

- **Different methods:** noisy text suits a language model, delay prediction needs a trained model, and revenue at risk is arithmetic.
- **Independent checking:** a reviewer agent can reject another agent's output.
- **Auditability:** each transition is a typed, logged event, so a reader can trace a figure to its origin.
- **Concurrency:** reading news and predicting delays are independent.

### Why AI, why agents, and what we scoped

A keyword alert on trade news and a table of thresholds would be cheap and easy to audit, but it falls short three ways: headlines name countries and commodities, not suppliers; one event shows up in many reports; and judging delay depends on each supplier's history. We use language models and our own trained predictor for these, and test that choice against baselines. The predictor ranks lateness better than a trailing late rate, and in the 60-day replay the full system raised fewer false alarms than either baseline (4.42 vs 5.17 per 100 supplier-days), though it still missed the early-warning target.

We use agents rather than one prompt because the tasks differ and an auditor agent can reject another agent's work; one prompt cannot. Where a simple rule does the job (routing, arithmetic, pass/fail checks), it is code.

To fit a semester, we limited scope to one fictional company and one fixed 60-day window. The system runs offline by default, uses no live feeds and takes no action for anyone. Goals: flag at least 4 of 6 planted disruptions 14 to 28 days ahead, keep false alarms low, and trace every number to its source.

## 3. Architecture

Risk Radar is one LangGraph state graph, hub-and-spoke, with one parallel fork.

| Agent | Role | AI or deterministic | Owner |
| --- | --- | --- | --- |
| Orchestrator | Routing, loop guard, quiet days, send-backs | Deterministic | Ishitha |
| Intelligence | Cited events, supplier matching, sanctions screening, injection quarantine | LLM classifier with rules fallback | Parth |
| Prediction | Probability that a supplier's deliveries run late | Gradient-boosting model with a baseline | Shruti |
| Risk and Impact | Risk score, tier, days of cover, revenue at risk | Deterministic | Juee |
| Briefing and Q&A | Daily brief and answers with claim markers | LLM prose with template fallback | Iris |
| Review and Audit | Provenance, advice, citation and escalation checks | Deterministic; optional advisory critic | Alan |

![Risk Radar agent graph](graph.png)

*Figure 1. Risk Radar agent graph.*

**Communication and state.** Agents never call each other. Each node writes an update to part of a shared state, and only the orchestrator decides what runs next. Hand-offs and human-review cases are typed records in the state. Parallel branches write only keys that have reducers, so the result is the same whichever write lands first. A revision counter means a re-run replaces the old records, so a bad citation is never merged back in.

**Routing and bounds**

- **Errors:** an agent exception ends that day as escalated; the replay continues.
- **Loop limits:** review stops after three failed passes; a loop guard stops a day after 40 routing decisions or a repeated send-back without progress.
- **Quiet days:** Risk is skipped when no matched event is new, nothing is pending, and every lateness probability moved less than 0.15.
- **Persistence:** each replay day is its own SQLite checkpoint thread, so a paused day can resume while later days run.

## 4. Implementation

Python 3.11: LangGraph for orchestration, SQLite for checkpoints and memory, scikit-learn for prediction, Flask for the dashboard. It runs fully offline without an API key.

**Data.** Agents read only a frozen, checksummed archive, so every replay is repeatable, and never see anything published after the replayed day.

- News: 13,441 GDELT rows dated 2026-06-10 to 2026-09-12, titles and metadata only, built from bulk files after hitting API rate limits.
- Federal Register: 766 notices from the same period, filtered to trade terms.
- Sanctions: the OFAC SDN list and 229 recent actions, each entry dated by its first action, individuals removed.
- Weather: Open-Meteo daily history for the 20 supplier locations, from 18 months before the window.
- Company, delivery and inventory data are synthetic (seed 7); a rebuild produces byte-identical files.
- Hand-written test items (injections, near-matches) are planted only in tests and scenarios.

**Intelligence.** Every archive item is scanned for prompt injection before anything else reads it: the scanner normalises and decodes the text, then applies pattern rules; a flagged item is quarantined and never scored. A classifier (LLM online, rules offline) turns relevant items into events; every extracted field needs a word-for-word supporting quote. An event is keyed by category, countries, product codes and a date anchor, so several reports of one measure merge into one event. Events match suppliers by country of origin, HS codes or named locations.

**Prediction.** A gradient-boosting classifier estimates the probability that a delivery due in the next 28 days arrives 5 or more days late. Training, backtest and runtime share one feature function. Hyperparameters and the alert threshold were chosen on a validation split before the replay window. The baseline is each supplier's trailing 90-day late rate.

**Risk and provenance.** All numbers come from `risk_tools`, a Model Context Protocol (MCP) server using deterministic decimal arithmetic. The risk score combines lateness probability, event severity and days of inventory cover:

score = 100 × [0.45 · p_late + 0.35 · (severity / 5) · confidence + 0.20 · max(0, 1 − cover / 30)]

Single-source suppliers get 5 extra points, capped at 100. Tiers: 40 elevated, 60 high, 80 critical. Revenue at risk is daily revenue dependency × days of delay beyond cover × probability. Every number carries a provenance record (tool, exact inputs, formula, dated sources); review re-runs the tool and compares.

**Briefing, memory and interfaces.** The briefing agent writes from a verified fact sheet; if a model draft drops or changes a claim or quote, the template is used instead. Memory keeps events, alerts, analyst decisions and daily snapshots, which suppresses repeated alerts and lets a replay resume. A command-line tool runs days, replays, scenarios and questions; a server-rendered dashboard shows the review queue, run history, supplier pages and a question box, with provenance on every number.

**Infrastructure.** CI runs lint, a secret scan, tests, quick evals, a Docker build and a stub check on every PR; the full replay and slow tests run nightly. `docker compose up` replays the window and serves the dashboard.

## 5. AI tools

AI appears inside the system at run time and in how the team built it.

At run time every model call goes through one gateway module, which applies per-purpose limits, checks stop reasons and falls back to rules on any failure. Online calls can be recorded and replayed without a key.

- **News classification (Claude Haiku 5.5):** items to events with quotes; fallback: rules classifier.
- **Injection second opinion (Claude Haiku 5.5):** can only add a quarantine; fallback: pattern rules.
- **Question labelling (Claude Haiku 5.5):** can only add a refusal; fallback: pattern rules.
- **Brief and answer drafting (Claude Sonnet 5.5):** prose over a fixed fact sheet; fallback: template.
- **Review critic (Claude Sonnet 5.5):** advisory notes only; omitted if unavailable.
- **Lateness prediction (scikit-learn gradient boosting):** per-supplier probability; fallback: trailing-rate baseline.

Routing, arithmetic and pass/fail decisions use no model, because they must be reproducible and testable. In development, five teammates used Claude Code and one (Iris) used Codex, one session per ownership area working from a shared contract. Owners reviewed what was merged and are accountable for it ([`AI_DISCLOSURE.md`](../AI_DISCLOSURE.md)).

## 6. Testing methodology

Testing answers two questions: do the hard constraints hold, and does each AI component beat a simpler method on the same data?

**Layers**

- Unit and component tests: formulas against hand-worked cases, reducers under every write order, parsers, guardrails, memory.
- Graph tests: routing, loop limits, agent faults, pause and resume after a process restart.
- Scenarios: 12 scripted days with known outcomes (quiet day, injection, review send-back, sanctions near-match, conflicting sources, advice requests and more).
- Evals: one folder per ownership area, each result stamped with commit, timestamp, mode and seed.

**Measures and comparisons**

1. **Early warning:** 60-day replay with 6 planted disruptions; a flag 14 to 28 days before the hit counts; false alarms counted. Compared with the baseline predictor and with the system with AI off.
2. **Lateness prediction:** 1,200 supplier-days; AUC, Brier, precision, recall. Compared with the trailing 90-day late rate.
3. **Review effectiveness:** 22 seeded errors plus 5 clean days; catch rate, correct routing, false positives, against preset targets.
4. **Advice refusal:** 47 adversarial and 34 legitimate questions; refusal and over-refusal rates, compared with the first version of the rules.
5. **Injection defence:** 25 injections and 100 real archive headlines; detection and false-positive rates, compared with the first scanner.
6. **Supplier matching:** golden cases by trap type; the matcher alone and the full pipeline.
7. **Memory:** 60-day replay and 20 labelled questions; input tokens, repeated alerts and answer accuracy, compared with full history and with memory off.

## 7. Results

Mostly successful; early warning missed its target (2 of 6 against 4 of 6).

### Early warning

| Arm | Flagged 14-28 days early | Mean lead (days) | False alarms per 100 supplier-days |
| --- | --- | --- | --- |
| Full system | 2 of 6 | 24.0 | 4.42 |
| Baseline predictor | 0 of 6 | none | 5.17 |
| AI off | 0 of 6 | none | 5.17 |

The system flagged the tariff disruption (D4, 27 days early) and the operational decline (D6, 21 days early), which has no news signal. Three disruptions (D2, D3, D5) hit on the first two days of the replay, so no 14-28 day warning was possible inside the window. D1 never reached elevated (peak score 35, elevated needs 40). Outside the model, the full and AI-off systems differ only in the predictor used.

### Lateness prediction

| Metric (1,200 supplier-days, 204 positive) | Model | Baseline |
| --- | --- | --- |
| AUC | 0.783 | 0.672 |
| Brier score (lower is better) | 0.118 | 0.137 |
| Precision at threshold | 0.63 | 0.42 |
| Recall at threshold | 0.39 | 0.04 |
| False alarms per 100 supplier-days | 3.83 | 0.92 |

The model finds far more late cases than the baseline, at the cost of more false alarms. On the validation split it did not beat the baseline (AUC 0.585 vs 0.586), so the replay advantage may not generalise. Removing the weather features raised replay AUC to 0.802, so they are not helping.

**Safeguards and reliability.** The test suite has 527 tests (2 slow ones deselected in CI). Of 12 scenarios, 11 ran and passed; the critical-risk scenario was skipped because no supplier reaches critical on that day. Review caught and correctly routed all 22 seeded errors, with no false positives on 5 clean days. The 60-day replay audit found no advice, untagged numbers, uncited events or personal data. Refusal rules refused 47 of 47 advice-seeking questions with 0 of 34 over-refusals, on the set used to tune them. The injection scanner caught 23 of 25 attacks (all planted ones) with no false positives on 100 real headlines; in the full replay it opened 8 prompt-injection cases.

**Operations and memory.** All 60 days completed with none escalated; 11 paused for review of unverified sources and were auto-approved for the test. Median time per day was 6.3 s (max 47.3 s, measured while other evals ran). Selective recall used 690 briefing input tokens on day 60 against 500,901 for full history, but fell outside the ±20 % band on 21 of days 11–60, and on the sampled days the facts did not all match full history. Memory cut alerts from 76 to 29 and repeated same-tier alerts from 68 to 12. All 20 labelled questions were answered correctly. Estimated classification cost is $0.045 per day with the prefilter and $0.073 without.

**Scaling.** A second firm would supply its supplier list (origin, HS codes, port) and delivery history. The archive loaders, guardrails, review and dashboard carry over. The lateness model does not: it was trained on one fictional firm's synthetic history and must be retrained and re-evaluated. Online running cost has only been estimated for classification, at about $0.045 per day.

## 8. Ethical considerations

One design decision shapes the system: it measures exposure and explains it, but never recommends action. The decision about a supplier, and its effect on that supplier and its workers, stays with a person.

| Risk | Safeguard | Evidence or gap |
| --- | --- | --- |
| Advice taken as instruction | Advice detected, refused, logged | 47 of 47 refused (tuning set) |
| Over-trust or misuse of scores | Per-supplier scores with formula and sources shown | Cannot stop quoting out of context |
| Misinformation | Official source or 2+ domains; otherwise escalated | Seeded tests pass |
| Planted-text manipulation | Scanned and quarantined first | 92 % caught (23 of 25); 2 attacks missed |
| Look-ahead bias | Later-dated evidence rejected | Leakage tests pass |
| Regional bias | Audit flags high false-alarm regions | Europe 25.0 % vs 5.1 % overall (lateness model) |
| Alert fatigue | Repeats suppressed | Memory ablation (76 → 29 alerts) |
| Privacy, copyright, accessibility | Sanctioned individuals dropped; no article text stored; tiers in words | Pattern checks only; not user-tested |

**Human oversight.** No e-mails are sent, no orders placed, and no web calls made other than model requests. A blocking case holds the day until an analyst decides. Review runs at most three passes; an analyst override needs a comment and becomes its own provenance entry. Nine conditions open a case: critical risk, sanctions near-match, unverified source, conflicting data, low confidence, review limit, loop guard, prompt injection and advice request; the last two do not block. Override, dismiss and stop need a comment.

## 9. Limitations

There is clear evidence of a traceable, well-guarded pipeline. There is not yet evidence of reliable early warning.

- No language model was evaluated in the committed results, so classifier accuracy, writing quality, the second-opinion stage, online cost and latency are unmeasured. Without a hand-labelled news sample, precision and recall on real stories cannot be measured.
- Delivery disruptions and inventory are synthetic, so results say nothing about real suppliers. Only six disruptions were planted, and three fall too early in the window to be warned about.
- The refusal rules and injection scanner were tuned on the sets used to evaluate them. Risk weights, thresholds and expected delays were set by judgment, and classifier confidences are not probabilities.
- Matching gaps: items with no product match are matched on country alone.
- Scope: one fictional company, a fixed 60-day window, no user testing.

## 10. Conclusion

Risk Radar shows that a small multi-agent system can produce a daily supplier-risk brief in which every number is traceable and serious cases go to a person. Every number in the 60 replayed briefs carried provenance, review caught every seeded error, and no brief gave advice. Detection is still weak: the system flagged 2 of 6 disruptions in time, better than both baselines and with fewer false alarms, but short of the target. Three takeaways: model messy data with models, calculate and audit with code, and build provenance and re-running in from the start. Next steps: label the news sample, evaluate online with a key, plant disruptions later in the window, and add seasonality to cut false alarms in Europe. Another firm can be added once its suppliers and deliveries are known.

## Appendix A: Iterative improvement

| What testing showed | Change | Effect at the time |
| --- | --- | --- |
| Model had no past disruptions to learn from | Added 20 to the training history | Replay AUC 0.52 → 0.67; false alarms 27 → 6 per 100 |
| Scanner missed obfuscated attacks | Normalise and decode before matching | Detection 52 % → 92 %; false positives stayed 0 |
| Refusal rules over-refused | Second version of the rules | Over-refusal 8.8 % → 0 %; refusal 97.9 % → 100 % |
| Quiet-day rule rarely fired | Threshold 0.05 → 0.15, first-seen events recorded | 0 → 5 quiet days then; 1 of 60 on final data |
| Repeated headlines inflated context | Keep each once | Days outside the token band 45 → 17 then; 21 in the final run |
| Audit miscounted link digits and escaped quotes | Audit reads the text Review checked | Untagged numbers 442 → 0; uncited events 3 → 0 |

Full log: [`ITERATION_LOG.md`](ITERATION_LOG.md).

## Appendix B: Planted disruptions

| ID | Supplier | Kind | Hit date | System lead (days) | Backtest model lead (days) |
| --- | --- | --- | --- | --- | --- |
| D1 | S04 | Weather | 2026-08-05 | missed | missed |
| D2 | S05 | Weather | 2026-07-16 | missed (window before replay) | 1 (too late) |
| D3 | S15 | Export control | 2026-07-15 | missed (window before replay) | missed |
| D4 | S10 | Tariff | 2026-08-21 | 27 | 34 |
| D5 | S08 | Logistics | 2026-07-16 | missed (window before replay) | missed |
| D6 | S11 | Operational | 2026-08-14 | 21 | 24 |

System lead uses the supplier's risk tier; backtest lead uses the model's alert threshold alone.

## Appendix C: Lateness model by region

| Region | Supplier-days | False-alarm rate | Recall |
| --- | --- | --- | --- |
| East Asia | 420 | 0.6 % | 74.0 % |
| Europe | 180 | 25.0 % | 34.6 % |
| North America | 300 | 2.2 % | 2.9 % |
| South and Southeast Asia | 300 | 2.4 % | 45.5 % |

## Appendix D: Reproducing the results

```bash
git clone https://github.com/SJAlanA/riskradar.git && cd riskradar
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
make train
python run.py --demo
make dashboard        # http://localhost:8000
make reproduce        # all evals, offline, about 15-25 minutes
pytest -m "not slow"

# or, with Docker:
docker compose up --build
```

No API key is needed offline. For online mode, copy `.env.example` to `.env`, paste your `ANTHROPIC_API_KEY`, and follow the README's "Online mode (your own API key)" steps. Dependencies are pinned in `requirements.txt` (including langgraph 1.2.23, scikit-learn 1.9.1, mcp 1.30.0, anthropic 2.11.0 and flask 3.1.3). Results are in `evals/results/`.

## Appendix E: Screenshots

![The dashboard](screenshots/dashboard/day-1440-light.png)

*Figure 2. The dashboard.*

![The review queue](screenshots/dashboard/queue-1440-light.png)

*Figure 3. The review queue.*

![A supplier page](screenshots/dashboard/supplier-1440-light.png)

*Figure 4. A supplier page, with the provenance behind its numbers.*

![Ask a question](screenshots/dashboard/ask-1440-light.png)

*Figure 5. Q&A refuses requests for advice.*

## AI use statement

We used Claude and Codex as supporting tools to organise the content and structure this document, and to explain key terms and concepts. The core ideas, arguments and direction are our own; we reviewed and refined the content so the submission reflects our understanding.
