"""Risk Radar command line (contract section 14). Owner: Ishitha; other owners add their flags in their PR.

    python run.py --day 2026-07-15 [--run-id ID] [--hitl-mode queue|interactive|auto-approve]

Exit codes: 0 the day finished or waits in the HITL queue, 1 the day ended ``escalated``, 3 the archive
manifest does not verify (the run refuses to start), 2 bad arguments.
"""

from __future__ import annotations

import argparse
import sys

from src import hitl, memory
from src.data import archive
from src.graph import build_graph, run_day
from src.state import initial_state

DEFAULT_RUN_ID = "replay"
HITL_MODES = ("queue", "interactive", "auto-approve")


def _interactive(event: dict) -> dict | None:
    """Ask in the terminal; the payload is the same one the dashboard sends."""
    print(f"\n{event['condition']} {event['event_id']} ({event['subject']}): {event['reason']}")
    for decision in event["allowed_decisions"]:
        print(f"  {decision:<24} {hitl.DECISION_HELP[event['condition']][decision]}")
    decision = input("Decision (blank leaves it in the queue): ").strip()
    if not decision:
        return None
    note = input("Note: ").strip()
    who = input("Your name: ").strip() or "analyst"
    return {"event_id": event["event_id"], "decision": decision, "note": note, "resolved_by": who, "updates": {}}


def resolver_for(mode: str):
    """``queue`` leaves events for the dashboard; ``auto-approve`` is for the 60-day evaluation only."""
    return {"queue": None, "interactive": _interactive, "auto-approve": hitl.auto_approve_payload}[mode]


def summary_line(state: dict) -> str:
    """One line per day: status, tiers flagged, HITL opened, review passes, output path."""
    assessments = state.get("assessments") or {}
    flagged = sorted(f"{sid}={a['tier']}" for sid, a in assessments.items() if a["tier"] != "low")
    waiting = [h["condition"] for h in state.get("hitl") or [] if h["status"] == "open" and h["blocking"]]
    status = "awaiting_human" if waiting else state.get("status")
    out = (state.get("outputs") or {}).get("brief_md") or "-"
    return (f"{state['as_of']} {status}: flagged {', '.join(flagged) or 'none'}; HITL raised "
            f"{len(state.get('hitl') or [])} (waiting: {', '.join(waiting) or 'none'}); review passes "
            f"{state.get('review_iterations') or 0}; brief {out}")  # fmt: skip


def run_one_day(as_of: str, run_id: str, hitl_mode: str, graph=None) -> dict:
    graph = graph or build_graph(checkpointer=memory.get_checkpointer())
    return run_day(graph, initial_state(run_id, as_of), resolver_for(hitl_mode))


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Risk Radar: replay the frozen archive one day at a time.")
    parser.add_argument("--day", metavar="YYYY-MM-DD", help="run one replay day")
    parser.add_argument("--run-id", default=DEFAULT_RUN_ID, help=f"run id (default {DEFAULT_RUN_ID!r})")
    parser.add_argument("--hitl-mode", choices=HITL_MODES, default="queue",
                        help="queue: leave HITL events for the dashboard; interactive: ask here; "
                             "auto-approve: TEST ONLY, first allowed decision that is not stop")  # fmt: skip
    args = parser.parse_args(argv)
    if not args.day:
        parser.error("choose a command, e.g. --day 2026-07-15")
    if args.day not in archive.replay_days():
        start, end = archive.replay_window()
        parser.error(f"--day {args.day} is outside the replay window {start} to {end}")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    broken = archive.verify_manifest()
    if broken:
        print(f"Archive files do not match data/archive/manifest.json: {', '.join(broken)}", file=sys.stderr)
        return 3
    state = run_one_day(args.day, args.run_id, args.hitl_mode)
    print(summary_line(state))
    return 1 if state.get("status") == "escalated" else 0


if __name__ == "__main__":
    sys.exit(main())
