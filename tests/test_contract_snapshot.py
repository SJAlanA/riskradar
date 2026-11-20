"""Contract guard: fails if a state key, TypedDict field, HITL condition, tool argument or shared function
signature is renamed or removed.

Adding something (an optional field, a new tool) also fails until the snapshot is regenerated in the same PR:

    UPDATE_CONTRACT_SNAPSHOT=1 pytest tests/test_contract_snapshot.py

Removals and renames need the contract-change process in docs/DESIGN.md ("How to change a contract").
"""

import inspect
import json
import os
import typing
from pathlib import Path

from src import hitl, llm, messages, provenance, state
from src.tools.formulas import TOOLS

SNAPSHOT = Path(__file__).with_name("contract_snapshot.json")
TYPED_DICTS = (
    "SourceRef",
    "Provenance",
    "Event",
    "SupplierMatch",
    "Prediction",
    "RiskAssessment",
    "HITLEvent",
    "AgentMessage",
    "RiskRadarState",
)
FUNCTIONS = {
    "state": ("initial_state",),
    "messages": ("handoff", "send_back", "escalate", "info", "latest_for", "send_backs_for"),
    "llm": ("is_offline", "load_prompt", "invoke", "estimate_tokens"),
    "provenance": (
        "load_config",
        "load_suppliers",
        "make_claim_id",
        "source_ref",
        "record",
        "direct_input_record",
        "format_value",
        "lookup_claim",
    ),
}
MODULES = {"state": state, "messages": messages, "llm": llm, "provenance": provenance}


def _reducer(annotation) -> str | None:
    meta = getattr(annotation, "__metadata__", ())
    return getattr(meta[0], "__name__", None) if meta else None


def current_contract() -> dict:
    hints = typing.get_type_hints(state.RiskRadarState, include_extras=True)
    return {
        "state_keys": {key: _reducer(ann) for key, ann in hints.items()},
        "typed_dicts": {name: sorted(getattr(state, name).__annotations__) for name in TYPED_DICTS},
        "hitl_conditions": list(hitl.CONDITIONS),
        "agent_output_keys": {agent: list(keys) for agent, keys in state.AGENT_OUTPUT_KEYS.items()},
        "tools": {name: list(inspect.signature(fn).parameters) for name, fn in TOOLS.items()},
        "functions": {
            f"{mod}.{fn}": list(inspect.signature(getattr(MODULES[mod], fn)).parameters)
            for mod, fns in FUNCTIONS.items()
            for fn in fns
        },
    }


def _flatten(obj, prefix="") -> set[str]:
    if isinstance(obj, dict):
        return {p for k, v in obj.items() for p in _flatten(v, f"{prefix}{k}/")} | {prefix.rstrip("/")}
    if isinstance(obj, list):
        return {f"{prefix}{x}" for x in obj} | {prefix.rstrip("/")}
    return {f"{prefix}{obj}"}


def test_contract_matches_snapshot():
    current = current_contract()
    if os.environ.get("UPDATE_CONTRACT_SNAPSHOT") == "1":
        SNAPSHOT.write_text(json.dumps(current, indent=2) + "\n")
    saved = json.loads(SNAPSHOT.read_text())
    removed = sorted(_flatten(saved) - _flatten(current))
    added = sorted(_flatten(current) - _flatten(saved))
    assert not removed, f"Contract items renamed or removed (not allowed without a contract change): {removed}"
    assert not added, (
        "Contract items added; regenerate the snapshot in this PR with "
        f"UPDATE_CONTRACT_SNAPSHOT=1 pytest tests/test_contract_snapshot.py: {added}"
    )
    assert current == saved, "Contract order changed; regenerate the snapshot"
