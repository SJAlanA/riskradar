"""Orchestrator agent: deterministic hub-and-spoke routing for one replay day (contract section 7).

Owner: Ishitha. No LLM decides routing. ``run(state)`` reads the state, picks the next node with
``route(state)`` and records the decision three ways: ``next_agent`` (read by the graph's conditional
edge), ``route_history`` (one entry per decision) and an ``info`` handoff with a one-line reason, so the
audit trail explains every step.

Routing table (``route`` checks the rows top to bottom; "after X" means X was the last decision):

=========================================  ==========================================================
State pattern                              Next node
=========================================  ==========================================================
an ``errors`` entry for today               ``finalize`` (``escalated``; open HITL stays in the queue)
loop guard: > ``loop_guard_max_steps``      raise ``LOOP_GUARD`` → ``human_review``
decisions, or a repeat send-back with an
unchanged output hash, or
``orchestrator.force_loop`` at its budget
``LOOP_GUARD``/``REVIEW_LIMIT`` approved   ``finalize`` (``escalated`` if stopped)
or stopped
blocking HITL event open                    ``human_review`` (``status="awaiting_human"``)
analyst chose ``stop`` today                ``finalize`` (``escalated``)
new send-back (Review or ``human_review``)  re-run the most upstream agent named, ``revision`` + 1;
                                            intelligence or prediction re-runs the whole fork
day start, ``mode == "qa"``                 ``qa``
day start, daily                            load ``previous``, fork ``["intel_dispatch", "prediction"]``
after the fork (``branch_join``)            quiet day → ``briefing`` with ``quiet_day=True``; else ``risk``
after ``risk``                              ``briefing``
after ``briefing`` or ``qa``                ``review``
after ``review``, passed                    ``finalize``
after ``review``, failed, no send-back      ``finalize`` (``escalated``)
=========================================  ==========================================================

After ``human_review`` the orchestrator continues from the step before it (an approve or acknowledge
changes nothing, so the day carries on where it paused).
"""

from __future__ import annotations

import hashlib
import json

from src import hitl, memory
from src.agents.review import UPSTREAM_ORDER, most_upstream
from src.messages import info
from src.provenance import load_config, load_suppliers
from src.state import AGENT_OUTPUT_KEYS

AGENT = "orchestrator"
FORK = ["intel_dispatch", "prediction"]
FAULT_FORCE_LOOP = "orchestrator.force_loop"
FORK_AGENTS = ("intelligence", "prediction")
FINISHING = ("LOOP_GUARD", "REVIEW_LIMIT")  # resolving these ends the day
STEP_NAMES = {"fork": "fork", "risk": "risk", "briefing": "briefing", "qa": "qa", "review": "review"}


# --------------------------------------------------------------------------- entry point


def run(state: dict) -> dict:
    """One routing decision as a partial update (orchestrator-owned keys, ``handoffs`` and ``hitl``)."""
    decision = route(state)
    nxt, step, reason = decision["next"], decision["step"], decision["reason"]
    payload = {"step": step, "next": nxt, "seen": len(state.get("handoffs") or []) + 1}
    if decision.get("send_back"):
        payload["send_back"] = decision["send_back"]
    out: dict = {
        "next_agent": nxt,
        "route_history": [step],
        "handoffs": info(AGENT, "orchestrator", reason, payload)["handoffs"],
        **decision.get("update", {}),
    }
    if decision.get("hitl"):
        out["hitl"] = decision["hitl"]
    return out


# --------------------------------------------------------------------------- routing


