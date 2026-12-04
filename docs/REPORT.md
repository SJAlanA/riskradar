# Risk Radar: technical report

Outline for the 6-10 page report (assignment brief, deliverable B). Ishitha edits the whole report; each owner writes their section from `docs/notes/<area>.md`, about one page each. Every number quoted here must appear in [`CLAIMS.md`](CLAIMS.md) with the test or eval result that proves it; a claim that is not there does not go in.

| Section | Rubric category (points) | Owner | Sources |
| --- | --- | --- | --- |
| 1. Problem and why AI | 1 Problem definition and AI justification (15) | Ishitha | `docs/PRD.md`, charter, `docs/CLAIMS.md` AI vs non-AI rows |
| 2. Design and architecture | 2 Design and technical reasoning (20) | Ishitha, Juee | `docs/ARCHITECTURE.md`, `docs/DESIGN.md`, `docs/graph.png`, `docs/IMPLEMENTATION_NOTES.md` |
| 3. Implementation, by agent | 3 Implementation and integration (35) | each owner | `docs/notes/<area>.md` |
| 4. Testing, evaluation and iteration | 4 Testing and iteration (25) | Alan, each owner | `docs/TEST_PLAN.md`, `docs/metrics.md`, `docs/ITERATION_LOG.md` |
| 5. Responsible AI | 5 Responsible AI and ethics (15) | Alan | `docs/ETHICS.md`, `data/policy.md`, bias slices |
| 6. Reproducibility | 6 Documentation and reproducibility (10) | Shruti | `README.md`, `make reproduce`, Docker, `AI_DISCLOSURE.md` |
| 7. Does this scale to other small firms? | charter | Ishitha, all | below |
| 8. Limitations | 4 Critical analysis | Ishitha, all | `docs/IMPLEMENTATION_NOTES.md` "Known failure cases" |
| 9. Conclusion | 7 Presentation | Ishitha | |

## 1. Problem and why AI

Small manufacturers cannot afford a risk team to watch trade notices, sanctions, weather and supplier performance. Who the user is (a procurement analyst at a 20-supplier firm), the constraint (decision support only, no advice) and the target (flag at least 4 of 6 planted disruptions 2-4 weeks early). Why AI: the AI vs non-AI comparison for each component, including where AI did not help.

## 2. Design and architecture

Hub-and-spoke LangGraph with one parallel fork (Intelligence and Prediction); deterministic routing; reducers instead of locks; numbers only from the `risk_tools` MCP server; human review as a paused checkpoint thread. Include `docs/graph.png`.

## 3. Implementation, by agent

One subsection per owner: Orchestrator (Ishitha), Intelligence and security (Parth), Prediction and MLOps (Shruti), Risk & Impact and inter-agent communication (Juee), Review and guardrails (Alan), Briefing, Q&A and memory (Iris).

## 4. Testing, evaluation and iteration

Test methodology (unit, scenario, end-to-end replay, early-warning backtest), measures (AUC, Brier, precision/recall, false alarms per 100 supplier-days, task success, latency, cost), results tables from `docs/metrics.md`, and the iterations in `docs/ITERATION_LOG.md` with before → after numbers.

## 5. Responsible AI

Bias (the Europe false-alarm slice, news-coverage skew), privacy (no personal data, SDN individuals dropped), transparency (provenance on every number), misinformation (single-source rule, quarantine), over-trust and alert fatigue (caveat header, memory suppression), misuse (no advice; refusals logged).

## 6. Reproducibility

Pinned requirements, one seed, `make reproduce` from a fresh clone offline, `docker compose up`, CI jobs, and the AI tools disclosure.

## 7. Does this scale to other small firms?

What a second firm would need to supply (supplier list with origin, HS codes, port; delivery history), what transfers unchanged (archive loaders, guardrails, review, dashboard), what does not (a model trained on one firm's synthetic history), and the running cost per day online.

## 8. Limitations

From the `*_failures.json` files: missed disruptions and why, false alarms by region, missed injections, Q&A and classifier gaps, and the evidence that is thin (one fictional company, six disruptions, synthetic delivery history).

## 9. Conclusion
