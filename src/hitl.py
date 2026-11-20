# STUB: owned by Alan
"""Minimal stand-in for Alan's HITL module (contract section 9); the real module replaces this file."""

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

# --- added by Parth (STUB, owned by Alan): the two functions the Intelligence agent calls ---
import hashlib

from src import memory

BLOCKING = {c: c not in ("PROMPT_INJECTION", "ADVICE_REQUEST") for c in CONDITIONS}
ALLOWED_DECISIONS = {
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
REUSABLE_DECISIONS = ("approve", "dismiss", "acknowledge")


def is_blocking(condition: str) -> bool:
    return BLOCKING[condition]


def raise_hitl(state: dict, condition: str, subject: str, reason: str, raised_by: str, evidence_key: str,
               details: dict | None = None) -> dict:  # fmt: skip
    run_id, as_of = state.get("run_id", ""), state.get("as_of", "")
    event = {
        "event_id": "H-" + hashlib.sha1(f"{run_id}|{as_of}|{evidence_key}".encode()).hexdigest()[:8],
        "run_id": run_id, "as_of": as_of, "condition": condition, "subject": subject, "reason": reason,
        "raised_by": raised_by, "evidence_key": evidence_key, "allowed_decisions": ALLOWED_DECISIONS[condition],
        "blocking": is_blocking(condition), "details": dict(details or {}), "status": "open", "resolution": None,
    }  # fmt: skip
    prior = [
        d for d in memory.lookup_decisions(run_id, evidence_key=evidence_key) if d.get("decision") in REUSABLE_DECISIONS
    ]
    if prior:
        event["status"] = "resolved"
        event["resolution"] = {"decision": prior[-1]["decision"], "note": prior[-1].get("note", ""),
                               "resolved_by": "memory", "updates": {}, "at": as_of}  # fmt: skip
    return {"hitl": [event]}
