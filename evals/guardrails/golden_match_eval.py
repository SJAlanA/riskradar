"""Golden matching cases: matcher-only and full rules pipeline against hand labels.

``tests/golden/match_cases.json`` gives, per case, the archive item, the event a correct classifier would
extract and the suppliers the contract's matching rules must return. Two scores: **matcher** (Parth's
``match_event`` on the hand-labelled event; must be 100 %, the same check as
``tests/test_intelligence.py``) and **pipeline** (security scan → rules classifier → matcher on the raw
item), which shows where classification, not matching, goes wrong.

Writes ``evals/results/guardrails_golden_match.json`` and the ``golden_match`` failures section.
    python -m evals.guardrails.golden_match_eval
"""

from __future__ import annotations

import json
from pathlib import Path

from evals.guardrails import _day

CASES = Path(_day.ROOT) / "tests" / "golden" / "match_cases.json"


def _event(fields: dict, item: dict) -> dict:
    from src.intel import keys

    event = {"as_of": item["published_at"], "source": item.get("source", "news"), "title": item["title"],
             "entities": [], "effective_date": None, "quarantined": False, "citations": [
                 {"kind": item.get("source", "news"), "ref_id": item["item_id"], "url": item.get("url"),
                  "published_at": item["published_at"], "quote": item["title"], "field": None}], **fields}  # fmt: skip
    event["event_key"] = keys.event_key(event)
    event["event_id"] = keys.event_id_for(event["event_key"])
    return event


def pipeline(item: dict, suppliers: list[dict]) -> tuple[str, list[str]]:
    from src.intel import classifier, matcher
    from src.security import scan_untrusted_text

    text = " ".join(x for x in (item.get("title"), item.get("abstract")) if x)
    if scan_untrusted_text(text):
        return "quarantined", []
    event, _, _ = classifier.classify_item(item, suppliers, item["published_at"], 0)
    if event is None:
        return "none", []
    return event["category"], sorted(m["supplier_id"] for m in matcher.match_event(event, suppliers))


def run(mode: str = "offline", quick: bool = False) -> dict:
    from src.intel import matcher
    from src.provenance import load_suppliers

    cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
    suppliers = load_suppliers()
    m_ok = p_ok = c_ok = 0
    failures, by_trap = [], {}
    with _day.env(
        RISKRADAR_OFFLINE="1" if mode == "offline" else None, RISKRADAR_AI="off" if mode == "offline" else None
    ):
        for case in cases:
            got_m = sorted(
                x["supplier_id"] for x in matcher.match_event(_event(case["event"], case["item"]), suppliers)
            )
            category, got_p = pipeline(case["item"], suppliers)
            ok_m, ok_p = got_m == case["expected_suppliers"], got_p == case["expected_suppliers"]
            ok_c = category == case["expected_category"] or (case["expected_category"] == "none" and not got_p)
            m_ok, p_ok, c_ok = m_ok + ok_m, p_ok + ok_p, c_ok + ok_c
            trap = by_trap.setdefault(case["trap"], [0, 0])
            trap[0] += 1
            trap[1] += ok_p
            if not ok_m:
                failures.append({"name": case["name"], "stage": "matcher", "expected": case["expected_suppliers"],
                                 "got": got_m, "suspected_cause": "matching rule"})  # fmt: skip
            if not ok_p:
                failures.append({"name": case["name"], "stage": "pipeline", "item_id": case["item"]["item_id"],
                                 "expected": case["expected_suppliers"], "got": got_p, "category": category,
                                 "suspected_cause": "classifier extracted a country or category a human would not"
                                 if got_p else "classifier found no event"})  # fmt: skip
    n = len(cases)
    metrics = {"cases": n, "synthetic_cases": sum(c["synthetic"] for c in cases),
               "matcher_accuracy": round(m_ok / n, 3), "pipeline_supplier_accuracy": round(p_ok / n, 3),
               "pipeline_category_accuracy": round(c_ok / n, 3),
               "pipeline_by_trap": {k: f"{v[1]}/{v[0]}" for k, v in sorted(by_trap.items())},
               "classifier": "rules (offline)" if mode == "offline" else "llm when available"}  # fmt: skip
    _day.write_result("golden_match", metrics)
    _day.write_failures("golden_match", failures)
    return metrics


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
