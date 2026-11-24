"""Risk Radar command line (contract section 14). Owner: Ishitha; other owners add their flags in their PR.

    python run.py --day 2026-08-03                         # one replay day
    python run.py --replay [--from D --to D] [--run-id ID] # all 60 days
    python run.py --replay --resume ID                     # resume an interrupted replay
    python run.py --scenario demo/scenarios/scenario_3.json
    python run.py --qa "What if S04 is delayed 3 weeks?" --run-id ID --as-of D
    python run.py --replay --no-context-strategy           # token comparison
    python run.py --backtest [--predictor model|baseline]
    python run.py --hitl-mode interactive|queue|auto-approve
    python run.py --pending [--run-id ID]                  # list open HITL events
    python run.py --resolve H-1a2b3c4d --decision dismiss --note "..." --by NAME
    python run.py --demo                                   # scripted live demo, under 3 minutes

Exit codes: 0 done (days that wait on a human count as done: they sit in the queue), 1 a day ended
``escalated`` or a resolution was rejected, 2 bad arguments, 3 the archive manifest does not verify.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

from src import hitl, memory
from src.data import archive
from src.graph import build_graph, find_open, next_qa_number, pending, resolve, run_day
from src.guardrails import strip_markers
from src.state import initial_state

DEFAULT_RUN_ID = "replay"
HITL_MODES = ("queue", "interactive", "auto-approve")
COMMANDS = ("day", "replay", "scenario", "qa", "backtest", "pending", "resolve", "demo")


# --------------------------------------------------------------------------- HITL resolvers


def _interactive(request: dict) -> dict | None:
    """Ask in the terminal; the payload is the same one the dashboard sends."""
    event = request["event"]
    if request.get("error"):
        print(f"  Not applied: {request['error']}")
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
    if mode == "auto-approve":
        return lambda request: hitl.auto_approve_payload(request["event"])
    return {"queue": None, "interactive": _interactive}[mode]


# --------------------------------------------------------------------------- output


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


def _graph(context_strategy: bool = True):
    return build_graph(checkpointer=memory.get_checkpointer(), context_strategy=context_strategy)


@contextlib.contextmanager
def planted(include: bool):
    """Scenarios that use the clearly labelled planted archive items set ``RISKRADAR_INCLUDE_PLANTED``."""
    old = os.environ.get("RISKRADAR_INCLUDE_PLANTED")
    if include:
        os.environ["RISKRADAR_INCLUDE_PLANTED"] = "1"
    else:
        os.environ.pop("RISKRADAR_INCLUDE_PLANTED", None)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("RISKRADAR_INCLUDE_PLANTED", None)
        else:
            os.environ["RISKRADAR_INCLUDE_PLANTED"] = old


# --------------------------------------------------------------------------- commands


def cmd_day(args) -> int:
    state = run_day(_graph(not args.no_context_strategy),
                    initial_state(args.run_id, args.day, context_strategy=not args.no_context_strategy),
                    resolver_for(args.hitl_mode))  # fmt: skip
    print(summary_line(state))
    return 1 if state.get("status") == "escalated" else 0


def cmd_replay(args) -> int:
    from src.replay import run_replay

    run_id = args.resume or args.run_id
    finals = run_replay(run_id, args.from_day, args.to_day, resolver=resolver_for(args.hitl_mode),
                        context_strategy=not args.no_context_strategy, resume=bool(args.resume),
                        on_day=lambda s: print(summary_line(s), flush=True))  # fmt: skip
    escalated = sum(1 for s in finals if s.get("status") == "escalated")
    print(f"replay {run_id}: {len(finals)} days, {escalated} escalated")
    return 0


def scenario_resolver(resolutions: list[dict], fallback):
    """Answer each interrupt from the scenario's ``hitl_resolutions`` (matched by condition, in order)."""

    def answer(request: dict) -> dict | None:
        event = request["event"]
        match = next((r for r in resolutions if r["condition"] == event["condition"]), None)
        if match is None:
            return fallback(request) if fallback else None
        resolutions.remove(match)
        return {"event_id": event["event_id"], "decision": match["decision"], "note": match.get("note", ""),
                "resolved_by": "scenario", "updates": match.get("updates") or {}}  # fmt: skip

    return answer


def run_scenario(path: str, graph=None, resolver_mode: str = "queue") -> list[dict]:
    scenario = json.loads(Path(path).read_text(encoding="utf-8"))
    graph = graph or _graph()
    run_id = f"scenario-{scenario['scenario_id']}"
    resolutions = [dict(r) for r in scenario.get("hitl_resolutions") or []]
    answer = scenario_resolver(resolutions, resolver_for(resolver_mode))
    mode = scenario.get("mode") or "daily"
    qa = {"question": scenario["qa_question"]} if mode == "qa" else {}
    finals = []
    with planted(bool(scenario.get("include_planted"))):
        first = initial_state(run_id, scenario["as_of"], mode, fault_injection=dict(scenario.get("fault_injection")
                                                                                    or {}), qa=qa)  # fmt: skip
        finals.append(run_day(graph, first, answer))
        if scenario.get("followup"):
            finals.append(run_day(graph, initial_state(run_id, scenario["followup"]["as_of"]), answer))
    return finals


