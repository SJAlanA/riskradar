"""How agents talk to each other (contract section 6).

Agents never set ``next_agent`` or ``status``. They append ``AgentMessage``s to ``handoffs`` (an
``operator.add`` list, so parallel nodes can both write it) and the orchestrator routes on them. Each
helper returns a partial state update ``{"handoffs": [message]}`` that a node can return directly or
merge with its other output.
"""

from src.state import AgentMessage


def _message(kind: str, from_agent: str, to_agent: str, reason: str, payload: dict | None) -> dict:
    msg: AgentMessage = {
        "from_agent": from_agent,
        "to_agent": to_agent,
        "kind": kind,
        "reason": reason,
        "payload": dict(payload or {}),
    }
    return {"handoffs": [msg]}


def handoff(from_agent: str, to_agent: str, reason: str, payload: dict | None = None) -> dict:
    """Work is done and ``to_agent`` can use it (informs the orchestrator's routing)."""
    return _message("handoff", from_agent, to_agent, reason, payload)


def send_back(
    from_agent: str,
    to_agent: str,
    reason: str,
    *,
    issue_codes: list[str],
    targets: list[str] | None = None,
    updates: dict | None = None,
) -> dict:
    """Ask ``to_agent`` to redo ``targets`` (claim_ids / event_ids / supplier_ids) because of ``issue_codes``.

    ``updates`` carries analyst corrections from a HITL resolution, e.g. ``{"S04": {"tier": "high"}}``.
    """
    payload = {"issue_codes": sorted(issue_codes), "targets": sorted(targets or []), "updates": dict(updates or {})}
    return _message("send_back", from_agent, to_agent, reason, payload)


def escalate(from_agent: str, to_agent: str, reason: str, payload: dict | None = None) -> dict:
    """Something needs attention beyond ``to_agent``'s normal input (usually ``to_agent="orchestrator"``)."""
    return _message("escalate", from_agent, to_agent, reason, payload)


def info(from_agent: str, to_agent: str, reason: str, payload: dict | None = None) -> dict:
    """A note for the audit trail; routing ignores it."""
    return _message("info", from_agent, to_agent, reason, payload)


def latest_for(state: dict, agent: str) -> AgentMessage | None:
    """The newest message of any kind addressed to ``agent``, or ``None``."""
    for msg in reversed(state.get("handoffs") or []):
        if msg["to_agent"] == agent:
            return msg
    return None


def send_backs_for(state: dict, agent: str) -> list[AgentMessage]:
    """Every send-back addressed to ``agent`` today, oldest first (later ``updates`` override earlier)."""
    return [m for m in state.get("handoffs") or [] if m["to_agent"] == agent and m["kind"] == "send_back"]