def route(state: dict) -> dict:
    """``{"next", "step", "reason", "update", "send_back"?, "hitl"?}`` for the current state (pure)."""
    cfg = load_config()
    steps = state.get("route_history") or []
    resolved = [h for h in state.get("hitl") or [] if h["status"] == "resolved" and _by_human(h)]

    if state.get("errors"):
        err = state["errors"][0]
        return _finalize(f"{err['node']} failed: {err['error']}", escalated=True)
    guard = _loop_guard(state, cfg)
    if guard:
        return guard
    finishing = [
        h for h in resolved if h["condition"] in FINISHING and h["resolution"]["decision"] in ("approve", "stop")
    ]
    if finishing:
        stopped = any(h["resolution"]["decision"] == "stop" for h in finishing)
        return _finalize(f"{finishing[-1]['condition']} resolved by the analyst", escalated=stopped)
    if hitl.open_blocking(state):
        event = hitl.open_blocking(state)[0]
        return _go("human_review", "human_review", f"{event['condition']} {event['event_id']} waits for a human",
                   {"status": "awaiting_human"})  # fmt: skip
    if any(h["resolution"]["decision"] == "stop" for h in resolved):
        return _finalize("the analyst stopped the day", escalated=True)

    send_backs = _new_send_backs(state)
    if send_backs:
        return _rerun(state, send_backs, cfg)

    last = _last_step(steps)
    if last is None:
        return _start(state)
    if last == "fork":
        return _after_fork(state, cfg)
    if last == "risk":
        return _go("briefing", "briefing", "suppliers scored; write the brief", {"status": "briefing", "rerun": []})
    if last in ("briefing", "qa"):
        if (state.get("fault_injection") or {}).get(FAULT_FORCE_LOOP) and last == "briefing":
            return _go("briefing", "briefing", "fault injection orchestrator.force_loop: re-route to briefing")
        return _go("review", "review", f"{last} done; review it", {"status": "review", "rerun": []})
    if last == "review":
        review = state.get("review") or {}
        if review.get("passed"):
            return _finalize(f"review passed on pass {review.get('iteration')}", escalated=False)
        return _finalize("review failed and named no agent to send the work back to", escalated=True)
    return _finalize(f"no routing rule after {last!r}", escalated=True)


def _go(nxt: str | list[str], step: str, reason: str, update: dict | None = None) -> dict:
    return {"next": nxt, "step": step, "reason": reason, "update": dict(update or {})}


def _finalize(reason: str, *, escalated: bool) -> dict:
    status = {"status": "escalated"} if escalated else {}
    return _go("finalize", "finalize", reason, status)


def _by_human(event: dict) -> bool:
    """Resolved today through ``human_review`` (not carried over from memory)."""
    return (event.get("resolution") or {}).get("resolved_by") != "memory"


def _last_step(steps: list[str]) -> str | None:
    """The last routing step that ran an agent (``human_review`` is transparent)."""
    for step in reversed(steps):
        if step in STEP_NAMES:
            return step
    return None


def _start(state: dict) -> dict:
    if state.get("mode") == "qa":
        return _go("qa", "qa", "Q&A mode: answer the question", {"status": "briefing"})
    previous = memory.previous_results(state.get("run_id", ""), state["as_of"]) or {}
    reason = f"day start; previous results from {previous.get('as_of') or 'none'}; fork intelligence and prediction"
    return _go(FORK, "fork", reason, {"status": "intel", "previous": previous})


def _after_fork(state: dict, cfg: dict) -> dict:
    quiet, why = quiet_day(state, cfg)
    if quiet:
        return _go("briefing", "briefing", f"quiet day: {why}; skip risk", {"quiet_day": True, "status": "briefing",
                                                                            "rerun": []})  # fmt: skip
    return _go("risk", "risk", f"not quiet ({why}); score suppliers", {"quiet_day": False, "status": "scoring",
                                                                        "rerun": []})  # fmt: skip


# --------------------------------------------------------------------------- quiet day


def quiet_day(state: dict, cfg: dict | None = None) -> tuple[bool, str]:
    """Contract section 7 rule (a)-(d). Returns ``(quiet, reason)``; the reason names the first failed test."""
    cfg = cfg or load_config()
    as_of = state["as_of"]
    previous = state.get("previous") or {}
    supplier_ids = {s["supplier_id"] for s in load_suppliers()}
    if set(previous.get("assessments") or {}) != supplier_ids:
        return False, "no previous assessments for all suppliers"
    status = state.get("event_status") or {}
    events = state.get("events") or {}
    new_ids = set(state.get("new_event_ids") or [])
    for eid in sorted({m["event_id"] for m in state.get("matches") or []}):
        if not (status.get(eid) or {}).get("counts_toward_risk"):
            continue
        if eid in new_ids or (events.get(eid) or {}).get("effective_date") == as_of:
            return False, f"matched event {eid} is new or takes effect today"
    limit = float(cfg["quiet_day"]["max_p_late_change"])
    before = previous.get("predictions") or {}
    for sid, pred in sorted((state.get("predictions") or {}).items()):
        old = (before.get(sid) or {}).get("p_late")
        if old is None or round(abs(float(pred["p_late"]) - float(old)), 9) >= limit:  # 0.25 - 0.20 is 0.0499..
            return False, f"{sid} p_late moved by {limit} or more"
    if hitl.open_blocking(state):
        return False, "a blocking HITL event is open"
    if state.get("rerun") or int(state.get("revision") or 0) > 0:
        return False, "a re-run is pending"
    if state.get("fault_injection"):
        return False, "fault injection is active"
    return True, f"nothing changed since {previous.get('as_of')}"


# --------------------------------------------------------------------------- send-backs and re-runs


