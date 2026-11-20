"""Provenance completeness and tool parity (rubric: hard rule 2, "every number links to its source").

For every number in assessments and briefs: is there a provenance record, does it carry no reducer
``conflicts``, and does re-running its tool with its recorded inputs give the recorded value? A brief
number must also show exactly ``format_value(record)``. Target: 100%.

Inputs: ``--audit-dir outputs/<run_id>`` reads every ``<day>/audit.json`` (+ ``brief.md``) of a replay.
Without it the eval runs the Risk agent on ``evals/comms/fixture_day.json`` and says so in ``input``.
It also replays the fixture with the ``risk.drop_provenance`` fault to show the check catches it, and
compares every tool call over MCP stdio vs in-process.

Writes ``evals/results/comms_provenance.json`` and ``evals/results/comms_failures.json``.
    python -m evals.comms.provenance_eval [--audit-dir outputs/<run_id>]
"""

import argparse
import copy
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "evals" / "results"
FIXTURE = ROOT / "evals" / "comms" / "fixture_day.json"
HAND_CASES = ROOT / "evals" / "comms" / "hand_computed.json"
MARKER = re.compile(r"\[\[([^|\]]+)\|(C-[^\]]+)\]\]")
NOT_RECOMPUTABLE = ("analyst", "direct_input")  # human-entered values: checked by source kind, not re-run
ASSESSMENT_FIELDS = {
    "days_of_cover": "days_of_cover",
    "risk_score": "risk_score",
    "risk_tier": "tier",
    "revenue_at_risk": "revenue_at_risk_usd",
}


def run_meta() -> dict:
    from src.llm import is_offline

    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], check=False, cwd=ROOT, capture_output=True, text=True
    )
    if os.environ.get("RISKRADAR_LLM_CACHE") == "replay":
        mode = "replay"
    else:
        mode = "offline" if is_offline() else "online"
    return {
        "git_commit": commit.stdout.strip() or None,
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": mode,
        "seed": None,
    }


def check_record(rec: dict | None, state: dict) -> str | None:
    """None if the record is complete and re-computes, else a short failure reason."""
    from src.tools.risk_client import ToolError, call_tool

    if rec is None:
        return "no provenance record"
    if rec.get("conflicts"):
        return "record has reducer conflicts"
    tool = rec["tool"]
    if tool.startswith("model:"):
        preds = [p for p in (state.get("predictions") or {}).values() if p.get("claim_id") == rec["claim_id"]]
        return None if preds and preds[0]["p_late"] == rec["value"] else "model claim differs from predictions"
    if tool in NOT_RECOMPUTABLE:
        kinds = {s["kind"] for s in rec.get("sources") or []}
        return None if kinds & {"analyst", "user_input"} else f"{tool} record without an analyst/user source"
    try:
        recomputed = call_tool(tool, **rec["inputs"])["value"]
    except ToolError as exc:
        return f"re-run failed: {exc}"
    return None if recomputed == rec["value"] else f"re-computes to {recomputed!r}, recorded {rec['value']!r}"


def numbers(state: dict, brief_md: str) -> list[dict]:
    """Every number shown: assessment fields and brief claim markers."""
    found = []
    for sid, assessment in (state.get("assessments") or {}).items():
        for claim_id in assessment.get("claim_ids") or []:
            metric = claim_id.split(f"-{sid}-", 1)[-1]
            found.append(
                {
                    "where": f"assessment:{sid}",
                    "claim_id": claim_id,
                    "shown": assessment.get(ASSESSMENT_FIELDS.get(metric, ""), None),
                    "kind": "value",
                }
            )
    for shown, claim_id in MARKER.findall(brief_md or ""):
        found.append({"where": "brief", "claim_id": claim_id, "shown": shown, "kind": "marker"})
    return found


def evaluate(day: str, state: dict, brief_md: str) -> tuple[list[dict], list[dict]]:
    from src.provenance import format_value

    checked, failures = [], []
    provenance = state.get("provenance") or {}
    previous = (state.get("previous") or {}).get("provenance") or {}
    for item in numbers(state, brief_md):
        rec = provenance.get(item["claim_id"]) or previous.get(item["claim_id"])
        reason = check_record(rec, state)
        if reason is None and item["kind"] == "value" and item["shown"] != rec["value"]:
            reason = f"assessment shows {item['shown']!r}, record holds {rec['value']!r}"
        if reason is None and item["kind"] == "marker" and item["shown"] != format_value(rec):
            reason = f"marker shows {item['shown']!r}, format_value gives {format_value(rec)!r}"
        checked.append({**item, "day": day, "ok": reason is None})
        if reason:
            failures.append(
                {
                    "type": "provenance",
                    "day": day,
                    "where": item["where"],
                    "claim_id": item["claim_id"],
                    "reason": reason,
                    "suspected_cause": _cause(reason),
                }
            )
    return checked, failures


def _cause(reason: str) -> str:
    if reason.startswith("no provenance"):
        return "a number was written without provenance.record (or the fault hook dropped it)"
    if "conflicts" in reason:
        return "two parallel writers produced different records for one claim in the same revision"
    if "re-computes" in reason:
        return "the inputs recorded are not the exact arguments the value was computed from"
    return "display text and the record disagree"


