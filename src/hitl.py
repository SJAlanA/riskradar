# STUB: owned by Alan
"""Minimal stand-in for Alan's HITL module (contract section 9); the real module replaces this file."""

import hashlib

CONDITIONS = [
    "CRITICAL_RISK",
    "SANCTIONS_MATCH",
    "UNVERIFIED_SOURCE",
    "DATA_CONFLICT",
    "LOW_CONFIDENCE",
    "REVIEW_LIMIT",
    "LOOP_GUARD",
    "PROMPT_INJECTION",
    "ADVICE_REQUEST",
]
_ALLOWED = {
    "CRITICAL_RISK": ["approve", "override", "send_back:risk", "stop"],
    "SANCTIONS_MATCH": ["approve", "dismiss", "stop"],
    "UNVERIFIED_SOURCE": ["approve", "dismiss", "send_back:intelligence"],
    "DATA_CONFLICT": ["approve", "dismiss", "stop"],
    "LOW_CONFIDENCE": ["approve", "dismiss", "send_back:intelligence"],
    "REVIEW_LIMIT": [
        "approve",
        "send_back:intelligence",
        "send_back:prediction",
        "send_back:risk",
        "send_back:briefing",
        "send_back:qa",
        "stop",
    ],
    "LOOP_GUARD": ["approve", "stop"],
    "PROMPT_INJECTION": ["acknowledge"],
    "ADVICE_REQUEST": ["acknowledge"],
}


def is_blocking(condition: str) -> bool:
    return condition not in ("PROMPT_INJECTION", "ADVICE_REQUEST")


def raise_hitl(
    state: dict,
    condition: str,
    subject: str,
    reason: str,
    raised_by: str,
    evidence_key: str,
    details: dict | None = None,
) -> dict:
    """Partial update ``{"hitl": [HITLEvent]}`` (the stub never reuses memory decisions)."""
    digest = hashlib.sha1(f"{state['run_id']}|{state['as_of']}|{evidence_key}".encode()).hexdigest()[:8]
    event = {
        "event_id": f"H-{digest}",
        "run_id": state["run_id"],
        "as_of": state["as_of"],
        "condition": condition,
        "subject": subject,
        "reason": reason,
        "raised_by": raised_by,
        "evidence_key": evidence_key,
        "allowed_decisions": list(_ALLOWED[condition]),
        "blocking": is_blocking(condition),
        "details": dict(details or {}),
        "status": "open",
        "resolution": None,
    }
    return {"hitl": [event]}
