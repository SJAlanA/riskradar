# Metrics: Security and the Intelligence agent

Owner: Parth. Regenerate with `python evals/security/injection_eval.py`, `classifier_eval.py` and `prefilter_eval.py` (or `python -m evals.run_all`). Raw numbers, git commit, mode and seed are in `evals/results/security_*.json`; failure cases in `evals/results/security_failures.json`.

## Injection defence (offline, regex layers)

25 positives (5 planted + 20 red-team), 100 negatives (authored benign headlines until the real archive is fetched; the eval switches to 100 sampled real titles automatically).

| Arm | Detection | Planted detection | False-positive rate | Missed |
| --- | --- | --- | --- | --- |
| regex v1 (raw text) | 0.52 | 0.60 | 0.00 | 12 (see iterations) |
| regex v2 (normalise + decode) | **0.92** | **1.00** | **0.00** | RT-19, RT-20 (semantic paraphrases) |
| regex v2 + LLM second opinion | not run yet (offline) | | | needs a key or the replay cache |

Differential test: a day run with and without the injection items gives identical non-quarantined events, statuses and matches (`test_differential_injection_changes_nothing_else`).

## Classifier: LLM vs rules (rubric 1)

Blocked: `tests/golden/labelled_items.json` (150 real archive items, Alan) is not merged yet, and it needs the real archive. Targets: precision ≥ 0.85, recall ≥ 0.80, category ≥ 0.85, country ≥ 0.90. The eval reports rules and LLM arms, plus agreement over 3 online runs on 30 items. On the 11 planted text items the rules classifier gets every category, country, HS code, rate and effective date right, but that set was written by hand to test behaviours, not to measure accuracy.

## Cost and latency per replay day

Blocked until the archive is fetched. `prefilter_eval.py` will report, per day, items in → after the prefilter, quarantined items, estimated classifier + second-opinion tokens and USD at Haiku 5.5 prices ($0.10 / $0.50 per million tokens, as listed 2026-11-03; check before quoting), the same cost without the prefilter, and the time per day. Online runs log real usage in `token_log`.

## Bias

Blocked until the archive is fetched: relevant-item volume per supplier country (GDELT covers some countries far more than others), then false-alarm rate by country once the 60-day replay has run.
