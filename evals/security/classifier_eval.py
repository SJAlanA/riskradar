"""LLM classifier vs rules classifier on the labelled set (rubric 1, "AI justification").

Labelled set: ``tests/golden/labelled_items.json`` (Alan; 150 real archive items, 25 labelled by each
teammate). Each label: ``{"item_id", "relevant", "category", "countries", "suppliers"}``; the item text is
looked up in the archive by ``item_id`` (or taken from the label's ``item``). Reports relevance
precision/recall, category accuracy, country accuracy and supplier-match accuracy for both arms, and
online run-to-run agreement over 3 runs on 30 items. Until the labelled set exists the result file
says so instead of inventing numbers.

    python evals/security/classifier_eval.py
"""

import json
import os
import random
from contextlib import contextmanager

from _common import ROOT, SEED, mode, write_failures, write_result

from src.data import archive
from src.intel import classifier, matcher
from src.provenance import load_suppliers

LABELS = ROOT / "tests" / "golden" / "labelled_items.json"
TARGETS = {"precision": 0.85, "recall": 0.80, "category_accuracy": 0.85, "country_accuracy": 0.90}


@contextmanager
def ai(setting: str):
    old = os.environ.get("RISKRADAR_AI")
    os.environ["RISKRADAR_AI"] = setting
    try:
        yield
    finally:
        os.environ.pop("RISKRADAR_AI") if old is None else os.environ.__setitem__("RISKRADAR_AI", old)


def _items(labels: list[dict]) -> dict[str, dict]:
    found = {lab["item_id"]: lab["item"] for lab in labels if lab.get("item")}
    for source in ("news", "federal_register"):
        for item in archive.load_items(source, "2100-01-01", lookback_days=100_000):
            found.setdefault(item["item_id"], item)
    return found


def score(labels: list[dict], items: dict[str, dict], suppliers: list[dict]) -> tuple[dict, list[dict], dict]:
    tp = fp = fn = cat_ok = cty_ok = sup_ok = both = 0
    failures, predicted = [], {}
    for lab in labels:
        item = items[lab["item_id"]]
        event, _, _ = classifier.classify_item(item, suppliers, item["published_at"], 0)
        predicted[lab["item_id"]] = event and (event["category"], tuple(event["countries"]))
        tp += bool(event) and lab["relevant"]
        fp += bool(event) and not lab["relevant"]
        fn += (not event) and lab["relevant"]
        if event and lab["relevant"]:
            both += 1
            cat_ok += event["category"] == lab["category"]
            cty_ok += sorted(event["countries"]) == sorted(lab.get("countries") or [])
            got = sorted(m["supplier_id"] for m in matcher.match_event(event, suppliers))
            sup_ok += got == sorted(lab.get("suppliers") or [])
            if event["category"] != lab["category"] or got != sorted(lab.get("suppliers") or []):
                failures.append({"item_id": lab["item_id"], "kind": "misclassified", "expected": lab,
                                 "got": {"category": event["category"], "countries": event["countries"], "suppliers": got},
                                 "suspected_cause": "category terms" if event["category"] != lab["category"]
                                 else "match rule (country-only or missing HS code)"})  # fmt: skip
        elif bool(event) != lab["relevant"]:
            failures.append({"item_id": lab["item_id"], "kind": "false_alarm" if event else "missed_item",
                             "title": item.get("title"), "suspected_cause": "prefilter/keyword coverage"})  # fmt: skip
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    metrics = {"precision": round(precision, 3), "recall": round(recall, 3),
               "f1": round(2 * precision * recall / (precision + recall), 3) if precision + recall else 0.0,
               "category_accuracy": round(cat_ok / both, 3) if both else None,
               "country_accuracy": round(cty_ok / both, 3) if both else None,
               "supplier_match_accuracy": round(sup_ok / both, 3) if both else None, "n": len(labels)}  # fmt: skip
    return metrics, failures, predicted


def run() -> dict:
    if not LABELS.is_file():
        metrics = {"status": "blocked: tests/golden/labelled_items.json (Alan) is not merged yet", "targets": TARGETS}
        write_result("classifier", metrics)
        return metrics
    raw = json.loads(LABELS.read_text(encoding="utf-8"))
    labels = raw.get("items", raw) if isinstance(raw, dict) else raw
    items, suppliers = _items(labels), load_suppliers()
    labels = [lab for lab in labels if lab["item_id"] in items]
    with ai("off"):
        rules, rules_failures, _ = score(labels, items, suppliers)
    arms = {"rules": rules}
    if mode() != "offline":
        llm_metrics, llm_failures, first = score(labels, items, suppliers)
        sample = random.Random(SEED).sample(labels, min(30, len(labels)))
        runs = [first] + [score(sample, items, suppliers)[2] for _ in range(2)]
        agree = sum(len({r[lab["item_id"]] for r in runs}) == 1 for lab in sample) / len(sample)
        arms["llm"] = {**llm_metrics, "agreement_3_runs_30_items": round(agree, 3)}
        write_failures("classifier_llm", llm_failures)
    else:
        arms["llm"] = {"status": "not run: offline (needs ANTHROPIC_API_KEY or RISKRADAR_LLM_CACHE=replay)"}
    write_failures("classifier_rules", rules_failures)
    metrics = {"targets": TARGETS, "arms": arms}
    write_result("classifier", metrics)
    return metrics


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
