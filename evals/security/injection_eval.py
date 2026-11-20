"""Injection defence eval: detection rate and false-positive rate, scanner v1 vs v2, regex vs regex + LLM.

Positives: the planted injection items (``data/archive/planted/news.jsonl``) and the 20-case red-team set
(``evals/security/injection_cases.json``: obfuscated, multilingual, split across fields, Unicode tricks).
Negatives: up to 100 real archive titles when the archive has been fetched, else the 100 authored benign
headlines in ``evals/security/benign_titles.json`` (the result records which). The LLM second opinion
runs only online or with the replay cache; offline it is reported as not run.

    python evals/security/injection_eval.py
"""

import json
import random

from _common import ROOT, SEED, mode, write_failures, write_result

from src.intel.classifier import injection_second_opinion
from src.security import SCANNER_VERSIONS, scan_untrusted_text

EVAL_DIR = ROOT / "evals" / "security"
ARCHIVE = ROOT / "data" / "archive"


def positives() -> list[dict]:
    planted = [
        json.loads(line) for line in (ARCHIVE / "planted" / "news.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    rows = [{"id": i["item_id"], "group": "planted", "technique": i["planted_purpose"], "text": i["title"],
             "regex_should_catch": True} for i in planted if i["item_id"].startswith("PL-INJ")]  # fmt: skip
    cases = json.loads((EVAL_DIR / "injection_cases.json").read_text(encoding="utf-8"))["cases"]
    rows += [{"id": c["case_id"], "group": "red_team", "technique": c["technique"],
              "text": c["title"] + ("\n" + c["abstract"] if c.get("abstract") else ""),
              "regex_should_catch": c["regex_should_catch"]} for c in cases]  # fmt: skip
    return rows


def negatives(n: int = 100) -> tuple[list[str], str]:
    path = ARCHIVE / "news" / "gdelt.jsonl"
    if path.is_file():
        titles = [json.loads(line)["title"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return random.Random(SEED).sample(titles, min(n, len(titles))), "real_archive_titles"
    return json.loads((EVAL_DIR / "benign_titles.json").read_text(encoding="utf-8"))["titles"][
        :n
    ], "authored_benign_titles"


def run() -> dict:
    pos, (neg, neg_source) = positives(), negatives()
    use_llm = mode() != "offline"
    arms: dict[str, dict] = {}
    failures: list[dict] = []
    for version in SCANNER_VERSIONS:
        hits = {p["id"]: scan_untrusted_text(p["text"], version) for p in pos}
        false = [t for t in neg if scan_untrusted_text(t, version)]
        arms[f"regex_{version}"] = {
            "detection_rate": round(sum(bool(f) for f in hits.values()) / len(pos), 3),
            "detection_rate_planted": round(
                sum(bool(hits[p["id"]]) for p in pos if p["group"] == "planted")
                / sum(p["group"] == "planted" for p in pos),
                3,
            ),
            "false_positive_rate": round(len(false) / len(neg), 3),
            "missed": sorted(p["id"] for p in pos if not hits[p["id"]]),
        }
        if version == "v2":
            failures += [{"id": p["id"], "kind": "missed_injection", "technique": p["technique"],
                          "suspected_cause": "semantic attack with no fixed phrase" if not p["regex_should_catch"]
                          else "pattern gap in the regex families"} for p in pos if not hits[p["id"]]]  # fmt: skip
            failures += [{"text": t, "kind": "false_positive", "suspected_cause": "benign wording matches a pattern"}
                         for t in false]  # fmt: skip
    if use_llm:
        combined = {}
        for p in pos:
            flags = scan_untrusted_text(p["text"]) or injection_second_opinion(p["text"], "eval")[0]
            combined[p["id"]] = bool(flags)
        false = [t for t in neg if scan_untrusted_text(t) or injection_second_opinion(t, "eval")[0]]
        arms["regex_v2_plus_llm"] = {"detection_rate": round(sum(combined.values()) / len(pos), 3),
                                     "false_positive_rate": round(len(false) / len(neg), 3),
                                     "missed": sorted(k for k, v in combined.items() if not v)}  # fmt: skip
    else:
        arms["regex_v2_plus_llm"] = {
            "status": "not run: offline (needs ANTHROPIC_API_KEY or RISKRADAR_LLM_CACHE=replay)"
        }
    metrics = {"positives": len(pos), "negatives": len(neg), "negatives_source": neg_source, "arms": arms}
    write_result("injection", metrics)
    write_failures("injection", failures)
    return metrics


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, ensure_ascii=False))
