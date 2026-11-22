"""Cost, latency and coverage bias per replay day: items before/after the prefilter, quarantines, tokens.

For every replay day: news + Federal Register items in, items quarantined, items kept by the prefilter
(what the LLM would see), estimated classifier + second-opinion tokens and USD at the fast model's price.
Bias: event volume per supplier country (GDELT covers some countries far more than others). Needs the
fetched archive; on the planted items alone the numbers are not meaningful and the result says so.

    python evals/security/prefilter_eval.py
"""

import json
import time
from collections import Counter

from _common import mode, write_result

from src.data import archive
from src.intel.prefilter import find_countries, item_text, prefilter
from src.llm import estimate_tokens, load_prompt
from src.provenance import load_config, load_suppliers
from src.security import sanitize_for_prompt, scan_untrusted_text

OUTPUT_TOKENS = {"intel_classifier": 600, "intel_injection_check": 150}  # rough structured-output sizes


def run() -> dict:
    files = archive.manifest().get("files") or {}
    if "news/gdelt.jsonl" not in files:
        metrics = {"status": "blocked: the news archive has not been fetched (scripts/fetch_gdelt.py)"}
        write_result("prefilter", metrics)
        return metrics
    suppliers, cfg = load_suppliers(), load_config()
    price = cfg["llm_prices_per_mtok"]["claude-haiku-5-5"]
    prompt_tokens = {name: estimate_tokens(load_prompt(name)[0]) for name in OUTPUT_TOKENS}
    days, volume = [], Counter()
    for as_of in archive.replay_days():
        started = time.monotonic()
        items = archive.load_items("news", as_of) + archive.load_items("federal_register", as_of)
        items = [i for i in items if not i.get("planted")]
        clean = [i for i in items if not scan_untrusted_text(item_text(i))]
        kept, _ = prefilter(clean, suppliers)
        tokens_in = sum(
            prompt_tokens[n] + estimate_tokens(sanitize_for_prompt(item_text(i))) for i in kept for n in OUTPUT_TOKENS
        )
        tokens_out = len(kept) * sum(OUTPUT_TOKENS.values())
        for item in kept:
            volume.update(find_countries(item_text(item)).keys())
        days.append({"as_of": as_of, "items_in": len(items), "quarantined": len(items) - len(clean), "after_prefilter": len(kept),
                     "est_input_tokens": tokens_in, "est_output_tokens": tokens_out,
                     "est_usd": round((tokens_in * price["input"] + tokens_out * price["output"]) / 1e6, 5),
                     "ms": int((time.monotonic() - started) * 1000)})  # fmt: skip
    n = len(days)
    supplier_countries = sorted({s["country"] for s in suppliers})
    metrics = {
        "mode": mode(), "days": n,
        "mean_items_in": round(sum(d["items_in"] for d in days) / n, 1),
        "mean_after_prefilter": round(sum(d["after_prefilter"] for d in days) / n, 1),
        "prefilter_reduction": round(1 - sum(d["after_prefilter"] for d in days) / max(1, sum(d["items_in"] for d in days)), 3),
        "mean_est_usd_per_day": round(sum(d["est_usd"] for d in days) / n, 4),
        "est_usd_without_prefilter_per_day": round(sum(d["est_usd"] for d in days) / max(1, sum(d["after_prefilter"] for d in days))
                                                   * sum(d["items_in"] for d in days) / n, 4),
        "relevant_item_volume_by_country": {c: volume.get(c, 0) for c in supplier_countries},
        "per_day": days,
        "note": "token counts are estimates (4 characters per token); online runs log real usage in token_log",
    }  # fmt: skip
    write_result("prefilter", metrics)
    return metrics


if __name__ == "__main__":
    print(json.dumps({k: v for k, v in run().items() if k != "per_day"}, indent=2))
