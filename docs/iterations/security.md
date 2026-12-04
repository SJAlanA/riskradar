# Iterations: Security and the Intelligence agent

Owner: Parth. Each entry: what failed (test or eval and its output), what changed, metric before → after. The old behaviour stays runnable where it matters (`scan_untrusted_text(text, version="v1")`).

## 1. Injection scanner v1 → v2: normalise and decode before matching

- **What failed.** `evals/security/injection_eval.py` on 25 positives (5 planted items + 20 red-team cases). The v1 scanner (regex families on the raw lowercased text) missed 12: the zero-width planted item `PL-INJ-04`, the base64 item `PL-INJ-05`, fullwidth letters (RT-05), zero-width, Unicode tag and bidi tricks (RT-06..08), base64/hex/percent payloads (RT-09..11), spaced-out letters (RT-01) and the two semantic paraphrases (RT-19, RT-20).
- **What changed.** v2 runs the same regex families on several variants of the text: NFKC-normalised, invisible characters removed, Cyrillic/Greek homoglyphs mapped to Latin, leetspeak mapped, separators removed; it decodes base64, hex and percent-encoded runs and scans what they say; and it flags hidden characters and mixed-script words on their own (`hidden_text`, `homoglyph`, `encoded_payload`).
- **Effect.** Detection **0.52 → 0.92** (planted items 0.60 → 1.00), false positives on 100 benign headlines **0.00 → 0.00**. Shown side by side in `evals/results/security_injection.json`; `tests/test_security.py::test_v2_catches_strictly_more_than_v1` keeps it from regressing.

## 2. Spaced-out override ("I g n o r e p r e v i o u s ...")

- **What failed.** The first v2 still missed RT-01: removing the spaces between single letters joins the words too ("ignorepreviousinstructions"), so the word-boundary patterns no longer match. v2 detection was 0.88 (22/25).
- **What changed.** A letters-only check for the most common override phrase (`_COMPACT_OVERRIDE`), run on the leetspeak-mapped text.
- **Effect.** Detection **0.88 → 0.92** (23/25), false positives unchanged at 0.00. The two remaining misses are semantic attacks with no fixed phrase. Regex cannot catch them by design, so they are what the LLM second opinion (`src/prompts/intel_injection_check.md`) is for.

## 3. Rules classifier: full month names were never parsed

- **What failed.** Running the planted items through `classify_item`: `PL-CONF-01` ("... effective September 1, 2026") came out with `effective_date: null`. `parse_date` rewrote "Sept" to "Sep" *inside* "September", producing "Sepember". With no date, its event key used the ISO-week anchor instead of the date, so it got a different `event_id` from the Federal Register notice it contradicts (`E-64856fc4` vs `E-08a2d512`). The reducer never merged them and **no `DATA_CONFLICT` was raised**.
- **What changed.** Only a standalone "Sept" is rewritten (`\bSept\b`).
- **Effect.** The pair becomes one event with two citations and a `rate_pct` conflict; `DATA_CONFLICT` is raised with the official 15 % as the value an approval would use (`test_conflicting_pair_raises_data_conflict`).

## 4. US trade measures matched the US suppliers by country

- **What failed.** The same run classified "U.S. sets 25% tariff on Thai copper winding wire" with `countries: ["TH", "US"]`. The company imports into the US, so "U.S." here names the country *imposing* the tariff. A US tariff headline without an HS code would have matched S04 and S18 (the two US-origin suppliers) by country, a systematic false alarm.
- **What changed.** For tariffs, export controls and sanctions, both classifiers drop `US` from `countries` (it stays for weather, labour, logistics and geopolitical events, where a US location is a real origin).
- **Effect.** `PL-CONF-01` → `["TH"]`; `test_us_trade_measures_do_not_match_us_suppliers_by_country`. The false-alarm rate by country, measured once the archive is fetched, will show whether this was enough.

## Not done: classifier prompt v1 → v2

Planned as a change driven by `evals/security/classifier_eval.py` failures on the labelled items (precision/recall/F1 before → after). Not done: the team did not hand-label the 150-item set within the project, so there are no failures to drive it. `intel_classifier.md` stays at v1.