def _orchestrator_notes(state: dict) -> list[dict]:
    return [m["payload"] for m in state.get("handoffs") or [] if m["from_agent"] == AGENT and m["kind"] == "info"]


def _new_send_backs(state: dict) -> list[dict]:
    """Send-backs written since the orchestrator's last decision."""
    handoffs = state.get("handoffs") or []
    notes = _orchestrator_notes(state)
    seen = int(notes[-1]["seen"]) if notes else 0
    return [m for m in handoffs[seen:] if m["kind"] == "send_back"]


def output_hash(state: dict, agent: str) -> str:
    """sha1 of the agent's output keys (``AGENT_OUTPUT_KEYS``): unchanged hash = no progress."""
    keys = AGENT_OUTPUT_KEYS.get(agent, ())
    body = json.dumps({k: state.get(k) for k in keys}, sort_keys=True, default=str)
    return hashlib.sha1(body.encode()).hexdigest()[:12]


def _rerun(state: dict, send_backs: list[dict], cfg: dict) -> dict:
    """Re-enter at the most upstream agent named, after bumping ``revision``."""
    qa_mode = state.get("mode") == "qa"
    agents = sorted({"qa" if qa_mode else m["to_agent"] for m in send_backs}, key=_upstream_rank)
    target = most_upstream(agents) or agents[0]
    codes = sorted({c for m in send_backs for c in m["payload"].get("issue_codes") or []})
    key = {"agent": target, "codes": codes, "hash": output_hash(state, target),
           "from": sorted({m["from_agent"] for m in send_backs})}  # fmt: skip
    revision = int(state.get("revision") or 0) + 1
    update = {"revision": revision, "rerun": agents, "quiet_day": False}
    who = ", ".join(key["from"])
    if target in FORK_AGENTS:
        update["status"] = "intel"
        result = _go(FORK, "fork", f"{who} sent {target} back ({', '.join(codes)}); re-run the fork", update)
    else:
        update["status"] = {"risk": "scoring"}.get(target, "briefing")
        result = _go(target, target, f"{who} sent {target} back ({', '.join(codes)}); re-run it", update)
    result["send_back"] = key
    return result


def _upstream_rank(agent: str) -> int:
    return UPSTREAM_ORDER.index(agent) if agent in UPSTREAM_ORDER else len(UPSTREAM_ORDER)


# --------------------------------------------------------------------------- loop guard


def _loop_guard(state: dict, cfg: dict) -> dict | None:
    """Raise ``LOOP_GUARD`` once: too many decisions, or a repeat send-back without progress."""
    if any(h["condition"] == "LOOP_GUARD" for h in state.get("hitl") or []):
        return None
    steps = len(state.get("route_history") or [])
    budget = int(cfg["loop_guard_max_steps"])
    reason = None
    if steps >= budget:
        reason = f"the day made {steps} routing decisions (budget {budget})"
    else:
        reason = _repeat_without_progress(state, cfg)
    if reason is None:
        return None
    raised = hitl.raise_hitl(
        state, "LOOP_GUARD", "brief", f"Routing stopped: {reason}. Approve to publish what exists, flagged, or stop.",
        AGENT, f"loop:{state['as_of']}", {"steps": steps, "route_history": list(state.get("route_history") or [])},
    )["hitl"]  # fmt: skip
    if raised[0]["status"] == "resolved":  # already decided earlier in this run
        return _finalize(f"loop guard: {reason} (decision remembered)", escalated=False)
    result = _go("human_review", "human_review", f"loop guard: {reason}", {"status": "awaiting_human"})
    result["hitl"] = raised
    return result


def _repeat_without_progress(state: dict, cfg: dict) -> str | None:
    """The same agent sent back for the same issue codes while its output hash is unchanged.

    Review's own send-back loop is bounded by ``REVIEW_LIMIT``. When Review has one pass left, its bound
    ends the loop with the more specific signal, so the check leaves that send-back to it.
    """
    send_backs = _new_send_backs(state)
    if not send_backs:
        return None
    last_pass = int(state.get("review_iterations") or 0) >= int(cfg["max_review_iterations"]) - 1
    if last_pass and all(m["from_agent"] == "review" for m in send_backs):
        return None
    candidate = _rerun(state, send_backs, cfg)["send_back"]
    for note in _orchestrator_notes(state):
        prior = note.get("send_back")
        if prior and (prior["agent"], prior["codes"], prior["hash"]) == (
            candidate["agent"], candidate["codes"], candidate["hash"]):  # fmt: skip
            return f"{candidate['agent']} was sent back again for {', '.join(candidate['codes'])} with no change"
    return None
