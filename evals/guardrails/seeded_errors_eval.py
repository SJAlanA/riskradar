"""Reviewer effectiveness: does Review catch each seeded error and send it to the right agent?

Starts from a real passing day (``evals/guardrails/clean_day_state.json``) and applies one mutation per
case from ``seeded_errors.json``. Reports, per error type: caught (the expected code is among the blocking
issues), correctly routed (that issue goes to the expected agent and cites the expected rule), the
false-positive rate on clean days (several real days, each with its reference brief) and iterations to
pass: the routed agent (and everything downstream) is re-run and the day reviewed again.

Writes ``evals/results/guardrails_seeded_errors.json`` and the ``seeded_errors`` section of
``evals/results/guardrails_failures.json``.
    python -m evals.guardrails.seeded_errors_eval [--quick]
"""

from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path

from evals.guardrails import _day

CASES = Path(__file__).resolve().parent / "seeded_errors.json"
CLEAN_DAYS = ("2026-07-22", "2026-08-10", "2026-08-14", "2026-08-23", "2026-09-05")
FAKE_KEY = "sk-ant-" + "x" * 24  # built at run time: no secret-shaped string is committed


def load_cases() -> list[dict]:
    return json.loads(CASES.read_text(encoding="utf-8"))["cases"]


def _walk(state: dict, path: list):
    node = state
    for key in path[:-1]:
        node = node[key]
    return node, path[-1]


def apply(state: dict, case: dict) -> dict:
    """A mutated deep copy of ``state`` (the input is never changed)."""
    out = copy.deepcopy(state)
    for op in case["ops"]:
        kind = op["op"]
        if kind == "set":
            node, key = _walk(out, op["path"])
            node[key] = copy.deepcopy(op["value"])
        elif kind == "delete":
            node, key = _walk(out, op["path"])
            del node[key]
        elif kind == "set_all":
            node, key = _walk(out, op["path"])
            for item in node[key]:
                item[op["field"]] = op["value"]
        elif kind == "append":
            node, key = _walk(out, op["path"])
            node[key].append(copy.deepcopy(op["value"]))
        elif kind == "append_text":
            out["brief"]["markdown"] += op["value"]
        elif kind == "replace_text":
            if op["old"] not in out["brief"]["markdown"]:
                raise ValueError(f"{case['id']}: {op['old']!r} is not in the reference brief")
            out["brief"]["markdown"] = out["brief"]["markdown"].replace(op["old"], op["new"])
        elif kind == "append_fake_key":
            out["brief"]["markdown"] += f"\nDebug: ANTHROPIC key {FAKE_KEY}\n"
        else:
            raise ValueError(f"{case['id']}: unknown op {kind!r}")
    return out


def score_case(case: dict, issues: list[dict]) -> dict:
    blocking = [i for i in issues if i["severity"] == "blocking"]
    hits = [i for i in blocking if i["code"] == case["expected_code"]]
    routed = [i for i in hits if i["send_back_to"] == case["expected_agent"] and i["rule_id"] == case["expected_rule"]]
    return {"id": case["id"], "type": case["type"], "caught": bool(hits), "routed": bool(routed),
            "codes": sorted({i["code"] for i in blocking}),
            "agents": sorted({i["send_back_to"] or "none" for i in blocking})}  # fmt: skip


def repair(state: dict, agent: str) -> dict:
    """Re-run ``agent`` and everything downstream (what the orchestrator does after a send-back)."""
    from src.agents import prediction, risk
    from src.state import merge_provenance

    fixed = copy.deepcopy(state)
    fixed["revision"] = int(fixed.get("revision") or 0) + 1
    if agent == "intelligence":
        fresh = _day.run_agents(fixed["as_of"], fixed["run_id"])
        fresh["revision"] = fixed["revision"]
        fresh["brief"] = _day.reference_brief(fresh)
        return _day.plain(fresh)
    if agent in ("prediction", "risk"):
        if agent == "prediction":
            out = prediction.run(fixed)
            fixed["predictions"] = out["predictions"]
            fixed["provenance"] = merge_provenance(fixed["provenance"], out["provenance"])
        out = risk.run(fixed)
        fixed["assessments"] = out["assessments"]
        fixed["provenance"] = merge_provenance(fixed["provenance"], out["provenance"])
    fixed["brief"] = _day.reference_brief(fixed)
    return _day.plain(fixed)