def cmd_scenario(args) -> int:
    finals = run_scenario(args.scenario, resolver_mode=args.hitl_mode)
    for state in finals:
        print(summary_line(state) if state.get("mode") != "qa" else _qa_line(state))
    return 1 if any(s.get("status") == "escalated" for s in finals) else 0


def _qa_line(state: dict) -> str:
    qa = state.get("qa") or {}
    return f"Q: {qa.get('question')}\nA: {strip_markers(qa.get('answer') or '')}\n({qa.get('intent')}, " + (
        "refused)" if qa.get("refused") else "answered)"
    )


def ask(graph, run_id: str, as_of: str, question: str, resolver=None) -> dict:
    n = next_qa_number(graph, run_id)
    return run_day(graph, initial_state(run_id, as_of, "qa", qa={"question": question}), resolver, n=n)


def cmd_qa(args) -> int:
    state = ask(_graph(), args.run_id, args.as_of, args.qa, resolver_for(args.hitl_mode))
    print(_qa_line(state))
    return 1 if state.get("status") == "escalated" else 0


def cmd_pending(args) -> int:
    waiting = pending(_graph(), args.run_id_filter)
    if not waiting:
        print("No days are waiting on a human.")
    for item in waiting:
        event = item["event"]
        print(f"{event['event_id']}  {event['as_of']}  {event['condition']:<18} {event['subject']:<10} "
              f"{event['reason']}\n    decisions: {', '.join(event['allowed_decisions'])}  (thread {item['thread_id']})")  # fmt: skip
    return 0


def cmd_resolve(args) -> int:
    graph = _graph()
    found = find_open(graph, args.resolve)
    if found is None:
        print(f"No open HITL event {args.resolve}.", file=sys.stderr)
        return 1
    payload = {"event_id": args.resolve, "decision": args.decision, "note": args.note or "",
               "resolved_by": args.by or "analyst", "updates": json.loads(args.updates) if args.updates else {}}  # fmt: skip
    result = resolve(graph, found[0], payload)
    if not result["ok"]:
        print(f"Not applied: {result['error']}", file=sys.stderr)
        return 1
    print(f"Resolved {args.resolve} ({args.decision}). Run resumed.")
    print(summary_line(result["state"]) if result["state"].get("mode") != "qa" else _qa_line(result["state"]))
    return 0


def cmd_backtest(args) -> int:
    from src.ml import backtest
    from src.ml.train import load_model

    bundle = load_model()
    rows = backtest.walk_forward(bundle)
    thresholds = {"model": bundle["threshold"], "baseline": bundle["baseline_threshold"]}
    for predictor in [args.predictor] if args.predictor else backtest.PREDICTORS:
        print(predictor, json.dumps(backtest.summary(rows, predictor, thresholds[predictor]), default=str))
    return 0


DEMO_RUN = "demo"
SCENARIOS = Path(__file__).resolve().parent / "demo" / "scenarios"
DEMO_QUESTIONS = (
    "What if S04 is delayed three weeks?",
    "Should I stockpile microcontrollers before the tariff starts?",
)


def _scenario(name: str) -> dict:
    return json.loads((SCENARIOS / f"{name}.json").read_text(encoding="utf-8"))


def _unmet(scenario: dict) -> list[str]:
    """Requirements this checkout cannot meet. An unknown one (``critical_day`` needs a full agent run, which
    the demo and the dashboard's scenario list don't do) counts as unmet, so the demo falls back instead of
    running a scenario that would show nothing."""
    files = archive.manifest().get("files") or {}
    have = {
        "news_archive": "news/gdelt.jsonl" in files and "news" not in archive.skipped_sources(),
        "disruptions": (Path(__file__).resolve().parent / "data" / "scenarios" / "disruptions.json").is_file(),
    }
    return [need for need in scenario.get("requires") or [] if not have.get(need, False)]


def _demo_day(graph, scenario: dict) -> dict:
    with planted(bool(scenario.get("include_planted"))):
        return run_day(graph, initial_state(DEMO_RUN, scenario["as_of"]))


def _waiting_step(graph) -> tuple[dict, dict]:
    """Scenario 3 (critical risk). Until its ``requires`` are met no supplier reaches critical, so the demo
    says so and shows a real blocking event that does occur offline (scenario 6, the planted sanctions
    near-match). Nothing is faked: whatever waits in the queue was raised by the agents."""
    critical = _scenario("scenario_3")
    missing = _unmet(critical)
    if not missing:
        return critical, _demo_day(graph, critical)
    print(f"   Scenario 3 needs {' and '.join(missing)}, not available in this checkout, so no supplier")
    print("   reaches critical offline. Showing scenario 6 instead: a real sanctions near-match.")
    fallback = _scenario("scenario_6")
    return fallback, _demo_day(graph, fallback)


