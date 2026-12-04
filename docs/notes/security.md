# Notes: Security (Parth) and the Intelligence agent

## Design choices, trade-offs and failure modes

**Untrusted text is scanned before anything reads it.** Every archive item goes through `scan_untrusted_text` before the classifier, and a flagged item becomes a quarantined event that is never matched or scored, with a non-blocking `PROMPT_INJECTION` for the analyst. Quarantining instead of deleting keeps the audit trail. The cost is that a false positive silently drops a real event, so the false-positive rate is measured on 100 headlines (0 %) and every quarantine is visible in the HITL queue. The scanner is layered (normalise → decode → regex families) and cheap, so it runs on every item. The optional LLM second opinion runs only on items that survive the prefilter, to limit cost. Text that does reach a model is wrapped by `sanitize_for_prompt` (markup escaped, so it cannot close its own `<untrusted_document>` tag) under `UNTRUSTED_PREAMBLE`.

**Every field needs a verbatim quote.** The LLM returns a quote for each field, and the same validator checks both classifiers: the quote must be a substring of the item and must actually state the value (a rate of 40 needs "40" in its quote). Fabrications are dropped field by field rather than discarding the whole event, and counted in the evidence that goes to Review.

**Identity comes from structure, not text.** `event_key` uses category, countries, HS headings and an anchor, so the Federal Register notice and three news reports of one measure become one event. Trade-off: two reports that disagree on the effective date get different keys, so `aggregate` looks for such "siblings" and raises `DATA_CONFLICT` on both.

**Matching is conservative.** Origin country only, never HQ. A named HS code overrides country, and a 2-digit chapter never matches. Logistics and labour events need a port or city. A news weather event matches by country only when the supplier's own Open-Meteo rows confirm the weather. US trade measures never put "US" in `countries`. Country-only matches carry confidence 0.5, so Risk's `LOW_CONFIDENCE` escalation applies to them.

**Failure modes.** Product names without HS codes ("steel plate") don't match by product, only by country. GDELT titles are short, so recall depends on the keyword prefilter. OFAC action pages are scraped heuristically, so a missed parse dates a new designation as pre-window. Supplier names are fictional, so this cannot create a false match against a real entity. Semantic injections with no fixed phrase get past the regex layers (2 of 20 red-team cases).

## Why AI here

The rules classifier is the measured baseline. `evals/security/classifier_eval.py` compares it with the LLM on precision, recall, category, country and supplier matching against a hand-labelled set. It has no result: the team did not hand-label the 150-item set within the project. The planted items and Alan's 34 golden match cases are the evidence that does exist. The case for the LLM is paraphrase: headlines name products and places in endless ways ("Vietnamese-made", "Guangdong factories") that keyword lists miss. The safeguards (verbatim quotes, the same validators, rules fallback) make it no less traceable than the rules. Injection defence shows the same split: regex layers catch 92 % at 0 % false positives, and only a model can catch the semantic attacks.

## Likely questions

1. *Can a news article make the system rate a supplier low risk?* No. It is scanned before any model sees it, quarantined if it tries to instruct, wrapped as data otherwise, and every value it contributes must be quoted from it. The differential test shows an injected day gives identical events, statuses and matches.
2. *How do you avoid look-ahead with a sanctions list downloaded today?* Each SDN entry is dated by its first OFAC action and screened only from that date. The loader never returns anything after `as_of`, and the truth files are denied by `safe_path`.
3. *What happens on a sanctions near-match?* A blocking `SANCTIONS_MATCH` with the score, the SDN entry and its date. The system never declares a match, and a dismissal is remembered for that evidence key.

## AI tools used

- **What Claude (Claude Code) wrote:** the first draft of this whole area, working from the shared contract and the task brief: the security module, archive loader, fetch scripts, intel package, Intelligence agent, prompts, tests, evals and these docs. It also proposed the design points above (quarantine instead of drop, the effective-date sibling rule, the US-importer rule, dropping SDN individuals at fetch time).
- **What worked:** running the planted items through the pipeline early exposed two real bugs (iterations 3 and 4) that unit tests written from the spec would have missed.
- **What didn't:** Claude's environment could not reach GDELT, the Federal Register, OFAC or Open-Meteo, so the archive was fetched outside it and committed with checksums (the GDELT news from GDELT's raw GKG files, PR #18). The OFAC recent-actions parser is the most likely to need fixing once it meets real pages.
- **Changed by hand:** reviewed each part of the area before committing it in small steps; ran the planted items through the full pipeline and traced the two failures to their causes (the "Sept" rewrite inside "September" and US trade measures matching US suppliers), which became iterations 3 and 4; fixed the CI lint failures in my own files; reviewed and approved Juee's shared-state PR (#2), which my agent depends on. Running the fetch scripts showed that the public APIs rate-limit and change shape, which is why the archive is frozen with checksums instead of fetched at run time.
