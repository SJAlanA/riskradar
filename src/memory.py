# STUB: owned by Iris
"""Minimal stand-in for Iris's memory module (contract section 11); the real module replaces this file.

Only the functions the Intelligence and Risk agents call exist here, and they keep no state: every event is new,
nothing is active from earlier days and there are no stored analyst decisions.
"""

from src.provenance import load_config


def should_alert(run_id: str, supplier_id: str, tier: str, as_of: str) -> bool:
    """The stub never suppresses (used by the Risk agent)."""
    return True


def register_events(run_id: str, events: list[dict], as_of: str) -> dict[str, str]:
    return {e["event_id"]: "new" for e in events}


def active_events(run_id: str, as_of: str) -> list[dict]:
    return []


def lookup_decisions(
    run_id: str, condition: str | None = None, subject: str | None = None, evidence_key: str | None = None
) -> list[dict]:
    return []


def record_decision(run_id: str, hitl_event: dict) -> None:
    """The stub stores nothing (added by Alan for src.hitl.apply_resolution; Iris's real module persists it)."""


def log_tokens(
    agent: str,
    as_of: str,
    input_tokens: int,
    output_tokens: int,
    estimated: bool,
    strategy: bool,
    model: str | None = None,
    prompt_version: str | None = None,
    latency_ms: int | None = None,
    fallback_reason: str | None = None,
) -> dict:
    price = load_config()["llm_prices_per_mtok"].get(model or "")
    cost = 0.0 if estimated or not price else (input_tokens * price["input"] + output_tokens * price["output"]) / 1e6
    return {"agent": agent, "as_of": as_of, "input_tokens": input_tokens, "output_tokens": output_tokens,
            "estimated": estimated, "strategy": strategy, "model": model, "prompt_version": prompt_version,
            "latency_ms": latency_ms, "fallback_reason": fallback_reason, "cost_usd": round(cost, 6)}  # fmt: skip
