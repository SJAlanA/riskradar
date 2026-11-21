"""Orchestration metrics, scenario traces and routing failures (contract section 19). Owner: Ishitha.

* ``evals/traces/scenario_N.json`` for scenarios 1-5: route history, handoffs, HITL events and per-node
  latency (charter step 5), run through ``build_graph`` with Alan's scenario runner.
* ``evals/results/orchestration_replay.json``: a replay with ``--hitl-mode auto-approve`` (test only):
  routing steps per day, % quiet days skipped and the work saved by skipping ``risk``, review passes,
  days that paused for a human, end-to-end latency per day. ``--quick`` replays the first week only.
* ``evals/results/orchestration_failures.json``: escalated days, loop-guard and review-limit days and
  failed scenarios, each with a one-line suspected cause.

    python -m evals.orchestration.orchestration_eval [--quick]
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

from evals.guardrails import _day

ROOT = Path(_day.ROOT)
RESULTS = ROOT / "evals" / "results"
TRACES = ROOT / "evals" / "traces"
TRACE_SCENARIOS = ("scenario_1", "scenario_2", "scenario_3", "scenario_4", "scenario_5")
QUICK_DAYS = 7
RUN_ID = "eval-orchestration"
#: The real company files, whatever an earlier eval in the same ``run_all`` process left set (the comms
#: evals point RISKRADAR_INVENTORY_CSV at a small fixture and do not restore it).
REAL_DATA = {"RISK_TOOLS_INPROCESS": "1", "RISKRADAR_INVENTORY_CSV": None}


def _write(name: str, body: dict) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"orchestration_{name}.json"
    meta = {"eval": f"orchestration_{name}", "git_commit": _day.git_commit(),
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"), "mode": _day.mode(), "seed": _day.SEED}  # fmt: skip
    path.write_text(json.dumps({**meta, **body}, indent=2, default=str) + "\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------- traces


def _trace(state: dict) -> dict:
    return {key: state.get(key) for key in ("as_of", "status", "quiet_day", "route_history", "handoffs", "hitl",
                                            "node_log", "errors", "review_iterations", "revision")}  # fmt: skip


def traces() -> tuple[list[dict], list[dict]]:
    """Run scenarios 1-5 through the graph and save their traces; returns (summary rows, failures)."""
    from evals.guardrails import scenario_runner

    TRACES.mkdir(parents=True, exist_ok=True)
    by_id = {s["scenario_id"]: s for s in scenario_runner.load_all()}
    rows, failures = [], []
    for sid in TRACE_SCENARIOS:
        scenario = by_id[sid]
        unmet = scenario_runner.unmet_requirements(scenario)
        if unmet:
            rows.append({"scenario": sid, "result": "skipped", "reason": "; ".join(unmet)})
            continue
        try:
            with _day.env(**REAL_DATA):
                result = scenario_runner.run(scenario)
        except AssertionError as exc:  # an unexpected blocking HITL: record it, keep evaluating
            rows.append({"scenario": sid, "result": "error", "reason": str(exc)})
            failures.append(
                {"kind": "scenario", "scenario": sid, "detail": str(exc), "suspected_cause": _cause(str(exc))}
            )
            continue
        days = [d for d in (result["day"], result["followup"]) if d]
        trace = {"scenario_id": sid, "description": scenario["description"], "runner": "graph",
                 "failures": result["failures"], "days": [_trace(d) for d in days]}  # fmt: skip
        (TRACES / f"{sid}.json").write_text(json.dumps(trace, indent=1, default=str) + "\n", encoding="utf-8")
        rows.append({"scenario": sid, "result": "pass" if not result["failures"] else "fail",
                     "steps": [len(d["route_history"]) for d in days]})  # fmt: skip
        failures += [{"kind": "scenario", "scenario": sid, "detail": f, "suspected_cause": _cause(f)}
                     for f in result["failures"]]  # fmt: skip
    return rows, failures


def _cause(failure: str) -> str:
    if "quiet_day" in failure or "route has 'risk'" in failure:
        return "quiet-day rule (c): some supplier's p_late moves by 0.05 or more almost every day"
    if "DATA_CONFLICT" in failure:
        return "inventory fixture or stale inventory row raised a blocking DATA_CONFLICT"
    return "see the scenario trace in evals/traces/"


# --------------------------------------------------------------------------- replay metrics


def _day_row(state: dict, seconds: float) -> dict:
    nodes = state.get("node_log") or []
    conditions = sorted({h["condition"] for h in state.get("hitl") or []})
    paused = any(h["blocking"] for h in state.get("hitl") or [])
    return {
        "as_of": state["as_of"],
        "status": state.get("status"),
        "steps": len(state.get("route_history") or []),
        "quiet_day": bool(state.get("quiet_day")),
        "review_iterations": int(state.get("review_iterations") or 0),
        "revision": int(state.get("revision") or 0),
        "paused_for_human": paused,
        "hitl": conditions,
        "loop_guard": "LOOP_GUARD" in conditions,
        "seconds": round(seconds, 2),
        "risk_ms": sum(n["ms"] for n in nodes if n["node"] == "risk"),
        "cost_usd": round(sum(float(t.get("cost_usd") or 0) for t in state.get("token_log") or []), 6),
    }


def replay(days: list[str]) -> list[dict]:
    from langgraph.checkpoint.memory import InMemorySaver

    from src import hitl, memory
    from src.graph import build_graph, run_day
    from src.state import initial_state

    graph = build_graph(checkpointer=InMemorySaver())
    memory.reset_run(RUN_ID)
    rows = []
    with _day.env(**REAL_DATA, RISKRADAR_INCLUDE_PLANTED=None):
        for day in days:
            started = time.perf_counter()
            state = run_day(graph, initial_state(RUN_ID, day), lambda r: hitl.auto_approve_payload(r["event"]))
            rows.append(_day_row(state, time.perf_counter() - started))
    return rows


def metrics(rows: list[dict]) -> dict:
    scored = [r for r in rows if not r["quiet_day"] and r["risk_ms"]]
    quiet = [r for r in rows if r["quiet_day"]]
    risk_ms = statistics.mean(r["risk_ms"] for r in scored) if scored else 0.0
    seconds = [r["seconds"] for r in rows]
    return {
        "days": len(rows),
        "steps_per_day": {
            "mean": round(statistics.mean(r["steps"] for r in rows), 2),
            "max": max(r["steps"] for r in rows),
        },
        "quiet_days": len(quiet),
        "quiet_day_rate": round(len(quiet) / len(rows), 3),
        "saved_by_quiet_days": {
            "risk_runs_skipped": len(quiet),
            "risk_ms_saved": round(risk_ms * len(quiet)),
            "note": "risk is deterministic, so skipping it saves latency, not LLM cost",
        },
        "review_iterations": {
            "mean": round(statistics.mean(r["review_iterations"] for r in rows), 2),
            "max": max(r["review_iterations"] for r in rows),
            "first_pass_rate": round(sum(r["review_iterations"] == 1 for r in rows) / len(rows), 3),
        },
        "days_paused_for_human": sum(r["paused_for_human"] for r in rows),
        "human_wait": "auto-approve answers at once in this eval; real wait times come from dashboard resolutions",
        "loop_guard_days": sum(r["loop_guard"] for r in rows),
        "escalated_days": sum(r["status"] == "escalated" for r in rows),
        "latency_s_per_day": {"median": round(statistics.median(seconds), 2), "max": round(max(seconds), 2)},
        "cost_usd_per_day": round(statistics.mean(r["cost_usd"] for r in rows), 6),
    }


def replay_failures(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        if r["status"] == "escalated":
            out.append({"kind": "escalated_day", "as_of": r["as_of"], "hitl": r["hitl"],
                        "suspected_cause": "an agent error, a stop, or a review that named no agent"})  # fmt: skip
        if r["loop_guard"]:
            out.append({"kind": "loop_guard", "as_of": r["as_of"], "steps": r["steps"],
                        "suspected_cause": "a send-back that made no progress"})  # fmt: skip
        if "REVIEW_LIMIT" in r["hitl"]:
            out.append({"kind": "review_limit", "as_of": r["as_of"], "suspected_cause": "review failed three passes"})
    return out


# --------------------------------------------------------------------------- entry point


def run(mode: str = "offline", quick: bool = False) -> dict:
    from src.data import archive

    trace_rows, scenario_failures = traces()
    days = archive.replay_days()
    rows = replay(days[:QUICK_DAYS] if quick else days)
    summary = metrics(rows)
    _write("replay", {"runner": "graph", "quick": quick, "hitl_mode": "auto-approve (test only)", **summary,
                      "traces": trace_rows, "rows": rows})  # fmt: skip
    _write("failures", {"failures": scenario_failures + replay_failures(rows)})
    return {"runner": "graph", "quick": quick, **{k: summary[k] for k in ("days", "quiet_day_rate",
                                                                            "escalated_days")}}  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true", help=f"replay the first {QUICK_DAYS} days only")
    print(json.dumps(run(quick=parser.parse_args().quick), indent=2))


if __name__ == "__main__":
    main()
