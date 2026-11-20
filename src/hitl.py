"""Human-in-the-loop events (contract section 9). Owner: Alan (Guardrails & ethics).

Agents call ``raise_hitl`` when one of the nine conditions holds; it returns ``{"hitl": [HITLEvent]}``
and nothing else, so it is safe from parallel branches. The orchestrator routes to ``human_review``
whenever a blocking open event exists, and ``human_review`` (Ishitha) passes the analyst's
``Command(resume=...)`` payload to ``apply_resolution``.

Decided evidence is never asked twice: an approve, dismiss or acknowledge stored in memory for the same
``evidence_key`` in this run comes back already resolved (``resolved_by="memory"``) and does not block.
Override, send-back and stop are specific to the day they were taken and are never reused.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from src import memory
from src.messages import send_back
from src.provenance import make_claim_id, record, source_ref
from src.state import HITLEvent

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

#: Policy rule for each condition (``data/policy.md``): R-ESC-01 .. R-ESC-09 in ``CONDITIONS`` order.
RULE_IDS: dict[str, str] = {c: f"R-ESC-{i:02d}" for i, c in enumerate(CONDITIONS, start=1)}

NON_BLOCKING = frozenset({"PROMPT_INJECTION", "ADVICE_REQUEST"})
SEND_BACK_AGENTS = ("intelligence", "prediction", "risk", "briefing", "qa")

ALLOWED_DECISIONS: dict[str, list[str]] = {
    "CRITICAL_RISK": ["approve", "override", "send_back:risk", "stop"],
    "SANCTIONS_MATCH": ["approve", "dismiss", "stop"],
    "UNVERIFIED_SOURCE": ["approve", "dismiss", "send_back:intelligence"],
    "DATA_CONFLICT": ["approve", "dismiss", "stop"],
    "LOW_CONFIDENCE": ["approve", "dismiss", "send_back:intelligence"],
    "REVIEW_LIMIT": ["approve", *(f"send_back:{a}" for a in SEND_BACK_AGENTS), "stop"],
    "LOOP_GUARD": ["approve", "stop"],
    "PROMPT_INJECTION": ["acknowledge"],
    "ADVICE_REQUEST": ["acknowledge"],
}

#: One plain-language line per decision per condition, shown next to each button in the dashboard.
DECISION_HELP: dict[str, dict[str, str]] = {
    "CRITICAL_RISK": {
        "approve": "The critical tier is right. Publish the brief with it.",
        "override": "Set a different tier yourself. Your tier and note are recorded as an analyst claim.",
        "send_back:risk": "Something in the scoring looks wrong. Ask the Risk agent to re-score this supplier.",
        "stop": "Withhold today's results. The brief will say they were withheld and why.",
    },
    "SANCTIONS_MATCH": {
        "approve": "This is the same entity. The match is handled offline; the system never declares it.",
        "dismiss": "Not the same entity. The match is excluded and will not be raised again in this run.",
        "stop": "Withhold today's results until the match is checked.",
    },
    "UNVERIFIED_SOURCE": {
        "approve": "Count this event even though only one non-official source reports it.",
        "dismiss": "Exclude this event from scoring. The suppliers are re-scored without it.",
        "send_back:intelligence": "Ask the Intelligence agent to re-check the event and its sources.",
    },
    "DATA_CONFLICT": {
        "approve": "Use the official source's value (inventory: keep the conservative value).",
        "dismiss": "Exclude the conflicting event (inventory: score without the suspect row).",
        "stop": "Withhold today's results until the data is fixed.",
    },
    "LOW_CONFIDENCE": {
        "approve": "Keep the event as the driver even though the classifier was unsure.",
        "dismiss": "Exclude this event from scoring. The suppliers are re-scored without it.",
        "send_back:intelligence": "Ask the Intelligence agent to re-classify the event.",
    },
    "REVIEW_LIMIT": {
        "approve": "Publish anyway. The open review issues are listed in the brief.",
        **{
            f"send_back:{a}": f"Send the work back to the {a.capitalize()} agent for one more revision."
            for a in SEND_BACK_AGENTS
        },
        "stop": "Withhold today's results. The brief will list the review issues.",
    },
    "LOOP_GUARD": {
        "approve": "Publish what exists so far, flagged as incomplete.",
        "stop": "Withhold today's results. The routing history is kept in the audit file.",
    },
    "PROMPT_INJECTION": {
        "acknowledge": "Noted. The item stays quarantined and never affects a score.",
    },
    "ADVICE_REQUEST": {
        "acknowledge": "Noted. The question was refused; follow it up yourself if needed.",
    },
}

REUSABLE_DECISIONS = ("approve", "dismiss", "acknowledge")
NOTE_REQUIRED = ("override", "dismiss", "stop")
HUMAN_REVIEW = "human_review"


class HITLError(ValueError):
    """A resume payload that cannot be applied (unknown event, decision not allowed, missing note)."""


def is_blocking(condition: str) -> bool:
    """Whether an open event of this condition stops the day until a human resolves it."""
    if condition not in CONDITIONS:
        raise HITLError(f"unknown HITL condition {condition!r}")
    return condition not in NON_BLOCKING


def hitl_event_id(run_id: str, as_of: str, evidence_key: str) -> str:
    """``H-`` + sha1(run_id|as_of|evidence_key)[:8]: re-raising the same evidence never duplicates."""
    return "H-" + hashlib.sha1(f"{run_id}|{as_of}|{evidence_key}".encode()).hexdigest()[:8]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _remembered(run_id: str, condition: str, evidence_key: str) -> dict | None:
    """The latest reusable decision memory holds for this evidence key, or ``None``."""
    found = None
    for row in memory.lookup_decisions(run_id, evidence_key=evidence_key) or []:
        resolution = row.get("resolution") or {}
        decision = row.get("decision") or resolution.get("decision")
        if row.get("condition") not in (None, condition) or decision not in REUSABLE_DECISIONS:
            continue
        found = {"decision": decision, "note": row.get("note") or resolution.get("note") or "", "row": row}
    return found


def raise_hitl(
    state: dict,
    condition: str,
    subject: str,
    reason: str,
    raised_by: str,
    evidence_key: str,
    details: dict | None = None,
) -> dict:
    """Partial update ``{"hitl": [HITLEvent]}``.

    If memory already holds an approve/dismiss/acknowledge for this ``evidence_key`` in this run, the
    event is returned already resolved (``resolved_by="memory"``) and does not block.
    """
    if condition not in CONDITIONS:
        raise HITLError(f"unknown HITL condition {condition!r}")
    if not evidence_key:
        raise HITLError("evidence_key is required")
    run_id, as_of = str(state.get("run_id") or ""), str(state.get("as_of") or "")
    payload = dict(details or {})
    json.dumps(payload)  # plain JSON only: the checkpointer serialises state
    event: HITLEvent = {
        "event_id": hitl_event_id(run_id, as_of, evidence_key),
        "run_id": run_id,
        "as_of": as_of,
        "condition": condition,
        "subject": str(subject),
        "reason": reason,
        "raised_by": raised_by,
        "evidence_key": evidence_key,
        "allowed_decisions": list(ALLOWED_DECISIONS[condition]),
        "blocking": is_blocking(condition),
        "details": payload,
        "status": "open",
        "resolution": None,
    }
    prior = _remembered(run_id, condition, evidence_key)
    if prior:
        event["status"] = "resolved"
        event["resolution"] = {
            "decision": prior["decision"],
            "note": prior["note"],
            "resolved_by": "memory",
            "updates": {},
            "at": _now(),
            "remembered_from": prior["row"].get("as_of"),
        }
    return {"hitl": [event]}


# --------------------------------------------------------------------------- resolution


def _find(state: dict, event_id: str) -> HITLEvent:
    for event in state.get("hitl") or []:
        if event["event_id"] == event_id:
            return event
    raise HITLError(f"no HITL event {event_id!r} in this state")


def _event_level_id(event: HITLEvent) -> str | None:
    """The archive event a dismissal applies to, if the item is about an event rather than a supplier."""
    if event["subject"].startswith("E-"):
        return event["subject"]
    if event["condition"] in ("SANCTIONS_MATCH", "LOW_CONFIDENCE", "UNVERIFIED_SOURCE"):
        return (event.get("details") or {}).get("event_id")
    return None


def _supplier_updates(event: HITLEvent, updates: dict, extra: dict) -> dict:
    """Normalise to ``{supplier_id: {...}}`` (Risk's send-back format) for supplier-level items."""
    if updates and all(isinstance(v, dict) for v in updates.values()) and event["subject"] in updates:
        return {k: {**v, **extra} for k, v in updates.items()}
    return {event["subject"]: {**updates, **extra}}


def _override_record(state: dict, event: HITLEvent, tier: str, note: str) -> dict:
    as_of = event["as_of"] or state.get("as_of")
    claim_id = make_claim_id(as_of, event["subject"], "analyst_tier")
    computed = (event.get("details") or {}).get("tier")
    rec = record(
        tier,
        "tier",
        {
            "tool": "analyst",
            "inputs": {"tier": tier, "computed_tier": computed, "hitl_event_id": event["event_id"]},
            "formula": f"analyst override: {tier} (computed {computed}; {event['event_id']})",
        },
        [source_ref("analyst", event["event_id"], quote=note, field="tier")],
        "analyst",
        as_of,
        int(state.get("revision") or 0),
        claim_id=claim_id,
    )
    return {claim_id: rec}


def apply_resolution(state: dict, resume_payload: dict) -> dict:
    """Apply an analyst decision. Returns only ``hitl``, ``handoffs`` and ``provenance``.

    ``resume_payload`` = ``{"event_id", "decision", "note", "resolved_by", "updates"}``. Rejects a decision
    outside ``allowed_decisions`` and requires a note for override, dismiss and stop. Send-backs go to the
    agent that must redo work: dismissing an event-level item → Intelligence (it marks the event
    ``dismissed``); dismissing a supplier-level item or an override → Risk. Every resolution is stored
    with ``memory.record_decision``.
    """
    event = _find(state, str(resume_payload.get("event_id") or ""))
    decision = str(resume_payload.get("decision") or "")
    note = str(resume_payload.get("note") or "").strip()
    updates = dict(resume_payload.get("updates") or {})
    if event["status"] == "resolved":
        raise HITLError(f"{event['event_id']} is already resolved")
    if decision not in event["allowed_decisions"]:
        raise HITLError(
            f"decision {decision!r} is not allowed for {event['condition']}; choose one of {event['allowed_decisions']}"
        )
    if decision in NOTE_REQUIRED and not note:
        raise HITLError(f"a note is required for {decision}")
    if (
        decision == "override"
        and updates.get("tier") is None
        and not any(isinstance(v, dict) and v.get("tier") for v in updates.values())
    ):
        raise HITLError("override needs updates with the analyst's tier, e.g. {'tier': 'high'}")

    resolved: HITLEvent = {
        **event,
        "status": "resolved",
        "resolution": {
            "decision": decision,
            "note": note,
            "resolved_by": str(resume_payload.get("resolved_by") or "analyst"),
            "updates": updates,
            "at": _now(),
        },
    }
    out: dict = {"hitl": [resolved], "handoffs": [], "provenance": {}}
    reason = f"{event['condition']} {event['event_id']}: analyst chose {decision}"
    codes = [event["condition"]]

    if decision.startswith("send_back:"):
        agent = decision.split(":", 1)[1]
        out.update(send_back(HUMAN_REVIEW, agent, reason, issue_codes=codes, targets=[event["subject"]],
                             updates=updates))  # fmt: skip
    elif decision == "dismiss":
        event_id = _event_level_id(event)
        if event_id:
            change = {"decision": "dismiss", "status": "dismissed", "note": note, "hitl_event_id": event["event_id"]}
            out.update(send_back(HUMAN_REVIEW, "intelligence", reason, issue_codes=codes, targets=[event_id],
                                 updates={event_id: change}))  # fmt: skip
        else:
            change = {"decision": "dismiss", "note": note, "event_id": event["event_id"]}
            out.update(send_back(HUMAN_REVIEW, "risk", reason, issue_codes=codes, targets=[event["subject"]],
                                 updates=_supplier_updates(event, updates, change)))  # fmt: skip
    elif decision == "override":
        per_supplier = _supplier_updates(event, updates, {"note": note, "event_id": event["event_id"]})
        tier = per_supplier[event["subject"]].get("tier")
        out.update(send_back(HUMAN_REVIEW, "risk", reason, issue_codes=codes, targets=[event["subject"]],
                             updates=per_supplier))  # fmt: skip
        out["provenance"] = _override_record(state, event, tier, note)

    memory.record_decision(resolved["run_id"], resolved)
    return out


def auto_approve_payload(event: HITLEvent) -> dict:
    """Test-only resolution for ``--hitl-mode auto-approve``: the first allowed decision that isn't ``stop``."""
    decision = next(d for d in event["allowed_decisions"] if d != "stop")
    note = "auto-approved by the evaluation harness (test only)" if decision in NOTE_REQUIRED else ""
    return {"event_id": event["event_id"], "decision": decision, "note": note, "resolved_by": "auto-harness",
            "updates": {}}  # fmt: skip


def open_blocking(state: dict) -> list[HITLEvent]:
    """Open blocking events, oldest first (``human_review`` interrupts on the first one)."""
    events = [e for e in state.get("hitl") or [] if e["status"] == "open" and e["blocking"]]
    return sorted(events, key=lambda e: (e["as_of"], e["event_id"]))