def fixture_states() -> list[tuple[str, dict, str]]:
    """The fixture day as scored by the Risk agent, clean and with the drop-provenance fault."""
    from src.agents import risk
    from src.state import initial_state

    fixture = json.loads(FIXTURE.read_text())
    os.environ.setdefault("RISKRADAR_INVENTORY_CSV", fixture["inventory_csv"])
    runs = []
    for label, fault in (("fixture", {}), ("fixture+fault", {"risk.drop_provenance": True})):
        day = {k: copy.deepcopy(fixture[k]) for k in ("events", "event_status", "matches", "predictions")}
        state = initial_state(fixture["run_id"], fixture["as_of"], fault_injection=fault, **day)
        state.update({k: v for k, v in risk.run(state).items() if k in ("assessments", "provenance")})
        runs.append((f"{fixture['as_of']} ({label})", state, ""))
    return runs


def audit_states(audit_dir: Path) -> list[tuple[str, dict, str]]:
    runs = []
    for audit in sorted(audit_dir.glob("*/audit.json")):
        brief = audit.with_name("brief.md")
        runs.append((audit.parent.name, json.loads(audit.read_text()), brief.read_text() if brief.exists() else ""))
    if not runs:
        raise FileNotFoundError(f"no */audit.json under {audit_dir}")
    return runs


def parity_failures(calls: list[dict]) -> tuple[int, list[dict]]:
    """Re-run each call over MCP stdio and in-process; return (count, mismatches)."""
    from src.tools import risk_client

    cases = json.loads(HAND_CASES.read_text())["cases"]
    hand = [{"tool": c["tool"], "inputs": c["args"]} for c in cases]
    (fixture,) = {c["inventory_fixture"] for c in cases if "inventory_fixture" in c}
    todo = hand + calls
    results = {}
    saved_csv = os.environ.get("RISKRADAR_INVENTORY_CSV")
    risk_client.shutdown()  # the stdio server reads its environment once, at start
    os.environ["RISKRADAR_INVENTORY_CSV"] = fixture  # only what_if_delay reads inventory
    try:
        for mode in ("1", "0"):
            os.environ["RISK_TOOLS_INPROCESS"] = mode
            results[mode] = [risk_client.call_tool(c["tool"], **c["inputs"]) for c in todo]
    finally:
        os.environ["RISK_TOOLS_INPROCESS"] = "1"
        risk_client.shutdown()
        if saved_csv is None:
            os.environ.pop("RISKRADAR_INVENTORY_CSV", None)
        else:
            os.environ["RISKRADAR_INVENTORY_CSV"] = saved_csv
    failures = [
        {
            "type": "tool_parity",
            "tool": c["tool"],
            "inputs": c["inputs"],
            "inprocess": a,
            "mcp": b,
            "suspected_cause": "MCP argument coercion or JSON round-trip changed a value or type",
        }
        for c, a, b in zip(todo, results["1"], results["0"], strict=True)
        if a != b or type(a["value"]) is not type(b["value"])
    ]
    return len(todo), failures


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--audit-dir", type=Path, help="outputs/<run_id> of a replay")
    args = parser.parse_args()
    os.environ.setdefault("RISKRADAR_OFFLINE", "1")
    os.environ["RISK_TOOLS_INPROCESS"] = "1"
    from src.tools import risk_client

    runs = audit_states(args.audit_dir) if args.audit_dir else fixture_states()
    risk_calls = [{"tool": c["tool"], "inputs": c["inputs"]} for c in risk_client.CALL_LOG]
    by_run, failures = {}, []
    for day, state, brief in runs:
        checked, fails = evaluate(day, state, brief)
        by_run[day] = {
            "numbers": len(checked),
            "with_valid_provenance": sum(c["ok"] for c in checked),
            "brief_numbers": sum(c["where"] == "brief" for c in checked),
        }
        failures += fails
    clean = {d: r for d, r in by_run.items() if "fault" not in d}
    total = sum(r["numbers"] for r in clean.values())
    valid = sum(r["with_valid_provenance"] for r in clean.values())
    parity_checked, parity_fails = parity_failures(risk_calls)
    conflict_records = [
        {
            "type": "provenance_conflict",
            "day": day,
            "claim_id": cid,
            "conflicts": rec["conflicts"],
            "suspected_cause": "same-revision writers disagreed",
        }
        for day, state, _ in runs
        for cid, rec in (state.get("provenance") or {}).items()
        if rec.get("conflicts")
    ]
    fault_runs = {d: r for d, r in by_run.items() if "fault" in d}
    result = {
        **run_meta(),
        "input": str(args.audit_dir)
        if args.audit_dir
        else "fixture day (evals/comms/fixture_day.json); full replay pending integration",
        "metrics": {
            "numbers_checked": total,
            "with_valid_provenance": valid,
            "provenance_completeness_pct": round(100 * valid / total, 2) if total else None,
            "target_pct": 100.0,
            "tool_parity_calls_checked": parity_checked,
            "tool_parity_mismatches": len(parity_fails),
            "fault_drop_provenance_detected": all(
                r["with_valid_provenance"] < r["numbers"] for r in fault_runs.values()
            )
            if fault_runs
            else None,
        },
        "by_run": by_run,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "comms_provenance.json").write_text(json.dumps(result, indent=2) + "\n")
    real_failures = [f for f in failures if "fault" not in f["day"]]
    expected = [f for f in failures if "fault" in f["day"]]
    (RESULTS / "comms_failures.json").write_text(
        json.dumps(
            {
                **run_meta(),
                "failures": real_failures + parity_fails + conflict_records,
                "expected_failures_from_fault_injection": expected,
            },
            indent=2,
        )
        + "\n"
    )
    print(json.dumps(result["metrics"], indent=2))


if __name__ == "__main__":
    main()
