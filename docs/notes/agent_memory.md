# Agent memory and Briefing & Q&A

## Design and trade-offs

The operations analyst needs to see how supplier risk changed since the last finished brief and recover from a stopped replay. SQLite holds the event registry, alert history, analyst decisions, day snapshots and replay window. Each store uses the run ID so that a demo, evaluation and analyst replay cannot accidentally share decisions. Event observations preserve their observation dates and citation trails. Looking up an older date rewinds the available evidence, and pulling an event from memory does not extend its expiry. Quarantined observations stay in the registry for audit and are excluded from Intelligence recall.

Alert history tracks alerts eligible for publication rather than every risk assessment. An unchanged tier can alert again after the configured window. An increase alerts immediately. A carried-forward or withheld result cannot suppress a later alert. Analysts' decisions retain their original evidence keys so a repeat case can be matched without silently generalizing a dismissal to different evidence.

LangGraph checkpoints and business memory have separate SQLite files. The replay records its requested dates before starting and uses one graph thread per day. A mid-day interruption resumes pending graph work. A human-review pause holds its checkpoint while subsequent dates continue. The replay recap distinguishes processed dates from review items still waiting. Historical Q&A reads only finished snapshots at or before the requested date.

Briefs start with a verified fact sheet. Claim markers are formatted from provenance, and every published event quotation is verbatim. The HTML escapes source content, links cited evidence and exposes each calculation in a keyboard-accessible panel. The standard template runs without a key. If a model draft drops or alters verified text, the template takes its place. What-if exposure comes from the risk tool, while the question's delay remains traceable as a separate input. The untrusted-text scan runs before question classification.

Selective recall limits the rolling headlines, analyst decisions and open-event context. Full recall keeps prior briefs and historical events for comparison. The cap bounds the recalled history. Daily facts still vary with the assessments and events, so the actual total is reported in the replay measurements. The replay reads the committed GDELT news archive (2026-06-10 to 2026-09-12); news-driven results still rest on headlines only, not article text.

## Why AI here

The model can organize the daily fact sheet and interpret conversational delay requests through the shared LLM gateway. The offline template and parser give a reproducible comparator. The recorded offline run tests provenance and task success. Model drafting quality is measured only when the evals run with an API key. See [agent memory metrics](../metrics/agent_memory.md).

## Likely questions

- **What happens if the graph stops mid-day?** The next invocation uses the same thread and continues from the last successful checkpoint. A human pause stays queued.
- **Why do two articles become one event?** Intelligence provides a source-independent event ID. The registry merges citations and keeps their observation dates.
- **Can the model add a number?** No. The post-check matches fact lines and resolves each marker. The template is used if the model alters the evidence.

## AI tools used

Codex assisted with implementation, prompts, tests, evaluation and drafting this note. Runtime model calls use the shared Claude gateway. The recorded replay and Q&A evidence used the offline path. The scenario regression helped expose the difference between an audit observation and an event safe for later recall.
