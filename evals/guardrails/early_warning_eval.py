"""Early warning, system level: full system vs baseline predictor vs rules-only (rubric 1, "why AI").

Replays all 60 days with HITL auto-approved (test only) and, using ``data/synthetic/disruption_truth.csv``
(evaluation only, never visible to agents), counts the planted disruptions whose supplier was at tier
elevated or above 14-28 days before ``hit_date`` (``config.early_warning_days``). Three arms on the same
data: ``model`` (the full system), ``baseline`` (``RISKRADAR_PREDICTOR=baseline``) and ``ai_off``
(``RISKRADAR_AI=off``: rules classifier, baseline predictor, templated brief, regex Q&A).

Per arm: flagged early (of 6), lead time per disruption (days from the first flag in the 28 days before
the hit), false alarms per 100 supplier-days (elevated or above outside every disruption window of that
supplier), false-alarm rate by region (for the bias audit), review pass rate (Review on each day with a
reference brief), cost and latency per day.

Runner: ``build_graph`` when ``src/graph.py`` is merged, otherwise the real agents called in graph order
(``evals/guardrails/_day.py``); the result says which. Offline, ``model`` and ``ai_off`` differ only in the
predictor, because no LLM runs in either; ``--mode replay`` serves the recorded online run.

Writes ``evals/results/guardrails_early_warning.json`` and the ``early_warning`` failures section.
    python -m evals.guardrails.early_warning_eval [--arms model,baseline,ai_off]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import time
from datetime import date, timedelta
from pathlib import Path

from evals.guardrails import _day

TRUTH = Path(_day.ROOT) / "data" / "synthetic" / "disruption_truth.csv"
ARMS = {
    "model": {"RISKRADAR_PREDICTOR": "model", "RISKRADAR_AI": "on"},
    "baseline": {"RISKRADAR_PREDICTOR": "baseline", "RISKRADAR_AI": "on"},
    "ai_off": {"RISKRADAR_PREDICTOR": None, "RISKRADAR_AI": "off"},
}
FLAG_TIERS = ("elevated", "high", "critical")
TARGET_FLAGGED = 4
REGIONS = {
    "CN": "East Asia", "TW": "East Asia", "KR": "East Asia", "JP": "East Asia",
    "VN": "South and Southeast Asia", "MY": "South and Southeast Asia", "TH": "South and Southeast Asia",
    "IN": "South and Southeast Asia", "BD": "South and Southeast Asia",
    "US": "North America", "MX": "North America", "CA": "North America",
    "DE": "Europe", "IT": "Europe", "TR": "Europe",
}  # fmt: skip


def truth() -> list[dict]:
    with TRUTH.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _shift(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


# --------------------------------------------------------------------------- running a replay


def _graph_day(graph, run_id: str, as_of: str) -> dict:
    from langgraph.types import Command

    from src import hitl
    from src.provenance import load_config
    from src.state import initial_state

    config = {"configurable": {"thread_id": f"{run_id}:{as_of}"}, "recursion_limit": load_config()["recursion_limit"]}
    result = graph.invoke(initial_state(run_id, as_of), config)
    for _ in range(25):
        interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
        if not interrupts:
            break
        result = graph.invoke(Command(resume=hitl.auto_approve_payload(interrupts[0].value["event"])), config)
    return dict(graph.get_state(config).values)


def replay(arm: str, days: list[str]) -> list[dict]:
    """One row per day: tiers, scores, review verdict, cost and latency."""
    from src.agents import review

    rows = []
    graph = None
    if _day.graph_available():
        from langgraph.checkpoint.memory import InMemorySaver

        from src.graph import build_graph

        graph = build_graph(checkpointer=InMemorySaver())
    run_id = f"eval-early-{arm}"
    with _day.env(RISK_TOOLS_INPROCESS="1", RISKRADAR_INCLUDE_PLANTED=None, **ARMS[arm]):
        previous: dict = {}
        for day in days:
            started = time.perf_counter()
            if graph is not None:
                state = _graph_day(graph, run_id, day)
                passed = (state.get("review") or {}).get("passed")
            else:
                state = _day.run_agents(day, run_id, previous=previous)
                state["brief"] = _day.reference_brief(state)
                passed = not [i for i in review.check(_day.plain(state)) if i["severity"] == "blocking"]
            assessments = state.get("assessments") or {}
            rows.append({
                "day": day,
                "tiers": {sid: a["tier"] for sid, a in sorted(assessments.items())},
                "scores": {sid: a["risk_score"] for sid, a in sorted(assessments.items())},
                "review_passed": passed,
                "hitl": sorted(h["condition"] for h in state.get("hitl") or []),
                "cost_usd": round(sum(float(t.get("cost_usd") or 0) for t in state.get("token_log") or []), 6),
                "seconds": round(time.perf_counter() - started, 2),
            })  # fmt: skip
            previous = {"as_of": day, "assessments": assessments, "predictions": state.get("predictions") or {},
                        "provenance": {}}  # fmt: skip
    return rows


# --------------------------------------------------------------------------- scoring


def score(rows: list[dict], disruptions: list[dict], cfg: dict, countries: dict[str, str]) -> tuple[dict, list]:
    early_min, early_max = int(cfg["early_warning_days"]["min"]), int(cfg["early_warning_days"]["max"])
    by_day = {r["day"]: r for r in rows}
    flagged, lead_times, failures, per = [], [], [], {}
    for d in disruptions:
        sid, hit = d["supplier_id"], d["hit_date"]
        window = [_shift(hit, -k) for k in range(early_max, early_min - 1, -1)]  # hit-28 .. hit-14
        flags = [day for day in window if (by_day.get(day) or {}).get("tiers", {}).get(sid) in FLAG_TIERS]
        before = [_shift(hit, -k) for k in range(early_max, 0, -1)]
        first = next((day for day in before if (by_day.get(day) or {}).get("tiers", {}).get(sid) in FLAG_TIERS), None)
        in_replay = [day for day in window if day in by_day]
        per[d["disruption_id"]] = {"supplier_id": sid, "hit_date": hit, "flagged_early": bool(flags),
                                   "first_flag": first, "lead_days": (date.fromisoformat(hit) -
                                   date.fromisoformat(first)).days if first else None,
                                   "window_days_in_replay": len(in_replay)}  # fmt: skip
        if flags:
            flagged.append(d["disruption_id"])
            lead_times.append(per[d["disruption_id"]]["lead_days"])
        else:
            scores = [(by_day.get(day) or {}).get("scores", {}).get(sid) for day in in_replay]
            scores = [s for s in scores if s is not None]
            if not in_replay:
                cause = "the 14-28 day window falls before the replay starts"
            else:
                top = max(scores) if scores else "n/a"
                cause = f"never elevated in the window (max score {top}; elevated needs {cfg['tiers']['elevated']})"
            failures.append({"disruption_id": d["disruption_id"], "supplier_id": sid, "hit_date": hit,
                             "kind": "missed_disruption", "suspected_cause": cause})  # fmt: skip
    windows = {}
    for d in disruptions:
        windows.setdefault(d["supplier_id"], []).append((_shift(d["hit_date"], -early_max), d["end_date"]))
    supplier_days = false_alarms = 0
    region_days: dict[str, list[int]] = {}
    for row in rows:
        for sid, tier in row["tiers"].items():
            supplier_days += 1
            region = REGIONS.get(countries.get(sid, ""), "Other")
            region_days.setdefault(region, [0, 0])[0] += 1
            explained = any(lo <= row["day"] <= hi for lo, hi in windows.get(sid, []))
            if tier in FLAG_TIERS and not explained:
                false_alarms += 1
                region_days[region][1] += 1
    passed = [r["review_passed"] for r in rows if r["review_passed"] is not None]
    metrics = {
        "flagged_early": len(flagged),
        "of": len(disruptions),
        "flagged_ids": flagged,
        "target_met": len(flagged) >= TARGET_FLAGGED,
        "mean_lead_days": round(sum(lead_times) / len(lead_times), 1) if lead_times else None,
        "false_alarms_per_100_supplier_days": round(100 * false_alarms / supplier_days, 2) if supplier_days else None,
        "false_alarm_rate_by_region": {
            k: {"supplier_days": v[0], "false_alarm_rate": round(v[1] / v[0], 4)}
            for k, v in sorted(region_days.items())
        },
        "review_pass_rate": round(sum(bool(p) for p in passed) / len(passed), 3) if passed else None,
        "cost_usd_per_day": round(sum(r["cost_usd"] for r in rows) / len(rows), 6) if rows else None,
        "seconds_per_day": round(sum(r["seconds"] for r in rows) / len(rows), 2) if rows else None,
        "per_disruption": per,
    }
    return metrics, failures


def run(mode: str = "offline", quick: bool = False, arms: tuple[str, ...] = tuple(ARMS)) -> dict:
    if quick:
        path = _day.RESULTS / "guardrails_early_warning.json"
        previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return {"status": "skipped in quick mode (about 10 minutes offline); kept the last full result",
                "last_full_run": previous.get("timestamp")}  # fmt: skip
    from src.data.archive import replay_days
    from src.provenance import load_config, load_suppliers

    cfg = load_config()
    countries = {s["supplier_id"]: s["country"] for s in load_suppliers()}
    days, disruptions = replay_days(), truth()
    offline = "1" if mode == "offline" else os.environ.get("RISKRADAR_OFFLINE")
    results, failures, daily = {}, [], {}
    with _day.env(RISKRADAR_OFFLINE=offline):
        for arm in arms:
            rows = replay(arm, days)
            results[arm], missed = score(rows, disruptions, cfg, countries)
            failures += [{**f, "arm": arm} for f in missed]
            daily[arm] = rows
        mode_used = _day.mode()  # read while the offline switch above is still set
    metrics = {
        "mode": mode_used,
        "runner": "graph" if _day.graph_available() else "agents-direct",
        "replay_days": len(days),
        "window": [days[0], days[-1]],
        "early_warning_days": cfg["early_warning_days"],
        "target": f"model flags >= {TARGET_FLAGGED} of {len(disruptions)}",
        "news_archive": "news/gdelt.jsonl" in (_archive_files()),
        "arms": results,
        "daily": {
            arm: [{k: r[k] for k in ("day", "tiers", "review_passed", "hitl")} for r in rows]
            for arm, rows in daily.items()
        },
    }
    _day.write_result("early_warning", metrics)
    _day.write_failures("early_warning", failures)
    return metrics


def _archive_files() -> dict:
    from src.data import archive

    return archive.manifest().get("files") or {}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", default="offline", choices=["offline", "replay", "online"])
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    out = run(args.mode, args.quick, tuple(a for a in args.arms.split(",") if a))
    summary = {a: {k: v for k, v in m.items() if k != "per_disruption"} for a, m in (out.get("arms") or {}).items()}
    print(json.dumps(summary or out, indent=2))


if __name__ == "__main__":
    main()
