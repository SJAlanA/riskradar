"""Replay frozen archive days with crash recovery and an independent HITL queue."""

from collections.abc import Callable

from langgraph.types import Command

from src import hitl, memory
from src.data.archive import replay_days
from src.provenance import load_config
from src.state import initial_state


def _run_thread(graph, state: dict, resolver: Callable | None, resume: bool) -> dict:
    thread = f"{state['run_id']}:{state['as_of']}"
    config = {"configurable": {"thread_id": thread}, "recursion_limit": load_config()["recursion_limit"]}
    snapshot = graph.get_state(config)
    if snapshot.values and not snapshot.next:
        if resume:
            return dict(snapshot.values)
        graph.checkpointer.delete_thread(thread)
        snapshot = graph.get_state(config)
    if not snapshot.interrupts:
        graph.invoke(None if snapshot.next else state, config)
        snapshot = graph.get_state(config)
    while snapshot.interrupts and resolver:
        payload = resolver(snapshot.interrupts[0].value)
        if payload is None:
            break
        graph.invoke(Command(resume=payload), config)
        snapshot = graph.get_state(config)
    final = dict(snapshot.values)
    if snapshot.interrupts:
        pending = snapshot.interrupts[0].value["event"]
        events = {h["event_id"]: h for h in final.get("hitl", [])}
        events.setdefault(pending["event_id"], {**pending, "status": "open"})
        final.update(status="awaiting_human", hitl=list(events.values()))
    return final


def run_replay(
    run_id: str,
    start: str | None = None,
    end: str | None = None,
    *,
    resume: bool = False,
    hitl_mode: str = "queue",
    context_strategy: bool = True,
    resolver: Callable[[dict], dict | None] | None = None,
    graph=None,
    on_day: Callable[[dict], None] | None = None,
) -> list[dict]:
    """Run or resume the requested days, retaining completed and human-paused checkpoints."""
    if hitl_mode not in {"queue", "auto-approve", "interactive"}:
        raise ValueError(f"Unknown HITL mode: {hitl_mode}")
    if resolver is None and hitl_mode == "auto-approve":
        resolver = lambda request: hitl.auto_approve_payload(request["event"])
    if resolver is None and hitl_mode == "interactive":
        from run import resolver_for

        resolver = resolver_for(hitl_mode)

    days = replay_days()
    stored = memory.replay_window(run_id) if resume else None
    lo, hi = stored or (days[0], days[-1])
    days = [day for day in days if (start or lo) <= day <= (end or hi)]
    if not days:
        raise ValueError("No archived days in the requested replay range")
    if not stored:
        memory.save_replay_window(run_id, days[0], days[-1])
    if resume:
        print(memory.resume_summary(run_id), flush=True)
        known = {row["as_of"] for row in memory.list_runs() if row["run_id"] == run_id}
        days = [day for day in days if day not in known]

    saver = None
    if graph is None and days:
        from src.graph import build_graph

        saver = memory.get_checkpointer()
    finals = []
    try:
        if saver is not None:
            graph = build_graph(checkpointer=saver, context_strategy=context_strategy)
        for day in days:
            state = _run_thread(graph, initial_state(run_id, day, context_strategy=context_strategy), resolver, resume)
            # A real finalize writes richer results. A paused thread has not run finalize at all.
            if state.get("status") == "awaiting_human" or not state.get("outputs"):
                memory.save_day(run_id, day, state)
            finals.append(state)
            if on_day is not None:
                on_day(state)
    finally:
        if saver is not None:
            saver.conn.close()
    return finals
