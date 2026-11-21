# STUB: owned by Iris
"""Minimal stand-in for Iris's replay runner (contract sections 11, 14); her real module replaces it.

Runs the replay days in order through one compiled graph. A day that waits on a human stays in the
queue and the replay moves on (contract section 7). ``resume=True`` skips days ``memory.list_runs``
already has for this run.
"""

from collections.abc import Callable

from src import memory
from src.data import archive
from src.state import initial_state


def run_replay(
    run_id: str,
    start: str | None = None,
    end: str | None = None,
    *,
    resolver: Callable[[dict], dict | None] | None = None,
    context_strategy: bool = True,
    resume: bool = False,
    graph=None,
    on_day: Callable[[dict], None] | None = None,
) -> list[dict]:
    """Final state of every day run; ``on_day(state)`` is called after each day (the CLI prints a line)."""
    from src.graph import build_graph, run_day

    graph = graph or build_graph(checkpointer=memory.get_checkpointer(), context_strategy=context_strategy)
    done = {r["as_of"] for r in memory.list_runs() if r["run_id"] == run_id} if resume else set()
    days = [d for d in archive.replay_days() if (start or d) <= d <= (end or d) and d not in done]
    finals = []
    for day in days:
        state = run_day(graph, initial_state(run_id, day, context_strategy=context_strategy), resolver)
        finals.append(state)
        if on_day:
            on_day(state)
    return finals
