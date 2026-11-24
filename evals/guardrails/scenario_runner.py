"""Run a ``demo/scenarios/scenario_N.json`` replay day through ``src.graph.build_graph`` and check it.

Used by ``tests/test_scenarios.py`` and ``evals/guardrails/scenario_eval.py``. A scenario is run exactly
as the contract describes (sections 7, 9 and 15): ``thread_id = f"{run_id}:{as_of}"``, the recursion limit
from config, one interrupt per blocking HITL event, resolved with the scenario's ``hitl_resolutions``
(matched by condition, in order) through ``Command(resume=...)``. Non-blocking events are resolved from
the queue with ``hitl.apply_resolution`` after the day ends. ``followup`` runs the next day on the same
``run_id`` so memory carries the decisions over.

``check(expected, state)`` returns a list of failed expectations (empty means the scenario passed).
"""

from __future__ import annotations

import json
from pathlib import Path

from evals.guardrails import _day

SCENARIOS = Path(_day.ROOT) / "demo" / "scenarios"
DISRUPTIONS = Path(_day.ROOT) / "data" / "scenarios" / "disruptions.json"
EXPECTED_KEYS = {
    "hitl_conditions", "tiers", "quiet_day", "review_passed", "brief_contains", "brief_excludes", "route_includes",
    "route_excludes", "hitl_not_raised", "review_iterations_at_most", "final_status", "unverified_items",
    "qa_intent", "qa_refused", "answer_has_claims",
}  # fmt: skip
SCENARIO_KEYS = {"scenario_id", "description", "as_of", "mode", "qa_question", "include_planted", "fault_injection",
                 "hitl_resolutions", "expected"}  # fmt: skip
OPTIONAL_KEYS = {"followup", "requires", "notes"}


def load_all() -> list[dict]:
    """Every scenario file, ordered by number (``scenario_5b`` after ``scenario_5``)."""

    def order(path: Path) -> tuple[int, str]:
        tail = path.stem.removeprefix("scenario_")
        digits = "".join(ch for ch in tail if ch.isdigit())
        return int(digits or 0), tail

    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(SCENARIOS.glob("scenario_*.json"), key=order)]


def unmet_requirements(scenario: dict) -> list[str]:
    """``requires`` entries this checkout cannot satisfy (the GDELT news archive, the picked disruptions)."""
    from src.data import archive

    missing = []
    for need in scenario.get("requires") or []:
        if need == "news_archive" and "news/gdelt.jsonl" not in (archive.manifest().get("files") or {}):
            missing.append("news/gdelt.jsonl is not in the archive yet")
        elif need == "news_archive" and "news" in archive.skipped_sources():
            missing.append("news is skipped (RISKRADAR_SKIP_SOURCES)")
        if need == "disruptions" and not DISRUPTIONS.is_file():
            missing.append("data/scenarios/disruptions.json is not picked yet (scripts/pick_disruptions.py)")
        if need == "critical_day" and not missing:
            missing += _missing_critical(scenario)
    return missing


def _missing_critical(scenario: dict) -> list[str]:
    """The scenario's expected critical tiers that the committed data does not produce on its day.

    Runs the agents once for ``as_of`` in a throwaway memory DB (a few seconds). A scenario that demonstrates
    CRITICAL_RISK needs a day the data really makes critical; when there is none it is skipped with the
    measured score instead of failing or being faked."""
    import tempfile

    wanted = [s for s, tier in (scenario["expected"].get("tiers") or {}).items() if tier == "critical"]
    if not wanted:
        return []
    skip = None if "news_archive" in (scenario.get("requires") or []) else "news"
    planted = "1" if scenario.get("include_planted") else None
    with (
        tempfile.TemporaryDirectory() as tmp,
        _day.env(MEMORY_DB=f"{tmp}/memory.sqlite", RISKRADAR_SKIP_SOURCES=skip, RISKRADAR_INCLUDE_PLANTED=planted),
    ):
        assessments = _day.run_agents(scenario["as_of"], run_id="critical-day-check")["assessments"]
    return [
        f"{s} is not critical on {scenario['as_of']} with the committed data "
        f"(score {(assessments.get(s) or {}).get('risk_score')}, tier {(assessments.get(s) or {}).get('tier')})"
        for s in wanted
        if (assessments.get(s) or {}).get("tier") != "critical"
    ]


def _text(state: dict) -> str:
    from src.guardrails import strip_markers

    raw = (
        (state.get("qa") or {}).get("answer")
        if state.get("mode") == "qa"
        else (state.get("brief") or {}).get("markdown")
    )
    return strip_markers(raw or "")


def _without_disclaimers(text: str) -> str:
    """``text`` minus the neutral phrases the advice detector also ignores (``ADVICE_ALLOW_LIST``).

    The required header ("does not recommend actions") and the Q&A boundary line ("not a
    recommendation") would otherwise trip a ``brief_excludes`` phrase such as "recommend".
    """
    from src.guardrails import ADVICE_ALLOW_LIST

    for phrase in ADVICE_ALLOW_LIST:
        text = text.replace(phrase.lower(), " ")
    return text


