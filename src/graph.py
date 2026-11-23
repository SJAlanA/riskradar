"""The Risk Radar LangGraph (contract section 7). Owner: Ishitha.

Hub and spoke with one parallel fork::

    orchestrator ─┬─> intel_dispatch ─Send x4─> intel_one ─> intel_aggregate ─┐
                  └─> prediction ─────────────────────────────────────────────┴─> branch_join ─> orchestrator
    orchestrator ─> risk | briefing | qa | review | human_review ─> orchestrator
    orchestrator ─> finalize ─> END

Every node is wrapped (``_wrap``): it appends ``node_log``, turns an exception into an ``errors`` entry
(the orchestrator then ends the day ``escalated`` and the replay carries on), re-raises
``SimulatedCrash`` and LangGraph's interrupt signal, and implements the ``crash_before`` fault hook.

``human_review`` and ``finalize`` live here because they are graph plumbing, not agents. The helpers at
the bottom (``day_config``, ``run_day``, ``pending``, ``resolve``) are shared by ``run.py``, the dashboard
and the tests so every path resumes a paused day with the same ``Command(resume=...)`` payload.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt

from src import hitl, memory
from src.agents import briefing, intelligence, orchestrator, prediction, qa, review, risk
from src.brief.render import render_outputs
from src.messages import info
from src.provenance import load_config
from src.security import redact_secrets
from src.state import RiskRadarState

NODES = ("orchestrator", "intel_dispatch", "intel_one", "intel_aggregate", "prediction", "branch_join", "risk",
         "briefing", "qa", "review", "human_review", "finalize")  # fmt: skip
AGENT_NODES = ("risk", "briefing", "qa", "review", "human_review")  # each returns to the orchestrator
#: What a failed orchestrator-owned node must still write so the day cannot loop or stay open.
_FAILSAFE = {"orchestrator": {"next_agent": "finalize", "status": "escalated"}, "finalize": {"status": "escalated"}}


class SimulatedCrash(RuntimeError):
    """Raised by the ``crash_before`` fault hook to simulate a killed process (never caught by the wrapper)."""


# --------------------------------------------------------------------------- node wrapper


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _wrap(name: str, fn: Callable[[dict], dict | None]) -> Callable[[dict], dict]:
    def node(state: dict) -> dict:
        if (state.get("fault_injection") or {}).get("crash_before") == name:
            raise SimulatedCrash(f"crash_before {name} (fault injection)")
        started = time.perf_counter()
        try:
            out, ok = dict(fn(state) or {}), True
        except (SimulatedCrash, GraphBubbleUp):
            raise
        except Exception as exc:  # noqa: BLE001 - any agent failure ends the day, never the replay
            error = redact_secrets(f"{type(exc).__name__}: {exc}")
            out = {"errors": [{"node": name, "as_of": state.get("as_of"), "error": error, "at": _now()}],
                   **_FAILSAFE.get(name, {})}  # fmt: skip
            ok = False
        ms = int((time.perf_counter() - started) * 1000)
        out["node_log"] = [*(out.get("node_log") or []), {"node": name, "as_of": state.get("as_of"), "ms": ms,
                                                          "ok": ok}]  # fmt: skip
        return out

    node.__name__ = name
    return node


# --------------------------------------------------------------------------- human_review and finalize


def human_review(state: dict) -> dict:
    """Pause on the oldest blocking open HITL event and apply the analyst's resolution.

    A payload that ``apply_resolution`` rejects (decision not allowed, missing note) pauses again with
    the same event and an ``error`` message, so a bad click never crashes or ends the day.
    """
    pending = hitl.open_blocking(state)
    if not pending:
        return {}
    event, error = pending[0], None
    while True:
        request = {"type": "hitl", "event": event}
        if error:
            request["error"] = error
        payload = interrupt(request)
        try:
            return hitl.apply_resolution(state, dict(payload or {}))
        except hitl.HITLError as exc:
            error = str(exc)


def _carried_forward(state: dict) -> dict:
    """Quiet day: yesterday's assessments restamped with today's ``as_of`` and their origin."""
    previous = state.get("previous") or {}
    return {sid: {**a, "as_of": state["as_of"], "carried_forward_from": previous.get("as_of")}
            for sid, a in (previous.get("assessments") or {}).items()}  # fmt: skip


def _final_status(state: dict) -> str:
    if state.get("status") == "escalated":
        return "escalated"
    return "quiet" if state.get("quiet_day") else "complete"


def _headline(assessments: dict) -> str:
    flagged = sorted(sid for sid, a in assessments.items() if a.get("tier") in ("high", "critical"))
    return f"{len(flagged)} suppliers at high or critical" + (f": {', '.join(flagged)}" if flagged else "")


def finalize(state: dict) -> dict:
    """Set the final ``status``, write outputs and store the day in memory (daily mode)."""
    status = _final_status(state)
    if state.get("mode") == "qa":
        return {"status": status, "outputs": {}}
    carried = _carried_forward(state) if status == "quiet" else {}
    provenance = dict(state.get("provenance") or {})
    if carried:
        provenance = {**((state.get("previous") or {}).get("provenance") or {}), **provenance}
    # Node updates apply only after this node returns, so the renderer and memory get the merged state.
    merged = {**state, "status": status, "assessments": {**(state.get("assessments") or {}), **carried},
              "provenance": provenance}  # fmt: skip
    outputs = render_outputs(merged)
    run_id, as_of = state["run_id"], state["as_of"]
    memory.record_alerts(run_id, merged["assessments"], as_of)
    memory.save_day(run_id, as_of, {
        "status": status, "assessments": merged["assessments"], "predictions": state.get("predictions") or {},
        "provenance": provenance, "brief": state.get("brief") or {}, "hitl": state.get("hitl") or [],
        "headline": _headline(merged["assessments"]), "review_iterations": state.get("review_iterations") or 0,
        "route_history": state.get("route_history") or [],
        "model_version": next((p.get("model_version") for p in (state.get("predictions") or {}).values()), None),
    })  # fmt: skip
    out = {"status": status, "outputs": outputs, **info("finalize", "orchestrator", f"day ended {status}")}
    if carried:
        out["assessments"] = carried
    return out


# --------------------------------------------------------------------------- build


def _next(state: dict) -> str | list[str]:
    return state["next_agent"]


def build_graph(checkpointer=None, context_strategy: bool = True):
    """The compiled day graph. ``context_strategy`` is the default for states that do not set it."""
    graph = StateGraph(RiskRadarState)

    def start(state: dict) -> dict:
        update = orchestrator.run(state)
        if "context_strategy" not in state:
            update["context_strategy"] = context_strategy
        return update

    for name, fn in (
        ("orchestrator", start),
        ("intel_dispatch", lambda state: {}),
        ("intel_one", intelligence.run_one),
        ("intel_aggregate", intelligence.aggregate),
        ("prediction", prediction.run),
        ("branch_join", lambda state: {}),
        ("risk", risk.run),
        ("briefing", briefing.run),
        ("qa", qa.run),
        ("review", review.run),
        ("human_review", human_review),
        ("finalize", finalize),
    ):
        graph.add_node(name, _wrap(name, fn))

    graph.set_entry_point("orchestrator")
    targets = ["intel_dispatch", "prediction", "risk", "briefing", "qa", "review", "human_review", "finalize"]
    graph.add_conditional_edges("orchestrator", _next, targets)
    graph.add_conditional_edges("intel_dispatch", intelligence.dispatch, ["intel_one"])
    graph.add_edge("intel_one", "intel_aggregate")
    graph.add_edge(["intel_aggregate", "prediction"], "branch_join")  # wait for both branches
    graph.add_edge("branch_join", "orchestrator")
    for name in AGENT_NODES:
        graph.add_edge(name, "orchestrator")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer)


# --------------------------------------------------------------------------- running and resuming days


def thread_id(run_id: str, as_of: str, mode: str = "daily", n: int = 1) -> str:
    """``f"{run_id}:{as_of}"`` for a day, ``f"{run_id}:qa:{n}"`` for a question (contract section 7)."""
    return f"{run_id}:qa:{n}" if mode == "qa" else f"{run_id}:{as_of}"


def day_config(thread: str) -> dict:
    return {"configurable": {"thread_id": thread}, "recursion_limit": load_config()["recursion_limit"]}


def _interrupt_of(result) -> dict | None:
    interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
    return interrupts[0].value if interrupts else None


def threads(graph, prefix: str = "") -> list[str]:
    """Every thread id in the checkpointer that starts with ``prefix``."""
    saver = graph.checkpointer
    if isinstance(saver, SqliteSaver):
        # Ids only: list(None) would deserialise every checkpoint of every thread (hundreds of MB
        # after a full replay) just to read their thread ids.
        with saver.lock:
            saver.setup()
            found = {row[0] for row in saver.conn.execute("SELECT DISTINCT thread_id FROM checkpoints")}
    elif isinstance(saver, InMemorySaver):
        found = {t for t, namespaces in saver.storage.items() if any(namespaces.values())}
    else:
        # Materialise first: a saver may hold its lock while list() is iterated, so calling get_state
        # inside that loop would deadlock.
        found = {c.config["configurable"]["thread_id"] for c in list(saver.list(None))}
    return sorted(t for t in found if t.startswith(prefix))


def reset_run(graph, run_id: str) -> None:
    """Delete every checkpoint thread of ``run_id`` (the demo starts from a clean slate)."""
    for thread in threads(graph, f"{run_id}:"):
        graph.checkpointer.delete_thread(thread)


def next_qa_number(graph, run_id: str) -> int:
    """The ``n`` for the next ``f"{run_id}:qa:{n}"`` thread."""
    used = [int(t.rsplit(":", 1)[1]) for t in threads(graph, f"{run_id}:qa:") if t.rsplit(":", 1)[1].isdigit()]
    return max(used, default=0) + 1


def run_day(graph, state: dict, resolver: Callable[[dict], dict | None] | None = None, n: int = 1) -> dict:
    """Run one day (or question) until it finishes or waits on a human.

    ``resolver(request)`` gets the interrupt request (``{"type", "event", "error"?}``) and returns a resume
    payload, or ``None`` to leave the event in the queue (the day stays ``awaiting_human`` in the checkpoint
    and the caller moves on). An existing thread is handled first: a day waiting on a human is returned as
    it is, a day stopped mid-run (a crash) resumes from its checkpoint, and a finished day is run again
    from scratch.
    """
    config = day_config(thread_id(state["run_id"], state["as_of"], state.get("mode") or "daily", n))
    snapshot = graph.get_state(config)
    if snapshot.values and snapshot.next:
        waiting = [i.value for t in snapshot.tasks for i in t.interrupts]
        result = {"__interrupt__": snapshot.interrupts} if waiting else graph.invoke(None, config)
    else:
        if snapshot.values:
            graph.checkpointer.delete_thread(config["configurable"]["thread_id"])
        result = graph.invoke(state, config)
    while (request := _interrupt_of(result)) and resolver:
        payload = resolver(request)
        if payload is None:
            break
        result = graph.invoke(Command(resume=payload), config)
    return dict(graph.get_state(config).values)


def pending(graph, run_id: str | None = None) -> list[dict]:
    """Every paused thread: ``[{"thread_id", "event", "error"?}]`` for the event it waits on."""
    found = []
    for thread in threads(graph, f"{run_id}:" if run_id else ""):
        snapshot = graph.get_state({"configurable": {"thread_id": thread}})
        for task in snapshot.tasks:
            for request in task.interrupts:
                found.append({"thread_id": thread, **request.value})
    return sorted(found, key=lambda p: (p["event"]["as_of"], p["event"]["event_id"]))


def find_open(graph, event_id: str) -> tuple[str, dict] | None:
    """``(thread_id, event)`` for an open HITL event anywhere in the checkpointer, or ``None``."""
    for thread in threads(graph):
        values = graph.get_state({"configurable": {"thread_id": thread}}).values or {}
        for event in values.get("hitl") or []:
            if event["event_id"] == event_id and event["status"] == "open":
                return thread, event
    return None


def resolve(graph, thread: str, payload: dict) -> dict:
    """Resolve one open event on ``thread``: ``{"ok", "error", "state", "waiting"}``.

    A paused day resumes with ``Command(resume=payload)``; a rejected payload leaves it paused and returns
    the reason in ``error``. A non-blocking event on a finished day (an injection to acknowledge) is
    resolved in place without re-running the day.
    """
    config = day_config(thread)
    snapshot = graph.get_state(config)
    if not snapshot.next:
        try:
            out = hitl.apply_resolution(dict(snapshot.values), payload)
        except hitl.HITLError as exc:
            return {"ok": False, "error": str(exc), "state": dict(snapshot.values), "waiting": None}
        graph.update_state(config, {"hitl": out["hitl"]}, as_node="finalize")
        return {"ok": True, "error": None, "state": dict(graph.get_state(config).values), "waiting": None}
    result = graph.invoke(Command(resume=payload), config)
    request = _interrupt_of(result)
    error = request.get("error") if request and request["event"]["event_id"] == payload.get("event_id") else None
    state = dict(graph.get_state(config).values)
    return {"ok": error is None, "error": error, "state": state, "waiting": request["event"] if request else None}
