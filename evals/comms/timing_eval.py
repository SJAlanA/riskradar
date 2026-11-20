"""Communication costs: tool calls and provenance per day, MCP vs in-process latency, parallel vs sequential.

    python -m evals.comms.timing_eval

* Tool calls per day / provenance records per supplier: the Risk agent on the fixture day.
* MCP stdio vs in-process latency: ``N_CALLS`` ``risk_score`` calls each way after one warm-up call,
  plus the one-off cost of starting the stdio server.
* Parallel vs sequential branches: a throwaway ``StateGraph(RiskRadarState)`` with two stub branches
  that each wait ``BRANCH_WORK_S`` (standing in for I/O-bound work such as LLM and archive calls), run as
  the contract's fork/join and as a chain. The real branches are timed at integration (node_log).

Writes ``evals/results/comms_timing.json``.
"""

import copy
import json
import os
import statistics
import time

from evals.comms.provenance_eval import FIXTURE, RESULTS, run_meta

N_CALLS = 200
BRANCH_WORK_S = 0.3
REPEATS = 5
SCORE_ARGS = {"p_late": 0.62, "event_severity": 4, "match_confidence": 0.9, "days_of_cover": 4.0, "single_source": True}


def per_day_counts() -> dict:
    from src.agents import risk
    from src.state import initial_state
    from src.tools import risk_client

    fixture = json.loads(FIXTURE.read_text())
    os.environ.setdefault("RISKRADAR_INVENTORY_CSV", fixture["inventory_csv"])
    day = {k: copy.deepcopy(fixture[k]) for k in ("events", "event_status", "matches", "predictions")}
    before = len(risk_client.CALL_LOG)
    out = risk.run(initial_state(fixture["run_id"], fixture["as_of"], **day))
    calls = risk_client.CALL_LOG[before:]
    by_tool: dict[str, int] = {}
    for call in calls:
        by_tool[call["tool"]] = by_tool.get(call["tool"], 0) + 1
    return {
        "tool_calls_per_day": len(calls),
        "tool_calls_by_tool": by_tool,
        "suppliers_scored": len(out["assessments"]),
        "provenance_records_per_supplier": sorted({len(a["claim_ids"]) for a in out["assessments"].values()}),
        "hitl_events_raised": len(out["hitl"]),
    }


def _time_calls(mode: str) -> list[float]:
    from src.tools import risk_client

    os.environ["RISK_TOOLS_INPROCESS"] = mode
    risk_client.call_tool("risk_score", **SCORE_ARGS)  # warm-up (starts the server for MCP)
    samples = []
    for _ in range(N_CALLS):
        started = time.perf_counter()
        risk_client.call_tool("risk_score", **SCORE_ARGS)
        samples.append((time.perf_counter() - started) * 1000)
    return samples


def latency() -> dict:
    from src.tools import risk_client

    def summary(samples: list[float]) -> dict:
        ordered = sorted(samples)
        return {
            "mean_ms": round(statistics.mean(samples), 3),
            "p50_ms": round(ordered[len(ordered) // 2], 3),
            "p95_ms": round(ordered[int(len(ordered) * 0.95)], 3),
        }

    inprocess = _time_calls("1")
    risk_client.shutdown()
    started = time.perf_counter()
    os.environ["RISK_TOOLS_INPROCESS"] = "0"
    risk_client.call_tool("risk_tier", score=50)
    startup_ms = (time.perf_counter() - started) * 1000
    try:
        mcp = _time_calls("0")
    finally:
        risk_client.shutdown()
        os.environ["RISK_TOOLS_INPROCESS"] = "1"
    return {
        "calls_each": N_CALLS,
        "inprocess": summary(inprocess),
        "mcp_stdio": summary(mcp),
        "mcp_server_startup_ms": round(startup_ms, 1),
    }


def branches() -> dict:
    from langgraph.graph import END, START, StateGraph

    from src.state import RiskRadarState, initial_state

    def intel(state):
        time.sleep(BRANCH_WORK_S)
        return {"events": {"E-00000001": {"event_id": "E-00000001", "as_of": state["as_of"], "revision": 0}}}

    def prediction(state):
        time.sleep(BRANCH_WORK_S)
        return {"predictions": {"S04": {"supplier_id": "S04", "as_of": state["as_of"], "p_late": 0.4, "revision": 0}}}

    def build(parallel: bool):
        graph = StateGraph(RiskRadarState)
        graph.add_node("intel", intel)
        graph.add_node("prediction", prediction)
        graph.add_node("branch_join", lambda state: {})
        if parallel:
            graph.add_edge(START, "intel")
            graph.add_edge(START, "prediction")
            graph.add_edge(["intel", "prediction"], "branch_join")
        else:
            graph.add_edge(START, "intel")
            graph.add_edge("intel", "prediction")
            graph.add_edge("prediction", "branch_join")
        graph.add_edge("branch_join", END)
        return graph.compile()

    timings = {}
    for label, parallel in (("parallel", True), ("sequential", False)):
        graph, runs = build(parallel), []
        for _ in range(REPEATS):
            started = time.perf_counter()
            out = graph.invoke(initial_state("timing", "2026-08-03"))
            runs.append((time.perf_counter() - started) * 1000)
            assert out["events"] and out["predictions"]
        timings[label] = {"median_ms": round(statistics.median(runs), 1), "runs": REPEATS}
    timings["branch_work_s_each"] = BRANCH_WORK_S
    timings["speedup"] = round(timings["sequential"]["median_ms"] / timings["parallel"]["median_ms"], 2)
    return timings


def main() -> None:
    os.environ.setdefault("RISKRADAR_OFFLINE", "1")
    os.environ["RISK_TOOLS_INPROCESS"] = "1"
    result = {
        **run_meta(),
        "input": "fixture day + stub branches (real branch timing at integration)",
        "metrics": {"per_day": per_day_counts(), "latency": latency(), "branches": branches()},
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "comms_timing.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result["metrics"], indent=2))


if __name__ == "__main__":
    main()
