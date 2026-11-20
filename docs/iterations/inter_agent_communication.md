# Iterations: inter-agent communication (Juee)

## 1. A lint autofix silently broke MCP / in-process parity

**What failed.** `tests/test_risk_tools.py::test_mcp_stdio_matches_inprocess`, and the parity part of `evals/comms/provenance_eval.py`.

Running `ruff check --fix` applied rule PYI041, which rewrites the tool annotations `int | float` to `float` ("`int` is implied"). For Python that is fine. For the MCP server it is not: FastMCP validates arguments with pydantic, and a `float` field turns `1200` into `1200.0`. The tool echoes its `inputs`, so the stdio path returned `{"on_hand_units": 1200.0, ...}` while the in-process path returned `{"on_hand_units": 1200, ...}`. Review re-runs a claim from its recorded `inputs`, so the two paths must agree exactly.

```
>           assert a == b, case["id"]
E           assert {'value': 18....f_cover', ...} == {'value': 18....f_cover', ...}
```

**What changed** (commit `ff8d180`). The `int | float` annotations were restored, PYI041 is ignored in `pyproject.toml` with the reason written next to it, and type errors in the tools now raise `TypeError` (still surfaced as `ToolError`).

**Metric, before → after** (`parity_failures` on the 21 hand-computed cases, with the autofix applied vs current code):

| | Cases compared | Mismatches |
| --- | --- | --- |
| Before (PYI041 rewrite) | 21 | **19**: every numeric tool except `count_items` and `compare` |
| After | 21 (181 with the Risk agent's calls) | **0** |

**How to see the old behaviour.** Re-apply the rewrite (`int | float` → `float` in `src/tools/formulas.py`) and run `pytest tests/test_risk_tools.py -k mcp`.

**Lesson.** A type annotation is part of the wire contract once a tool is served over MCP. The parity test is what made this visible: the in-process tests alone would have passed.

## 2. The eval's parity check read the wrong inventory file

**What failed.** Running `parity_failures` on its own raised `FileNotFoundError` for `data/synthetic/inventory.csv`. The `what_if_delay` hand case needs `tests/fixtures/inventory_mini.csv`. The full eval had only passed because the fixture day's inventory file happened to contain the same S04 row.

**What changed** (commit `a91e6d0`). The parity check now sets the hand-case inventory fixture before any MCP session starts (the stdio server reads its environment only once, at start) and restores the previous value afterwards.

**Metric, before → after.** The parity check errored when run standalone; it now runs standalone and inside the full eval, with 0 mismatches either way.
