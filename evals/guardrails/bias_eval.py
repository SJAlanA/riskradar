"""Bias audit: is any region's false-alarm rate more than twice the overall rate?

Pulls per-region false-alarm results from three places and flags a region whose rate is more than
``RATIO`` x the overall rate: Shruti's backtest (``evals/results/devops_backtest.json`` → ``fairness.region``),
the system-level early-warning replay (``guardrails_early_warning.json``) and, once it reports one,
Parth's classifier eval (``security_classifier.json`` → per-country false alarms). News coverage skews
toward some countries, and an English-only archive under-reports others, so a region flagged here is a
concern to explain in docs/ETHICS.md, not a number to tune away.

Writes ``evals/results/guardrails_bias.json``.
    python -m evals.guardrails.bias_eval
"""

from __future__ import annotations

import json

from evals.guardrails import _day

RATIO = 2.0


def _load(name: str) -> dict:
    path = _day.RESULTS / name
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def audit(slices: dict[str, dict]) -> dict:
    """``slices``: ``{region: {"supplier_days", "false_alarm_rate"}}``."""
    days = sum(v["supplier_days"] for v in slices.values())
    alarms = sum(v["supplier_days"] * v["false_alarm_rate"] for v in slices.values())
    overall = alarms / days if days else 0.0
    flagged = [r for r, v in slices.items() if overall > 0 and v["false_alarm_rate"] > RATIO * overall]
    flagged += [r for r, v in slices.items() if overall == 0 and v["false_alarm_rate"] > 0]
    return {"overall_false_alarm_rate": round(overall, 4), "by_region": slices, "flagged_regions": sorted(set(flagged))}


def run(mode: str = "offline", quick: bool = False) -> dict:
    sources = {}
    backtest = (_load("devops_backtest.json").get("fairness") or {}).get("region") or {}
    for arm in ("model", "baseline"):
        slices = {r: v[arm] for r, v in backtest.items() if arm in v}
        if slices:
            sources[f"backtest_{arm} (Shruti)"] = audit(slices)
    early = _load("guardrails_early_warning.json").get("arms") or {}
    for arm, metrics in early.items():
        if metrics.get("false_alarm_rate_by_region"):
            sources[f"early_warning_{arm} (system)"] = audit(metrics["false_alarm_rate_by_region"])
    classifier = _load("security_classifier.json")
    by_country = classifier.get("false_alarm_by_region") or classifier.get("false_alarm_by_country")
    sources["classifier (Parth)"] = (
        audit(by_country)
        if by_country
        else {
            "status": "not reported yet: needs the labelled set and a per-country false-alarm slice in security_classifier.json"
        }
    )
    flagged = sorted({f"{src}: {r}" for src, a in sources.items() for r in a.get("flagged_regions", [])})
    metrics = {"ratio_threshold": RATIO, "sources": sources, "flagged": flagged}
    _day.write_result("bias", metrics)
    return metrics


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
