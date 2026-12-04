"""Shared helpers for Alan's guardrails evals and tests: real day states and result files.

``run_agents(as_of)`` runs the real Intelligence, Prediction and Risk agents on the frozen archive in the
order the graph runs them (intel fan-out → reducers → aggregate, prediction, risk). It is used where the
full graph (``src.graph.build_graph``, Ishitha) is not merged yet, and every result says which runner
produced it (``"runner": "graph"`` or ``"agents-direct"``).

``reference_brief(state)`` writes a minimal brief that follows the marker contract (contract section 12):
it is the stand-in text Review is tested against until Iris's Briefing agent is merged. It is an eval
fixture, not a Briefing implementation.

``clean_day_state()`` loads the committed snapshot ``evals/guardrails/clean_day_state.json`` (a real
passing day); ``python -m evals.guardrails._day --write`` regenerates it.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
RESULTS = ROOT / "evals" / "results"
HERE = Path(__file__).resolve().parent
SNAPSHOT = HERE / "clean_day_state.json"
SNAPSHOT_DAY = "2026-08-23"
SNAPSHOT_RUN = "eval-clean-day"
SEED = 7


# --------------------------------------------------------------------------- environment


@contextmanager
def env(**values: str | None):
    """Temporarily set (or with ``None`` unset) environment variables."""
    old = {k: os.environ.get(k) for k in values}
    try:
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def mode() -> str:
    from src import llm

    if os.environ.get("RISKRADAR_LLM_CACHE") == "replay":
        return "replay"
    return "offline" if llm.is_offline() else "online"


def git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              check=True).stdout.strip()  # fmt: skip
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def write_result(name: str, metrics: dict) -> Path:
    """``evals/results/guardrails_<name>.json`` with git commit, timestamp, mode and seed."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"guardrails_{name}.json"
    body = {"eval": f"guardrails_{name}", "git_commit": git_commit(),
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"), "mode": mode(), "seed": SEED, **metrics}  # fmt: skip
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return path


FAILURE_META = ("git_commit", "timestamp", "mode", "seed")


def write_failures(section: str, rows: list[dict]) -> Path:
    """Replace one section of ``evals/results/guardrails_failures.json`` (each row has a suspected cause).

    The file also carries ``git_commit``, ``timestamp``, ``mode`` and ``seed`` of the last write (contract 19.5)."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / "guardrails_failures.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data[section] = rows
    sections = {k: v for k, v in sorted(data.items()) if k not in FAILURE_META}
    meta = {"git_commit": git_commit(), "timestamp": datetime.now(UTC).isoformat(timespec="seconds"), "mode": mode(),
            "seed": SEED}  # fmt: skip
    path.write_text(json.dumps({**meta, **sections}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------- running agents


def graph_available() -> bool:
    """True once Ishitha's ``src/graph.py`` with ``build_graph`` is merged."""
    try:
        from src import graph
    except ImportError:
        return False
    return hasattr(graph, "build_graph")


def run_agents(as_of: str, run_id: str = "eval", previous: dict | None = None, **extra) -> dict:
    """One day through the real agents, merged with the contract reducers (no graph, no LLM if offline)."""
    from src.agents import intelligence, prediction, risk
    from src.state import initial_state, merge_events, merge_hitl, merge_provenance

    state = initial_state(run_id, as_of, previous=previous or {}, **extra)
    for send in intelligence.dispatch(state):
        out = intelligence.run_one(send.arg)
        state["events"] = merge_events(state["events"], out["events"])
        state["hitl"] = merge_hitl(state["hitl"], out["hitl"])
        state["handoffs"] += out.get("handoffs") or []
        state["token_log"] += out.get("token_log") or []
    agg = intelligence.aggregate(state)
    state["events"] = merge_events(state["events"], agg["events"])
    state["hitl"] = merge_hitl(state["hitl"], agg["hitl"])
    state.update({k: agg[k] for k in ("event_status", "matches", "new_event_ids")})
    pred = prediction.run(state)
    state["predictions"] = pred["predictions"]
    state["provenance"] = merge_provenance(state["provenance"], pred["provenance"])
    scored = risk.run(state)
    state["assessments"] = scored["assessments"]
    state["provenance"] = merge_provenance(state["provenance"], scored["provenance"])
    state["hitl"] = merge_hitl(state["hitl"], scored["hitl"])
    return state


def _marker(state: dict, claim_id: str) -> str:
    from src.provenance import format_value, lookup_claim

    return f"[[{format_value(lookup_claim(state, claim_id))}|{claim_id}]]"


def reference_brief(state: dict, top_n: int = 5) -> dict:
    """A minimal marker-compliant brief: header, then the riskiest suppliers with every number tagged."""
    from src.guardrails import HEADER_TEXT
    from src.provenance import make_claim_id

    as_of, assessments = state["as_of"], state.get("assessments") or {}
    ranked = sorted(assessments.values(), key=lambda a: (-a["risk_score"], a["supplier_id"]))[:top_n]
    lines = [f"# Risk brief {as_of}", "", *HEADER_TEXT, "", "## Suppliers to watch", ""]
    claim_ids, event_ids = [], []
    for a in ranked:
        sid = a["supplier_id"]
        cids = {m: make_claim_id(a["as_of"], sid, m) for m in ("risk_tier", "risk_score", "revenue_at_risk",
                                                                 "days_of_cover")}  # fmt: skip
        claim_ids += list(cids.values())
        line = (
            f"- {sid}: tier {_marker(state, cids['risk_tier'])}, risk score {_marker(state, cids['risk_score'])}, "
            f"revenue at risk {_marker(state, cids['revenue_at_risk'])}, days of cover "
            f"{_marker(state, cids['days_of_cover'])}."
        )
        for event_id in a.get("driving_events") or []:
            event = (state.get("events") or {})[event_id]
            quote = (event.get("citations") or [{}])[0].get("quote") or event.get("title")
            line += f' Driving event: "{quote}" [[{event_id}]].'
            event_ids.append(event_id)
        lines.append(line)
    return {"markdown": "\n".join(lines) + "\n", "claim_ids": sorted(set(claim_ids)),
            "event_ids": sorted(set(event_ids)), "quiet_day": False, "withheld": False}  # fmt: skip


def plain(obj):
    """JSON round-trip: plain types only, as the checkpointer stores them."""
    return json.loads(json.dumps(obj, default=str))


def clean_day_state() -> dict:
    """A deep copy of the committed real passing day (``SNAPSHOT_DAY``) with its reference brief."""
    return copy.deepcopy(json.loads(SNAPSHOT.read_text(encoding="utf-8")))


def build_snapshot(as_of: str = SNAPSHOT_DAY) -> dict:
    with env(RISKRADAR_OFFLINE="1", RISK_TOOLS_INPROCESS="1", RISKRADAR_INCLUDE_PLANTED="1"):
        state = run_agents(as_of, SNAPSHOT_RUN)
        state["brief"] = reference_brief(state)
        state["status"] = "review"
    keep = ("run_id", "as_of", "mode", "status", "previous", "quiet_day", "events", "event_status", "matches",
            "new_event_ids", "predictions", "assessments", "provenance", "brief", "qa", "review_iterations", "hitl",
            "revision", "fault_injection")  # fmt: skip
    return plain({k: state[k] for k in keep})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help=f"regenerate {SNAPSHOT.name}")
    parser.add_argument("--day", default=SNAPSHOT_DAY)
    args = parser.parse_args()
    snap = build_snapshot(args.day)
    if args.write:
        for rec in snap["provenance"].values():
            rec["at"] = "2026-11-20T00:00:00+00:00"  # stable file: wall-clock stamps are not part of the check
        SNAPSHOT.write_text(json.dumps(snap, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {SNAPSHOT.relative_to(ROOT)}")
    print(snap["brief"]["markdown"])


if __name__ == "__main__":
    main()
