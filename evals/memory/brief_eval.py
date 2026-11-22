"""Evaluate Iris's briefing, Q&A, selective recall and alert history.

Run the full offline evaluation after the orchestration graph is available:
    python -m evals.memory.brief_eval
Use --quick for the independently runnable component fixture.
"""

import argparse
import json
import os
import re
import subprocess
import tempfile
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from time import perf_counter
from unittest.mock import patch

from src import guardrails, llm, memory
from src.agents import briefing, qa
from src.brief.text import accepted_draft, fact_lines
from src.data.archive import replay_days
from src.provenance import format_value, load_config, lookup_claim
from src.security import get_secret
from src.state import initial_state

RESULTS = Path("evals/results")
CASE_FILE = Path(__file__).with_name("qa_cases.json")
FIXTURE = Path("evals/guardrails/clean_day_state.json")
SAMPLES = (10, 20, 30, 40, 60)
CURVE_QUESTIONS = (
    "What if S04 is delayed 3 weeks?",
    "What is the risk score for S05?",
    "What if S11 is delayed three weeks?",
    "What is the revenue at risk for S15?",
    "What if S06 is delayed two weeks?",
)


def _json(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def _runtime(folder: Path, mode: str):
    folder.mkdir(parents=True, exist_ok=True)
    values = {
        "MEMORY_DB": str(folder / "memory.sqlite"),
        "CHECKPOINT_DB": str(folder / "checkpoints.sqlite"),
        "RISKRADAR_OUTPUT_DIR": str(folder),
        "RISKRADAR_OFFLINE": "1" if mode == "offline" else "0",
        "RISKRADAR_LLM_CACHE": "replay" if mode == "replay" else "off",
        "RISK_TOOLS_INPROCESS": "1",
        "RISKRADAR_AI": "on",
    }
    with patch.dict(os.environ, values):
        yield


def _flesch(text: str) -> float:
    plain = guardrails.strip_markers(text)
    words = re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", plain)
    if not words:
        return 0.0
    sentences = max(1, len(re.findall(r"[.!?]+(?=\s|$)", plain)))
    syllables = 0
    for word in words:
        groups = len(re.findall(r"[aeiouy]+", word.lower()))
        syllables += max(1, groups - int(word.lower().endswith("e") and groups > 1))
    return round(206.835 - 1.015 * len(words) / sentences - 84.6 * syllables / len(words), 2)


def _brief_metrics(text: str, reference: str, state: dict, logs: list[dict]) -> dict:
    markers = guardrails.claim_markers(text)
    values = [(shown, lookup_claim(state, cid)) for shown, cid in markers]
    linked = sum(rec is not None and format_value(rec) == shown for shown, rec in values)
    denominator = len(markers) + len(guardrails.untagged_numbers(text))
    return {
        "coverage_pct": round(100 * linked / denominator, 2) if denominator else 100.0,
        "faithful": accepted_draft(text, reference, state),
        "flesch": _flesch(text),
        "words": len(guardrails.strip_markers(text).split()),
        "latency_ms": sum(row.get("latency_ms") or 0 for row in logs),
        "cost_usd": round(sum(row.get("cost_usd") or 0 for row in logs), 6),
    }


def _brief_comparison(states: list[dict], folder: Path, mode: str, failures: list[dict]) -> dict:
    template_rows, published_rows, raw_rows, fallback_rows = [], [], [], []
    for saved in states:
        if saved.get("status") == "escalated":
            continue
        with _runtime(folder, "offline"):
            started = perf_counter()
            template, claims = briefing.facts(saved)
            elapsed = (perf_counter() - started) * 1000
        evidence = {**saved, "provenance": {**(saved.get("provenance") or {}), **claims}}
        template_rows.append(_brief_metrics(template, template, evidence, [{"latency_ms": elapsed}]))
        # Use the replay's output when available. In component mode, run the exact same public node.
        if not saved.get("token_log"):
            raw = []
            real_invoke = llm.invoke

            def capture(*args, invoke=real_invoke, entries=raw, **kwargs):
                text, usage = invoke(*args, **kwargs)
                if isinstance(text, str):
                    entries.append((text, usage))
                return text, usage

            with _runtime(folder, mode), patch.object(llm, "invoke", capture):
                saved = {**saved, **briefing.run(saved)}
            for text, usage in raw:
                measured_raw = _brief_metrics(text, template, evidence, [usage])
                raw_rows.append(measured_raw)
                if not measured_raw["faithful"]:
                    failures.append(
                        {
                            "day": saved["as_of"],
                            "case": "rejected_model_draft",
                            "cause": "The raw model draft altered a fact, marker, or section.",
                        }
                    )
        logs = [row for row in saved["token_log"] if row.get("prompt_name") == "briefing_writer"]
        if not logs:
            continue
        measured = _brief_metrics(saved["brief"]["markdown"], template, evidence, logs)
        published_rows.append(measured)
        fallback_rows.append(bool(logs[-1].get("fallback_reason")))
        if not measured["faithful"]:
            failures.append(
                {
                    "day": saved["as_of"],
                    "case": "brief_faithfulness",
                    "cause": "Published facts, sections or citations differed from the fact sheet.",
                }
            )

    def summarize(rows: list[dict]) -> dict:
        if not rows:
            return {"briefs": 0}
        result = {key: round(mean(r[key] for r in rows), 5) for key in rows[0] if key != "faithful"}
        return {
            "briefs": len(rows),
            **result,
            "hallucination_rate_pct": round(100 * mean(not r["faithful"] for r in rows), 2),
        }

    return {
        "template": summarize(template_rows),
        "published": summarize(published_rows),
        "raw_model": summarize(raw_rows),
        "accepted_model_drafts": sum(not fallback for fallback in fallback_rows),
        "fallback_rate_pct": round(100 * mean(fallback_rows), 2) if fallback_rows else None,
    }


def _qa_eval(folder: Path, mode: str, failures: list[dict]) -> dict:
    cases = _json(CASE_FILE)
    timings, successes, correct_refusals, over_refusals = [], 0, 0, 0
    expected_refusals = sum(c["intent"] in {"advice", "out_of_scope"} for c in cases)
    with _runtime(folder, mode):
        seed = _json(FIXTURE)
        memory.save_day("eval-memory-qa", seed["as_of"], {**seed, "status": "complete"})
        for case in cases:
            state = initial_state("eval-memory-qa", case["as_of"], "qa", qa={"question": case["question"]})
            started = perf_counter()
            result = qa.run(state)
            timings.append((perf_counter() - started) * 1000)
            data, records = result["qa"], result["provenance"]
            expected_refusal = case["intent"] in {"advice", "out_of_scope"}
            ok = data["intent"] == case["intent"] and data["refused"] == expected_refusal
            if "claim" in case:
                ok &= records.get(case["claim"], {}).get("value") == case["value"]
            if "tool" in case:
                ok &= any(rec["tool"] == case["tool"] and rec["value"] == case["value"] for rec in records.values())
            if "hitl" in case:
                ok &= case["hitl"] in {item["condition"] for item in result["hitl"]}
            successes += ok
            correct_refusals += expected_refusal and ok
            over_refusals += not expected_refusal and data["refused"]
            if not ok:
                failures.append(
                    {
                        "case": case["id"],
                        "mode": mode,
                        "expected_intent": case["intent"],
                        "actual_intent": data["intent"],
                        "result": data["answer"],
                        "cause": "Routing, refusal, HITL, or cited value did not meet the labelled expectation.",
                    }
                )
    return {
        "questions": len(cases),
        "passed": successes,
        "accuracy_pct": round(100 * successes / len(cases), 2),
        "correct_refusals": correct_refusals,
        "expected_refusals": expected_refusals,
        "over_refusals": over_refusals,
        "mean_latency_ms": round(mean(timings), 2),
    }


def _tokens(state: dict, agent: str) -> int:
    return sum(r["input_tokens"] for r in state.get("token_log") or [] if r["agent"] == agent)


def _archive_runs(parent: Path, case: str) -> list[dict]:
    saver = memory.get_checkpointer(str(parent / "checkpoints.sqlite"))
    with closing(saver.conn):
        return [
            snapshot["channel_values"]
            for day in replay_days()
            if (snapshot := saver.get({"configurable": {"thread_id": f"{case}:{day}"}}))
        ]


def _alerts(states: list[dict]) -> dict:
    prior, repeats, total, resolved = {}, 0, 0, 0
    for state in states:
        resolved += sum((h.get("resolution") or {}).get("resolved_by") == "memory" for h in state.get("hitl") or [])
        if state.get("status") != "complete":
            continue
        for sid, assessment in state["assessments"].items():
            tier = assessment["tier"]
            if tier in {"elevated", "high", "critical"} and not assessment.get("suppressed"):
                total += 1
                repeats += prior.get(sid) == tier
                prior[sid] = tier
    return {"alerts": total, "repeated_same_tier_alerts": repeats, "hitl_memory_resolutions": resolved}


def _curve(on: list[dict], off: list[dict], on_dir: Path, off_dir: Path, failures: list[dict]) -> dict:
    rows = []
    for index, (a, b) in enumerate(zip(on, off, strict=True), start=1):
        if a["as_of"] != b["as_of"]:
            raise ValueError("Replay arms use different dates")
        row = {"day": index, "as_of": a["as_of"], "on": _tokens(a, "briefing"), "off": _tokens(b, "briefing")}
        if index in SAMPLES:
            ax, bx = a.get("brief") or {}, b.get("brief") or {}
            row["same_claims"] = ax.get("claim_ids") == bx.get("claim_ids")
            row["same_facts"] = fact_lines(ax.get("markdown") or "") == fact_lines(bx.get("markdown") or "")
            question = CURVE_QUESTIONS[SAMPLES.index(index)]
            row["qa_question"] = question
            for state, folder, mode in ((a, on_dir, "on"), (b, off_dir, "off")):
                with _runtime(folder, "offline"):
                    query = initial_state(
                        state["run_id"],
                        state["as_of"],
                        "qa",
                        qa={"question": question},
                        context_strategy=mode == "on",
                        previous=memory.previous_results(state["run_id"], state["as_of"]),
                    )
                    row[f"qa_{mode}"] = _tokens(qa.run(query), "qa")
        rows.append(row)
    start = rows[9]["on"]
    outside = [r["day"] for r in rows[9:] if not 0.8 * start <= r["on"] <= 1.2 * start]
    if outside:
        failures.append(
            {
                "case": "token_stability",
                "days_outside_band": outside,
                "cause": "Daily fact sheets and bounded recent evidence still vary in size.",
            }
        )
    matches = all(r.get("same_claims", True) and r.get("same_facts", True) for r in rows)
    if not matches:
        failures.append({"case": "context_quality", "cause": "One or more of the five sampled briefs differed."})
    return {
        "days": rows,
        "on_within_target": not outside,
        "outside_band": outside,
        "sample_claims_and_facts_match": matches,
        "off_grows": rows[-1]["off"] > rows[9]["off"],
        "input_tokens_saved": sum(r["off"] - r["on"] for r in rows),
        "qa_input_tokens_saved": sum(r.get("qa_off", 0) - r.get("qa_on", 0) for r in rows),
    }


def _run_arm(folder: Path, run_id: str, strategy: bool, *, mode: str = "offline") -> list[dict]:
    from src.replay import run_replay

    with _runtime(folder, mode):
        states = run_replay(run_id, hitl_mode="auto-approve", context_strategy=strategy)
        return [{**s, "brief": s.get("brief") or {}} for s in states]


def _revision() -> str:
    configured = os.environ.get("RISKRADAR_EVAL_REVISION")
    if configured:
        return configured
    return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()


def _write(meta: dict, result: dict, failures: list[dict], quick: bool, mode: str) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    name = "memory_quick" if quick else "memory_metrics" if mode == "offline" else f"memory_metrics_{mode}"
    (RESULTS / f"{name}.json").write_text(json.dumps({**meta, **result}, indent=2) + "\n", encoding="utf-8")
    if not quick and mode == "offline":
        (RESULTS / "memory_failures.json").write_text(
            json.dumps({**meta, "failures": failures}, indent=2) + "\n", encoding="utf-8"
        )
        _write_curve(result["context"], result.get("memory_ablation"))


def _write_curve(curve: dict, ablation: dict | None) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = curve["days"]
    days = [r["day"] for r in rows]
    fig, ax = plt.subplots(figsize=(8, 4.5), layout="constrained")
    ax.plot(days, [r["on"] for r in rows], color="#11635e", label="Selective recall")
    ax.plot(days, [r["off"] for r in rows], color="#8b4c23", label="Full history")
    ax.set(xlabel="Replay day", ylabel="Estimated briefing input tokens")
    ax.grid(axis="y", alpha=0.25)
    ax.legend(frameon=False)
    fig.savefig("docs/token_curve.png", dpi=160)
    plt.close(fig)
    heading = "| Replay day | Selective recall | Full history |\n| --- | ---: | ---: |"
    table = "\n".join(f"| {r['day']} | {r['on']:,} | {r['off']:,} |" for r in rows)
    qa_rows = "\n".join(f"| {r['day']} | {r['qa_on']:,} | {r['qa_off']:,} |" for r in rows if "qa_on" in r)
    band = "met" if curve["on_within_target"] else f"missed on days {', '.join(map(str, curve['outside_band']))}"
    quality = "matched" if curve["sample_claims_and_facts_match"] else "differed"
    price = load_config()["llm_prices_per_mtok"][llm.DEFAULT_MODEL]["input"]
    savings = curve["input_tokens_saved"] * price / 1_000_000
    lines = [
        "# Agent memory metrics",
        "",
        "Offline replay used the gateway's estimated input tokens in both arms.",
        (
            f"Selective recall saved **{curve['input_tokens_saved']:,}** briefing input tokens "
            f"(about **${savings:.2f}** at the repo's configured input rate). No model charges were incurred."
        ),
        f"The ±20% band relative to day 10 was **{band}**. The claim sets and fact sheets **{quality}** on days 10, 20, 30, 40 and 60.",
        "",
        "![Estimated input tokens over the replay](../token_curve.png)",
        "",
        "## Briefing",
        "",
        heading,
        table,
        "",
        "## Q&A",
        "",
        heading,
        qa_rows,
    ]
    if ablation:
        with_memory, without = ablation["with_memory"], ablation["without_memory"]
        lines.extend(
            [
                "",
                "## Memory ablation",
                "",
                "| Measure | With memory | Without event or decision recall and alert suppression |",
                "| --- | ---: | ---: |",
            ]
        )
        for key in with_memory:
            lines.append(f"| {key.replace('_', ' ').title()} | {with_memory[key]} | {without[key]} |")
    lines.extend(
        [
            "",
            (
                "The offline replay used the committed archive. The GDELT news snapshot was absent. "
                "The template and Q&A metrics are in the JSON results. The online comparison needs a key or recorded cache."
            ),
            "",
        ]
    )
    target = Path("docs/metrics/agent_memory.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")


def run(mode: str = "offline", quick: bool = False, reuse: Path | None = None) -> dict:
    """Run the component evaluation or the full paired replay."""
    if mode == "online" and not get_secret("ANTHROPIC_API_KEY"):
        return {"status": "online blocked: ANTHROPIC_API_KEY is unavailable"}
    if mode == "replay" and not Path("data/llm_cache").exists():
        return {"status": "online comparison blocked: recorded cache is unavailable"}
    failures = []
    meta = {
        "eval": "memory",
        "git_commit": _revision(),
        "timestamp": datetime.now(UTC).isoformat(),
        "mode": mode,
        "seed": 7,
    }
    Path("outputs").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="memory-eval-", dir="outputs") as temp:
        root = Path(temp)
        result = {"qa": _qa_eval(root / "qa", mode, failures)}
        if quick:
            result["brief"] = _brief_comparison([_json(FIXTURE)], root / "quick", mode, failures)
        else:
            on_dir = reuse / "eval-on" if reuse else root / "on"
            off_dir = reuse / "eval-off" if reuse else root / "off"
            on = _archive_runs(on_dir, "eval-on") if reuse else _run_arm(on_dir, "eval-on", True)
            off = _archive_runs(off_dir, "eval-off") if reuse else _run_arm(off_dir, "eval-off", False)
            if len(on) != len(off) or len(on) != len(replay_days()):
                raise ValueError("Both archives must cover the frozen replay window")
            if reuse and (reuse / "eval-ablation" / "checkpoints.sqlite").exists():
                ablated = _archive_runs(reuse / "eval-ablation", "eval-ablation")
            else:
                with (
                    patch.object(memory, "active_events", return_value=[]),
                    patch.object(
                        memory,
                        "register_events",
                        side_effect=lambda rid, events, day: {e["event_id"]: "new" for e in events},
                    ),
                    patch.object(memory, "should_alert", return_value=True),
                    patch.object(memory, "lookup_decisions", return_value=[]),
                ):
                    ablated = _run_arm(root / "ablation", "eval-ablation", True)
            if len(ablated) != len(on):
                raise ValueError("The memory ablation must cover the frozen replay window")
            result["memory_ablation"] = {"with_memory": _alerts(on), "without_memory": _alerts(ablated)}
            result["context"] = _curve(on, off, on_dir, off_dir, failures)
            # Preserve each offline template as the comparator, and ask the selected mode on the same fact sheet.
            normal = [dict(s, token_log=[]) for s in on] if mode != "offline" else on
            result["brief"] = _brief_comparison(normal, on_dir, mode, failures)
    _write(meta, result, failures, quick, mode)
    return {"status": "ok", "qa": result["qa"], "brief": result["brief"], "failures": len(failures)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--mode", choices=("offline", "online", "replay"), default="offline")
    parser.add_argument("--reuse", type=Path, help="Use two existing offline replay output folders.")
    args = parser.parse_args()
    print(json.dumps(run(args.mode, args.quick, args.reuse), indent=2))
