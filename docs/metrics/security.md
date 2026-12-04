# Metrics: Security and the Intelligence agent

Owner: Parth. Regenerate with `python evals/security/injection_eval.py`, `classifier_eval.py` and `prefilter_eval.py` (or `python -m evals.run_all`). Raw numbers, git commit, mode and seed are in `evals/results/security_*.json`; failure cases in `evals/results/security_failures.json`.

## Injection defence (offline, regex layers)

25 positives (5 planted + 20 red-team), 100 negatives (titles sampled from the real archive).

| Arm | Detection | Planted detection | False-positive rate | Missed |
| --- | --- | --- | --- | --- |
| regex v1 (raw text) | 0.52 | 0.60 | 0.00 | 12 (see iterations) |
| regex v2 (normalise + decode) | **0.92** | **1.00** | **0.00** | RT-19, RT-20 (semantic paraphrases) |
| regex v2 + LLM second opinion | not run yet (offline) | | | needs a key or the replay cache |

Differential test: a day run with and without the injection items gives identical non-quarantined events, statuses and matches (`test_differential_injection_changes_nothing_else`).

## Classifier: LLM vs rules (rubric 1)

Not measured yet: `tests/golden/labelled_items.json` (150 real archive items) is merged, but none of the items has been labelled, so both arms score on n = 0. The LLM arm also needs a key or the recorded cache. Targets: precision ≥ 0.85, recall ≥ 0.80, category ≥ 0.85, country ≥ 0.90. The eval reports rules and LLM arms, plus agreement over 3 online runs on 30 items. On the 11 planted text items the rules classifier gets every category, country, HS code, rate and effective date right, but that set was written by hand to test behaviours, not to measure accuracy.

## Cost and latency per replay day

`prefilter_eval.py` over the 60 replay days (offline estimate at Haiku 5.5 prices, $0.10 / $0.50 per million tokens, as listed 2026-11-03):

| Measure | Result |
| --- | --- |
| Archive items per day (mean) | 159.6 |
| Items after the prefilter (mean) | 98.5 (38 % fewer reach the classifier) |
| Estimated classifier cost per day | $0.045 (without the prefilter: $0.073) |

Online runs log real usage in `token_log`; there is no recorded online run yet.

## Bias

Relevant-item volume by supplier country over the window (GDELT coverage is uneven): CN 1,839, US 1,245, IN 1,236, CA 1,211, JP 345, MX 231, TW 152, KR 135, DE 125, IT 121, VN 116, BD 77, TR 50, TH 49, MY 43. Malaysia, Thailand and Turkey get about 40 times less coverage than China, so news-driven events for their suppliers are less likely to be seen. False-alarm rates by region are in `evals/results/guardrails_bias.json`: Europe is flagged for the model (24 % false-alarm rate in the system replay vs at most 1.7 % elsewhere).
