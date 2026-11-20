"""A throwaway LangGraph graph proves the reducers work in a real parallel superstep (not src/graph.py)."""

import pytest
from langgraph.errors import InvalidUpdateError
from langgraph.graph import END, START, StateGraph

from src.state import RiskRadarState, initial_state

DAY = "2026-08-03"


def intel(state):
    return {
        "events": {
            "E-00000001": {
                "event_id": "E-00000001",
                "as_of": DAY,
                "revision": state["revision"],
                "citations": [],
                "severity": 3,
                "confidence": 0.9,
            }
        },
        "handoffs": [
            {
                "from_agent": "intelligence",
                "to_agent": "orchestrator",
                "kind": "handoff",
                "reason": "events",
                "payload": {},
            }
        ],
    }


def prediction(state):
    return {
        "predictions": {"S04": {"supplier_id": "S04", "as_of": DAY, "p_late": 0.4, "revision": state["revision"]}},
        "provenance": {"C-p": {"claim_id": "C-p", "value": 0.4, "as_of": DAY, "revision": state["revision"]}},
        "handoffs": [
            {
                "from_agent": "prediction",
                "to_agent": "orchestrator",
                "kind": "handoff",
                "reason": "predictions",
                "payload": {},
            }
        ],
    }


def build(*nodes):
    graph = StateGraph(RiskRadarState)
    for name, fn in nodes:
        graph.add_node(name, fn)
        graph.add_edge(START, name)
    graph.add_node("join", lambda state: {})
    graph.add_edge([name for name, _ in nodes], "join")
    graph.add_edge("join", END)
    return graph.compile()


def test_parallel_branches_merge_in_one_superstep():
    out = build(("intel", intel), ("prediction", prediction)).invoke(initial_state("r1", DAY))
    assert list(out["events"]) == ["E-00000001"]
    assert list(out["predictions"]) == ["S04"] and list(out["provenance"]) == ["C-p"]
    assert sorted(m["from_agent"] for m in out["handoffs"]) == ["intelligence", "prediction"]


def test_parallel_writes_to_a_key_without_reducer_raise():
    def a(state):
        return {"status": "intel"}

    def b(state):
        return {"status": "predicting"}

    with pytest.raises(InvalidUpdateError):
        build(("a", a), ("b", b)).invoke(initial_state("r1", DAY))
