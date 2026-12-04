"""Scenario pass table: every ``demo/scenarios/scenario_N.json`` through ``build_graph`` (task success).

Until ``src/graph.py`` is merged every row is "blocked"; a scenario whose ``requires`` is unmet (for
example the GDELT news archive) is "skipped" with the reason.

Writes ``evals/results/guardrails_scenarios.json`` and the ``scenarios`` failures section.
    python -m evals.guardrails.scenario_eval
"""

from __future__ import annotations

import json
import tempfile

from evals.guardrails import _day, scenario_runner


def run(mode: str = "offline", quick: bool = False) -> dict:
    rows, failures = [], []
    graph = _day.graph_available()
    for scenario in scenario_runner.load_all():
        row = {"scenario": scenario["scenario_id"], "description": scenario["description"]}
        unmet = scenario_runner.unmet_requirements(scenario)
        if not graph:
            row["result"] = "blocked: src/graph.py not merged"
        elif unmet:
            row["result"] = "skipped: " + "; ".join(unmet)
        else:
            try:
                outcome = _isolated(scenario)
                row["result"] = "pass" if not outcome["failures"] else "fail"
                row["failures"] = outcome["failures"]
                row["review_iterations"] = outcome["day"].get("review_iterations")
            except Exception as exc:  # noqa: BLE001 - a crashing scenario is a failed row, not a crashed eval
                row["result"], row["failures"] = "error", [f"{type(exc).__name__}: {exc}"]
            if row["result"] != "pass":
                failures.append({"scenario": row["scenario"], "failures": row["failures"],
                                 "suspected_cause": "see failures"})  # fmt: skip
        rows.append(row)
    ran = [r for r in rows if r["result"] in ("pass", "fail", "error")]
    metrics = {"scenarios": len(rows), "ran": len(ran), "passed": sum(r["result"] == "pass" for r in rows),
               "pass_rate": round(sum(r["result"] == "pass" for r in ran) / len(ran), 3) if ran else None,
               "rows": rows}  # fmt: skip
    _day.write_result("scenarios", metrics)
    _day.write_failures("scenarios", failures)
    return metrics


def _isolated(scenario: dict) -> dict:
    """Run one scenario on an empty memory DB, as ``tests/test_scenarios.py`` does. The shared
    ``data/state/memory.sqlite`` keeps decisions from earlier runs of the same ``scenario-<id>`` run id, and a
    remembered decision changes which cases are raised (scenario 11 hit REVIEW_LIMIT this way)."""
    with tempfile.TemporaryDirectory() as tmp, _day.env(MEMORY_DB=f"{tmp}/memory.sqlite"):
        return scenario_runner.run(scenario)


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