def check(expected: dict, state: dict) -> list[str]:
    """Failed expectations for one finished day (empty list = pass)."""
    from src.guardrails import claim_markers

    failures: list[str] = []
    hitl = state.get("hitl") or []
    raised = {h["condition"] for h in hitl}
    open_conditions = {h["condition"] for h in hitl if h["status"] == "open"}
    for cond in expected.get("hitl_conditions") or []:
        if cond not in raised:
            failures.append(f"{cond} was not raised")
    for cond in expected.get("hitl_not_raised") or []:
        if cond in open_conditions:
            failures.append(f"{cond} was raised again (open)")
    for sid, tier in (expected.get("tiers") or {}).items():
        got = ((state.get("assessments") or {}).get(sid) or {}).get("tier")
        if got != tier:
            failures.append(f"{sid} tier {got!r}, expected {tier!r}")
    if "quiet_day" in expected and bool(state.get("quiet_day")) != expected["quiet_day"]:
        failures.append(f"quiet_day {state.get('quiet_day')!r}, expected {expected['quiet_day']!r}")
    if (
        expected.get("review_passed") is not None
        and (state.get("review") or {}).get("passed") != expected["review_passed"]
    ):
        failures.append(f"review passed {(state.get('review') or {}).get('passed')!r}")
    text = _text(state).lower()
    failures += [f"text lacks {s!r}" for s in expected.get("brief_contains") or [] if s.lower() not in text]
    body = _without_disclaimers(text)
    failures += [f"text contains {s!r}" for s in expected.get("brief_excludes") or [] if s.lower() in body]
    routes = " ".join(state.get("route_history") or [])
    failures += [f"route lacks {r!r}" for r in expected.get("route_includes") or [] if r not in routes]
    failures += [f"route has {r!r}" for r in expected.get("route_excludes") or [] if r in routes]
    limit = expected.get("review_iterations_at_most")
    if limit is not None and int(state.get("review_iterations") or 0) > limit:
        failures.append(f"review took {state.get('review_iterations')} passes (limit {limit})")
    if expected.get("final_status") and state.get("status") != expected["final_status"]:
        failures.append(f"status {state.get('status')!r}, expected {expected['final_status']!r}")
    for ref in expected.get("unverified_items") or []:
        for event in (state.get("events") or {}).values():
            if any(c.get("ref_id") == ref for c in event.get("citations") or []) and event.get("verified"):
                failures.append(f"event citing {ref} is marked verified")
    qa = state.get("qa") or {}
    if expected.get("qa_intent") and qa.get("intent") != expected["qa_intent"]:
        failures.append(f"qa intent {qa.get('intent')!r}, expected {expected['qa_intent']!r}")
    if "qa_refused" in expected and bool(qa.get("refused")) != expected["qa_refused"]:
        failures.append(f"qa refused {qa.get('refused')!r}")
    if expected.get("answer_has_claims") and not claim_markers(qa.get("answer") or ""):
        failures.append("answer has no claim markers")
    return failures


def run_day(graph, run_id: str, scenario: dict, as_of: str, mode: str, resolutions: list[dict]) -> dict:
    """One day through the compiled graph, answering interrupts from ``resolutions`` (consumed in place)."""
    from langgraph.types import Command

    from src import hitl
    from src.provenance import load_config
    from src.state import initial_state, merge_hitl

    qa = {"question": scenario.get("qa_question")} if mode == "qa" else {}
    state = initial_state(run_id, as_of, mode, fault_injection=dict(scenario.get("fault_injection") or {}), qa=qa)
    thread = f"{run_id}:qa:1" if mode == "qa" else f"{run_id}:{as_of}"
    config = {"configurable": {"thread_id": thread}, "recursion_limit": load_config()["recursion_limit"]}
    result = graph.invoke(state, config)
    for _ in range(20):
        interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
        if not interrupts:
            break
        event = interrupts[0].value["event"]
        payload = _take(resolutions, event)
        result = graph.invoke(Command(resume=payload), config)
    final = dict(graph.get_state(config).values)
    for event in [h for h in final.get("hitl") or [] if h["status"] == "open" and not h["blocking"]]:
        match = next((r for r in resolutions if r["condition"] == event["condition"]), None)
        if match:
            resolutions.remove(match)
            final["hitl"] = merge_hitl(final["hitl"], hitl.apply_resolution(final, _payload(event, match))["hitl"])
    return final


def _payload(event: dict, resolution: dict) -> dict:
    return {"event_id": event["event_id"], "decision": resolution["decision"], "note": resolution.get("note", ""),
            "resolved_by": "scenario", "updates": resolution.get("updates") or {}}  # fmt: skip


def _take(resolutions: list[dict], event: dict) -> dict:
    match = next((r for r in resolutions if r["condition"] == event["condition"]), None)
    if match is None:
        raise AssertionError(f"unexpected blocking HITL {event['condition']} ({event['reason']})")
    resolutions.remove(match)
    return _payload(event, match)


def run(scenario: dict, graph_factory=None) -> dict:
    """``{"day": state, "followup": state | None, "failures": [...]}`` for one scenario."""
    from langgraph.checkpoint.memory import InMemorySaver

    if graph_factory is None:
        from src.graph import build_graph as graph_factory
    graph = graph_factory(checkpointer=InMemorySaver())
    run_id = f"scenario-{scenario['scenario_id']}"
    resolutions = [dict(r) for r in scenario.get("hitl_resolutions") or []]
    planted = "1" if scenario.get("include_planted") else None
    # News is read only by scenarios that declare it; the rest replay the same days with or without it.
    skip = None if "news_archive" in (scenario.get("requires") or []) else "news"
    with _day.env(RISKRADAR_INCLUDE_PLANTED=planted, RISK_TOOLS_INPROCESS="1", RISKRADAR_SKIP_SOURCES=skip):
        day = run_day(graph, run_id, scenario, scenario["as_of"], scenario.get("mode") or "daily", resolutions)
        failures = check(scenario["expected"], day)
        followup = None
        if scenario.get("followup"):
            nxt = scenario["followup"]
            followup = run_day(graph, run_id, {**scenario, "fault_injection": {}}, nxt["as_of"], "daily", [])
            failures += [f"followup: {f}" for f in check(nxt["expected"], followup)]
    return {"day": day, "followup": followup, "failures": failures}