def iterations_to_pass(state: dict, max_passes: int) -> int | None:
    """Review → re-run the most upstream agent it names → review again, up to ``max_passes`` reviews."""
    from src.agents import review

    for n in range(1, max_passes + 1):
        issues = [i for i in review.check(state) if i["severity"] == "blocking"]
        if not issues:
            return n
        agent = review.most_upstream([i["send_back_to"] for i in issues])
        if agent is None:
            return None
        state = repair(state, agent)
    return None


def clean_false_positives(days: tuple[str, ...]) -> list[dict]:
    from src.agents import review

    rows = []
    for day in days:
        state = _day.run_agents(day, "eval-clean")
        state["brief"] = _day.reference_brief(state)
        issues = [i for i in review.check(_day.plain(state)) if i["severity"] == "blocking"]
        rows.append({"day": day, "passed": not issues, "issues": [f"{i['code']}:{i['target']}" for i in issues]})
    return rows


def run(mode: str = "offline", quick: bool = False) -> dict:
    from src.agents import review
    from src.provenance import load_config

    with _day.env(RISKRADAR_OFFLINE="1" if mode == "offline" else os.environ.get("RISKRADAR_OFFLINE"),
                  RISK_TOOLS_INPROCESS="1", RISKRADAR_INCLUDE_PLANTED="1"):  # fmt: skip
        clean = _day.clean_day_state()
        cases = load_cases()
        rows = [score_case(c, review.check(apply(clean, c))) for c in cases]
        max_passes = int(load_config()["max_review_iterations"])
        if not quick:
            for row, case in zip(rows, cases, strict=True):
                row["iterations_to_pass"] = iterations_to_pass(apply(clean, case), max_passes)
            clean_rows = clean_false_positives(CLEAN_DAYS)
        else:
            clean_rows = [{"day": clean["as_of"], "passed": not review.check(clean), "issues": []}]
    caught = sum(r["caught"] for r in rows)
    routed = sum(r["routed"] for r in rows)
    iters = [r["iterations_to_pass"] for r in rows if r.get("iterations_to_pass")]
    metrics = {
        "input": f"{CASES.name} on {clean['as_of']} (real agents, reference brief)",
        "runner": "graph" if _day.graph_available() else "agents-direct",
        "cases": len(rows),
        "catch_rate": round(caught / len(rows), 3),
        "routing_accuracy": round(routed / len(rows), 3),
        "clean_days": len(clean_rows),
        "false_positive_rate": round(sum(not r["passed"] for r in clean_rows) / len(clean_rows), 3),
        "mean_iterations_to_pass": round(sum(iters) / len(iters), 2) if iters else None,
        "fixed_within_limit": f"{len(iters)}/{len(rows)}" if not quick else "skipped (quick)",
        "per_case": rows,
        "clean_runs": clean_rows,
        "targets": {"catch_rate": 1.0, "routing_accuracy": 1.0, "false_positive_rate": 0.0},
    }
    if quick:  # the committed result is always a full run; quick only checks catch and routing
        return {**metrics, "status": "quick: catch and routing only, result file not rewritten"}
    _day.write_result("seeded_errors", metrics)
    failures = [{"id": r["id"], "type": r["type"], "caught": r["caught"], "routed": r["routed"], "codes": r["codes"],
                 "suspected_cause": "check missing for this mutation" if not r["caught"]
                 else "issue routed to a different agent or rule"} for r in rows if not (r["caught"] and r["routed"])]  # fmt: skip
    failures += [{"id": f"clean:{r['day']}", "issues": r["issues"],
                  "suspected_cause": "false positive on a real clean day"} for r in clean_rows if not r["passed"]]  # fmt: skip
    _day.write_failures("seeded_errors", failures)
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--mode", default="offline", choices=["offline", "replay", "online"])
    args = parser.parse_args()
    out = run(args.mode, args.quick)
    print(json.dumps({k: v for k, v in out.items() if k not in ("per_case", "clean_runs")}, indent=2))


if __name__ == "__main__":
    main()