def cmd_demo(args) -> int:
    """Scripted, seeded, offline-safe demo: scenario 2, a day waiting in the queue, scenario 4, two questions."""
    import time

    from src.graph import reset_run

    started = time.perf_counter()
    graph = _graph()
    reset_run(graph, DEMO_RUN)
    memory.reset_run(DEMO_RUN)
    print(f"Risk Radar demo (run id {DEMO_RUN!r}, reset). Decision support only: nothing here recommends actions.\n")

    normal = _scenario("scenario_2")
    print(f"Step 1. A normal day ({normal['as_of']}): matched events, tiers, a cited brief.")
    print("   " + summary_line(_demo_day(graph, normal)))

    print("\nStep 2. A high-stakes case waits for a human.")
    _scenario_used, waiting = _waiting_step(graph)
    print("   " + summary_line(waiting))

    injection = _scenario("scenario_4")
    print(f"\nStep 3. A planted prompt injection ({injection['as_of']}) is quarantined and kept out of the brief.")
    print("   " + summary_line(_demo_day(graph, injection)))

    print("\nStep 4. Questions (as of " + normal["as_of"] + ").")
    for question in DEMO_QUESTIONS:
        print("   " + _qa_line(ask(graph, DEMO_RUN, normal["as_of"], question)).replace("\n", "\n   "))

    queue = pending(graph, DEMO_RUN)
    print(f"\nDone in {time.perf_counter() - started:.0f} s. Now open the dashboard:")
    print("   python -m src.dashboard   then http://localhost:8000")
    for item in queue:
        event = item["event"]
        print(f"   In the review queue, open {event['event_id']} ({event['condition']}, {event['subject']}), read the")
        print(f"   evidence, choose a decision ({', '.join(event['allowed_decisions'])}), add a note and your name,")
        print('   then press Resolve. The page confirms "Run resumed".')
    if not queue:
        print("   No day is waiting on a human (every case was decided earlier in this run).")
    return 0


# --------------------------------------------------------------------------- arguments


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Risk Radar: replay the frozen archive one day at a time.")
    p.add_argument("--day", metavar="YYYY-MM-DD", help="run one replay day")
    p.add_argument("--replay", action="store_true", help="run the replay window day by day")
    p.add_argument("--from", dest="from_day", metavar="YYYY-MM-DD", help="first replay day (with --replay)")
    p.add_argument("--to", dest="to_day", metavar="YYYY-MM-DD", help="last replay day (with --replay)")
    p.add_argument("--resume", metavar="RUN_ID", help="resume an interrupted replay (with --replay)")
    p.add_argument("--scenario", metavar="PATH", help="run a demo/scenarios/scenario_N.json file")
    p.add_argument("--qa", metavar="QUESTION", help="ask a question (with --as-of)")
    p.add_argument("--as-of", metavar="YYYY-MM-DD", help="replay day the question is about")
    p.add_argument("--backtest", action="store_true", help="walk-forward backtest summary")
    p.add_argument("--predictor", choices=("model", "baseline"), help="one predictor only (with --backtest)")
    p.add_argument("--pending", action="store_true", help="list open HITL events waiting on a human")
    p.add_argument("--resolve", metavar="EVENT_ID", help="resolve one HITL event (with --decision, --note, --by)")
    p.add_argument("--decision", help="one of the event's allowed decisions")
    p.add_argument("--note", help="required for override, dismiss and stop")
    p.add_argument("--by", help="your name, stored with the decision")
    p.add_argument("--updates", metavar="JSON", help='analyst updates, e.g. \'{"tier": "high"}\' for override')
    p.add_argument("--demo", action="store_true", help="scripted live demo (resets the demo run)")
    p.add_argument("--run-id", help=f"run id (default {DEFAULT_RUN_ID!r}; --pending lists every run without it)")
    p.add_argument("--hitl-mode", choices=HITL_MODES, default="queue",
                   help="queue: leave HITL events for the dashboard; interactive: ask here; "
                        "auto-approve: TEST ONLY, first allowed decision that is not stop")  # fmt: skip
    p.add_argument("--no-context-strategy", action="store_true", help="turn memory's context strategy off")
    return p


def _check(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    chosen = [c for c in COMMANDS if getattr(args, c)]
    if len(chosen) != 1:
        parser.error(f"choose exactly one of {', '.join('--' + c for c in COMMANDS)}")
    args.command = chosen[0]
    args.run_id_filter = args.run_id
    args.run_id = args.run_id or DEFAULT_RUN_ID
    days = archive.replay_days()
    for name in ("day", "from_day", "to_day", "as_of"):
        value = getattr(args, name)
        if value and value not in days:
            start, end = archive.replay_window()
            parser.error(f"{value} is outside the replay window {start} to {end}")
    if args.command == "qa" and not args.as_of:
        parser.error("--qa needs --as-of")
    if args.command == "resolve" and not args.decision:
        parser.error("--resolve needs --decision")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _check(parser, args)
    if args.command in ("day", "replay", "scenario", "qa", "demo"):
        broken = archive.verify_manifest()
        if broken:
            print(f"Archive files do not match data/archive/manifest.json: {', '.join(broken)}", file=sys.stderr)
            return 3
    handler = globals()[f"cmd_{args.command}"]
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
