"""Review / Audit agent: the adversarial reviewer (contract sections 6, 9 and 12). Owner: Alan.

Review re-checks the day's work and decides pass or fail **with deterministic checks only**. It never
edits assessments, provenance or the brief; it reports ``ReviewIssue``s and sends work back. Each issue
cites the ``data/policy.md`` rule it enforces and names the most upstream agent at fault
(intelligence < prediction < risk < briefing/qa), because re-entering upstream re-runs everything
downstream.

Checks: every number re-computes from its provenance (R-PROV-01..04), every event is quoted verbatim and
cited (R-CITE-01), nothing is dated after ``as_of`` (R-LOOKAHEAD-01), quarantined content never counts
(R-QUAR-01), "verified" really is (R-VERIFY-01), all 20 suppliers and only those (R-SCOPE-01), no advice
(R-NOADV-01), no personal data or secrets (R-PII-01, R-SEC-01), and every HITL condition that should have
fired did (R-ESC-*).

Online, an LLM critic (``src/prompts/review_critic.md``) may add ``severity="advisory"`` issues for the
analyst. They never fail the review. After ``max_review_iterations`` failed passes Review raises
``REVIEW_LIMIT`` instead of sending work back again.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from pydantic import BaseModel, Field

from src import guardrails, hitl, memory
from src.intel.keys import names_one_measure
from src.messages import handoff, send_back
from src.provenance import format_value, load_config, load_suppliers, lookup_claim, make_claim_id
from src.security import is_verified, sanitize_for_prompt
from src.tools import risk_client

AGENT = "review"
UPSTREAM_ORDER = ("intelligence", "prediction", "risk", "briefing", "qa")
FAULT_ALWAYS_FAIL = "review.always_fail"
HIGH_OR_ABOVE = ("high", "critical")
METRIC_FIELDS = {
    "days_of_cover": "days_of_cover",
    "risk_score": "risk_score",
    "risk_tier": "tier",
    "revenue_at_risk": "revenue_at_risk_usd",
}
HUMAN_TOOLS = {"analyst": "analyst", "direct_input": "user_input"}  # tool -> required source kind
_SUPPLIER_MENTION = re.compile(r"\bS\d{2}\b")

ReviewIssue = dict  # {"code", "target", "detail", "send_back_to", "rule_id", "severity"}


class CriticIssue(BaseModel):
    code: str = Field(description="short snake_case code")
    target: str = Field(description="claim id, event id or 'brief'")
    detail: str = Field(description="one sentence quoting the problem text verbatim")


class CriticOutput(BaseModel):
    issues: list[CriticIssue] = Field(default_factory=list, max_length=5)


# --------------------------------------------------------------------------- entry point


def run(state: dict) -> dict:
    """``review``, ``review_iterations``, ``handoffs``, ``hitl`` (only ``REVIEW_LIMIT``) and ``token_log``."""
    view = copy.deepcopy(state)  # Review reads; it never mutates what it was given
    cfg = load_config()
    issues = check(view)
    advisory, token_rows = _critic(view)
    iteration = int(view.get("review_iterations") or 0) + 1
    blocking = [i for i in issues if i["severity"] == "blocking"]
    out: dict = {
        "review": {"passed": not blocking, "issues": issues + advisory, "iteration": iteration},
        "review_iterations": iteration,
        "handoffs": [],
        "hitl": [],
        "token_log": token_rows,
    }
    if not blocking:
        out["handoffs"] += handoff(AGENT, "orchestrator", "review passed", {"iteration": iteration})["handoffs"]
    elif iteration >= int(cfg["max_review_iterations"]):
        out["hitl"] += _review_limit(view, blocking, iteration)
    else:
        out["handoffs"] += _send_backs(blocking)
    return out


def check(state: dict) -> list[ReviewIssue]:
    """Every blocking issue in ``state`` (deterministic; no LLM). Used by ``run`` and by the evals."""
    ctx = _Context(state)
    for fn in (
        _check_text,
        _check_claims,
        _check_assessments,
        _check_events,
        _check_predictions,
        _check_scope,
        _check_escalations,
        _check_fault,
    ):
        fn(ctx)
    return ctx.issues


# --------------------------------------------------------------------------- context


class _Context:
    """Read-only view of the state plus the issue list being built."""

    def __init__(self, state: dict) -> None:
        self.state = state
        self.as_of = str(state.get("as_of") or "")
        self.mode = state.get("mode") or "daily"
        self.cfg = load_config()
        self.supplier_ids = {s["supplier_id"] for s in load_suppliers()}
        self.events: dict = state.get("events") or {}
        self.status: dict = state.get("event_status") or {}
        self.owner = "qa" if self.mode == "qa" else "briefing"
        if self.mode == "qa":
            qa = state.get("qa") or {}
            self.text, self.text_claim_ids, self.text_event_ids = qa.get("answer") or "", qa.get("claim_ids"), []
        else:
            brief = state.get("brief") or {}
            self.text = brief.get("markdown") or ""
            self.text_claim_ids, self.text_event_ids = brief.get("claim_ids"), brief.get("event_ids") or []
        self.issues: list[ReviewIssue] = []
        self._seen: set[tuple] = set()

    def add(self, code: str, target: str, detail: str, agent: str | None, rule_id: str) -> None:
        key = (code, target, agent)
        if key in self._seen:
            return
        self._seen.add(key)
        self.issues.append({"code": code, "target": target, "detail": detail, "send_back_to": agent,
                            "rule_id": rule_id, "severity": "blocking"})  # fmt: skip

    def agent_for(self, computed_by: str | None) -> str:
        """The agent that must redo a record (unknown writers fall back to the text's author)."""
        return computed_by if computed_by in UPSTREAM_ORDER else self.owner

    def assessments(self) -> dict:
        """Today's assessments, or the carried-forward ones on a quiet day."""
        today = self.state.get("assessments") or {}
        if today or not self.state.get("quiet_day"):
            return today
        return (self.state.get("previous") or {}).get("assessments") or {}

    def counted(self, event_id: str) -> bool:
        return bool((self.status.get(event_id) or {}).get("counts_toward_risk"))

    def excluded(self, event_id: str) -> bool:
        return (self.status.get(event_id) or {}).get("status") in ("dismissed", "quarantined")


# --------------------------------------------------------------------------- text (brief or answer)


def _check_text(ctx: _Context) -> None:
    text, owner = ctx.text, ctx.owner
    for token in guardrails.untagged_numbers(text):
        ctx.add("unsourced_number", owner, f"number {token!r} is not a claim marker", owner, "R-PROV-01")
    for shown, claim_id in guardrails.claim_markers(text):
        rec = lookup_claim(ctx.state, claim_id)
        if rec is None:
            agent = _writer_of_missing_claim(ctx, claim_id)
            ctx.add("unsourced_number", claim_id, f"marker {shown!r} has no provenance record", agent, "R-PROV-01")
        elif shown != _shown(rec):
            ctx.add("shown_value_mismatch", claim_id, f"shows {shown!r}, record formats as {_shown(rec)!r}", owner,
                    "R-PROV-04")  # fmt: skip
    marked = set()
    for quote, event_id in guardrails.event_markers(text):
        marked.add(event_id)
        _check_event_marker(ctx, quote, event_id)
    for event_id in ctx.text_event_ids:
        if event_id not in marked:
            ctx.add("missing_event_marker", event_id, "event listed in the brief without a quoted marker", owner,
                    "R-CITE-01")  # fmt: skip
    for phrase in guardrails.contains_advice(text):
        ctx.add("advice", owner, f"advice phrase {phrase!r}", owner, "R-NOADV-01")
    for item in guardrails.personal_data(text):
        ctx.add("personal_data", owner, f"possible personal data {item!r}", owner, "R-PII-01")
    if guardrails.contains_secret(text):
        ctx.add("secret", owner, "text contains a key or token", owner, "R-SEC-01")
    for sid in sorted(set(_SUPPLIER_MENTION.findall(guardrails.strip_markers(text))) - ctx.supplier_ids):
        ctx.add("out_of_scope_supplier", sid, f"{sid} is not one of the company's suppliers", owner, "R-SCOPE-01")


def _shown(rec: dict) -> str:
    try:
        return format_value(rec)
    except (KeyError, TypeError, ValueError):
        return "<unformattable>"


def _writer_of_missing_claim(ctx: _Context, claim_id: str) -> str:
    """A missing record listed by an assessment is Risk's fault; otherwise the text's author invented it."""
    for assessment in ctx.assessments().values():
        if claim_id in (assessment.get("claim_ids") or []):
            return "risk"
    if any(p.get("claim_id") == claim_id for p in (ctx.state.get("predictions") or {}).values()):
        return "prediction"
    return ctx.owner


def _check_event_marker(ctx: _Context, quote: str, event_id: str) -> None:
    event = ctx.events.get(event_id)
    if event is None:
        ctx.add("unknown_event", event_id, "event marker names an event that is not in state", ctx.owner, "R-CITE-01")
        return
    if event.get("quarantined") or (ctx.status.get(event_id) or {}).get("status") == "quarantined":
        ctx.add("quarantine_leak", event_id, "quarantined event appears in the text", ctx.owner, "R-QUAR-01")
        return
    sources = [c.get("quote") or "" for c in event.get("citations") or []] + [event.get("title") or ""]
    if not any(quote and quote in s for s in sources):
        ctx.add("misquote", event_id, f"quote {quote[:60]!r} is not verbatim in the event's citations", ctx.owner,
                "R-CITE-01")  # fmt: skip
    if not any(c.get("url") for c in event.get("citations") or []):
        ctx.add("uncited_event", event_id, "event has no source URL", "intelligence", "R-CITE-01")


# --------------------------------------------------------------------------- provenance


def _referenced_claims(ctx: _Context) -> dict[str, str]:
    """``{claim_id: who listed it}`` for every claim the text, assessments and predictions point to."""
    refs: dict[str, str] = {}
    for assessment in ctx.assessments().values():
        for cid in assessment.get("claim_ids") or []:
            refs.setdefault(cid, "risk")
    for prediction in (ctx.state.get("predictions") or {}).values():
        if prediction.get("claim_id"):
            refs.setdefault(prediction["claim_id"], "prediction")
    for cid in ctx.text_claim_ids or []:
        refs.setdefault(cid, ctx.owner)
    for _shown_value, cid in guardrails.claim_markers(ctx.text):
        refs.setdefault(cid, ctx.owner)
    return refs


def _check_claims(ctx: _Context) -> None:
    for claim_id, lister in sorted(_referenced_claims(ctx).items()):
        rec = lookup_claim(ctx.state, claim_id)
        if rec is None:
            ctx.add("unsourced_number", claim_id, "listed claim has no provenance record", lister, "R-PROV-01")
            continue
        agent = ctx.agent_for(rec.get("computed_by"))
        if rec.get("conflicts"):
            ctx.add("provenance_conflict", claim_id, "record carries reducer conflicts", agent, "R-PROV-03")
        problem = recompute(rec, ctx.state)
        if problem:
            ctx.add("provenance_mismatch", claim_id, problem, agent, "R-PROV-02")
        for src in rec.get("sources") or []:
            if src.get("published_at") and src["published_at"] > ctx.as_of:
                ctx.add("look_ahead", claim_id, f"source {src.get('ref_id')} dated {src['published_at']}", agent,
                        "R-LOOKAHEAD-01")  # fmt: skip
    for claim_id, rec in sorted((ctx.state.get("provenance") or {}).items()):
        if rec.get("conflicts"):
            ctx.add("provenance_conflict", claim_id, "record carries reducer conflicts",
                    ctx.agent_for(rec.get("computed_by")), "R-PROV-03")  # fmt: skip


def recompute(rec: dict, state: dict) -> str | None:
    """``None`` if the record re-computes to its value, else a one-line reason (``R-PROV-02``)."""
    tool = str(rec.get("tool") or "")
    if tool.startswith("model:"):
        preds = [p for p in (state.get("predictions") or {}).values() if p.get("claim_id") == rec.get("claim_id")]
        if not preds:
            previous = ((state.get("previous") or {}).get("predictions") or {}).values()
            preds = [p for p in previous if p.get("claim_id") == rec.get("claim_id")]
        if not preds:
            return "model claim has no matching prediction"
        return None if preds[0].get("p_late") == rec.get("value") else "model claim differs from predictions"
    if tool in HUMAN_TOOLS:
        kinds = {s.get("kind") for s in rec.get("sources") or []}
        return None if HUMAN_TOOLS[tool] in kinds else f"{tool} record without a {HUMAN_TOOLS[tool]} source"
    if tool == "archive":
        return None if rec.get("sources") else "archive record without sources"
    try:
        recomputed = risk_client.call_tool(tool, **dict(rec.get("inputs") or {}))["value"]
        verdict = risk_client.call_tool("compare", a=recomputed, b=rec.get("value"))
    except (risk_client.ToolError, TypeError, ValueError, KeyError) as exc:
        return f"re-running {tool!r} failed: {exc}"
    return (
        None if verdict["method_note"] == "equal" else f"re-computes to {recomputed!r}, recorded {rec.get('value')!r}"
    )


# --------------------------------------------------------------------------- assessments, events, predictions


def _check_assessments(ctx: _Context) -> None:
    for sid, a in sorted((ctx.state.get("assessments") or {}).items()):
        for metric, field in METRIC_FIELDS.items():
            claim_id = make_claim_id(a.get("as_of") or ctx.as_of, sid, metric)
            rec = lookup_claim(ctx.state, claim_id)
            if claim_id not in (a.get("claim_ids") or []) or rec is None:
                ctx.add("unsourced_number", claim_id, f"{sid} {field} has no provenance record", "risk", "R-PROV-01")
            elif rec.get("value") != a.get(field):
                ctx.add("assessment_mismatch", claim_id, f"{sid} {field}={a.get(field)!r}, record {rec.get('value')!r}",
                        "risk", "R-PROV-02")  # fmt: skip
        for event_id in a.get("driving_events") or []:
            event = ctx.events.get(event_id)
            if event is None:
                ctx.add("unknown_event", event_id, f"{sid} is driven by an event not in state", "risk", "R-CITE-01")
                continue
            if event.get("quarantined"):
                ctx.add("quarantine_leak", event_id, f"quarantined event drives {sid}", "risk", "R-QUAR-01")
            if not any(c.get("url") for c in event.get("citations") or []):
                ctx.add("uncited_event", event_id, f"event driving {sid} has no source URL", "intelligence",
                        "R-CITE-01")  # fmt: skip


def _check_events(ctx: _Context) -> None:
    matched = {m["event_id"] for m in ctx.state.get("matches") or []}
    for event_id, event in sorted(ctx.events.items()):
        for cite in event.get("citations") or []:
            if cite.get("published_at") and cite["published_at"] > ctx.as_of:
                ctx.add("look_ahead", event_id, f"citation {cite.get('ref_id')} dated {cite['published_at']}",
                        "intelligence", "R-LOOKAHEAD-01")  # fmt: skip
        effective = event.get("effective_date")
        if ctx.counted(event_id) and effective and effective > ctx.as_of:
            ctx.add("look_ahead", event_id, f"counted before its effective date {effective}", "intelligence",
                    "R-LOOKAHEAD-01")  # fmt: skip
        if event.get("verified") and not is_verified(event.get("citations") or []):
            ctx.add("false_verified", event_id, "marked verified but its citations do not verify it", "intelligence",
                    "R-VERIFY-01")  # fmt: skip
        if event.get("quarantined"):
            if event_id in matched:
                ctx.add("quarantine_leak", event_id, "quarantined event is matched to a supplier", "intelligence",
                        "R-QUAR-01")  # fmt: skip
            if ctx.counted(event_id):
                ctx.add("quarantine_leak", event_id, "quarantined event counts toward risk", "intelligence",
                        "R-QUAR-01")  # fmt: skip


def _check_predictions(ctx: _Context) -> None:
    for sid, p in sorted((ctx.state.get("predictions") or {}).items()):
        if p.get("max_data_date") and p["max_data_date"] > ctx.as_of:
            ctx.add("look_ahead", p.get("claim_id") or sid, f"{sid} uses data up to {p['max_data_date']}",
                    "prediction", "R-LOOKAHEAD-01")  # fmt: skip


def _check_scope(ctx: _Context) -> None:
    profile = ctx.supplier_ids
    for m in ctx.state.get("matches") or []:
        if m.get("supplier_id") not in profile:
            ctx.add("out_of_scope_supplier", m.get("supplier_id") or "?", "match to a supplier outside the profile",
                    "intelligence", "R-SCOPE-01")  # fmt: skip
    if ctx.mode == "qa":
        return
    predictions = set(ctx.state.get("predictions") or {})
    if predictions != profile:
        missing, extra = sorted(profile - predictions), sorted(predictions - profile)
        ctx.add("scope", "predictions", f"missing {missing}, outside the profile {extra}", "prediction", "R-SCOPE-01")
    assessed = set(ctx.assessments())
    if assessed != profile:
        missing, extra = sorted(profile - assessed), sorted(assessed - profile)
        ctx.add("scope", "assessments", f"missing {missing}, outside the profile {extra}", "risk", "R-SCOPE-01")


# --------------------------------------------------------------------------- escalations


def _raised(ctx: _Context, condition: str, subject: str | None = None) -> bool:
    return any(
        h["condition"] == condition and (subject is None or h["subject"] == subject)
        for h in ctx.state.get("hitl") or []
    )


def _check_escalations(ctx: _Context) -> None:
    rule = hitl.RULE_IDS
    low_conf = float(ctx.cfg["low_confidence"])
    for sid, a in sorted((ctx.state.get("assessments") or {}).items()):
        if a.get("carried_forward_from"):
            continue
        tier = a.get("tier")
        if tier == "critical" and not _raised(ctx, "CRITICAL_RISK", sid):
            ctx.add("missing_escalation", sid, "tier critical without CRITICAL_RISK", "risk", rule["CRITICAL_RISK"])
        if tier not in HIGH_OR_ABOVE:
            continue
        for event_id in a.get("driving_events") or []:
            event = ctx.events.get(event_id) or {}
            if not event or ctx.excluded(event_id):
                continue
            if not event.get("verified") and not _raised(ctx, "UNVERIFIED_SOURCE", event_id):
                ctx.add("missing_escalation", event_id, f"unverified event drives {sid} to {tier}", "risk",
                        rule["UNVERIFIED_SOURCE"])  # fmt: skip
            if float(event.get("confidence") or 0) < low_conf and not _raised(ctx, "LOW_CONFIDENCE", sid):
                ctx.add("missing_escalation", sid, f"low-confidence event {event_id} drives {sid} to {tier}", "risk",
                        rule["LOW_CONFIDENCE"])  # fmt: skip
    matched = {m["event_id"] for m in ctx.state.get("matches") or []}
    for event_id, event in sorted(ctx.events.items()):
        if event.get("quarantined"):
            if not _raised(ctx, "PROMPT_INJECTION", event_id):
                ctx.add("missing_escalation", event_id, "quarantined item without PROMPT_INJECTION", "intelligence",
                        rule["PROMPT_INJECTION"])  # fmt: skip
            continue
        fields = {c.get("field") for c in event.get("conflicts") or []} & {"rate_pct", "effective_date"}
        if (
            fields
            and names_one_measure(event)
            and event_id in matched
            and not ctx.excluded(event_id)
            and not _raised(ctx, "DATA_CONFLICT", event_id)
        ):
            ctx.add("missing_escalation", event_id, f"sources disagree on {sorted(fields)} without DATA_CONFLICT",
                    "intelligence", rule["DATA_CONFLICT"])  # fmt: skip
    for m in ctx.state.get("matches") or []:
        named = m.get("basis") == "sanctions_name" and not ctx.excluded(m["event_id"])
        if named and not _raised(ctx, "SANCTIONS_MATCH", m["supplier_id"]):
            ctx.add("missing_escalation", m["supplier_id"], "sanctions name match without SANCTIONS_MATCH",
                    "intelligence", rule["SANCTIONS_MATCH"])  # fmt: skip
    if ctx.mode == "qa":
        _check_qa_refusal(ctx)


def _check_qa_refusal(ctx: _Context) -> None:
    qa = ctx.state.get("qa") or {}
    intent = qa.get("intent") or guardrails.classify_question_rules(qa.get("question") or "")
    if intent == "advice":
        if not qa.get("refused"):
            ctx.add("advice_not_refused", "qa", "an advice request was answered instead of refused", "qa",
                    "R-NOADV-01")  # fmt: skip
        if not _raised(ctx, "ADVICE_REQUEST"):
            ctx.add("missing_escalation", "qa", "advice request without ADVICE_REQUEST", "qa",
                    hitl.RULE_IDS["ADVICE_REQUEST"])  # fmt: skip


def _check_fault(ctx: _Context) -> None:
    if (ctx.state.get("fault_injection") or {}).get(FAULT_ALWAYS_FAIL):
        ctx.add("fault_always_fail", ctx.owner, "fault injection review.always_fail (evaluation only)", ctx.owner,
                "R-EVAL-01")  # fmt: skip


# --------------------------------------------------------------------------- outcomes


def most_upstream(agents: list[str | None]) -> str | None:
    """The earliest agent in ``UPSTREAM_ORDER`` among ``agents`` (re-running it re-runs the rest)."""
    ranked = [a for a in agents if a in UPSTREAM_ORDER]
    return min(ranked, key=UPSTREAM_ORDER.index) if ranked else None


def _send_backs(blocking: list[ReviewIssue]) -> list[dict]:
    by_agent: dict[str, list[ReviewIssue]] = {}
    for issue in blocking:
        if issue["send_back_to"]:
            by_agent.setdefault(issue["send_back_to"], []).append(issue)
    messages = []
    for agent in sorted(by_agent, key=UPSTREAM_ORDER.index):
        found = by_agent[agent]
        codes = sorted({i["code"] for i in found})
        reason = f"review found {len(found)} issue(s): {', '.join(codes)}"
        messages += send_back(AGENT, agent, reason, issue_codes=codes, targets=sorted({i["target"] for i in found}))[
            "handoffs"
        ]
    return messages


def _review_limit(state: dict, blocking: list[ReviewIssue], iteration: int) -> list[dict]:
    codes = sorted({i["code"] for i in blocking})
    subject = "qa" if state.get("mode") == "qa" else "brief"
    reason = (
        f"Review failed {iteration} times. Open issues: {', '.join(codes)}. Approve to publish with the issues "
        "listed, send the work back once more, or stop."
    )
    details = {"iterations": iteration, "issues": blocking, "suggested_agent": most_upstream(
        [i["send_back_to"] for i in blocking])}  # fmt: skip
    evidence = f"review:{state.get('as_of')}:{','.join(codes)}"
    return hitl.raise_hitl(state, "REVIEW_LIMIT", subject, reason, AGENT, evidence, details)["hitl"]


def _critic(state: dict) -> tuple[list[ReviewIssue], list[dict]]:
    """Advisory issues from the LLM critic (online only); offline it logs its fallback and adds nothing."""
    ctx_text = (
        (state.get("qa") or {}).get("answer")
        if state.get("mode") == "qa"
        else (state.get("brief") or {}).get("markdown")
    )
    if not ctx_text:
        return [], []
    from src import llm

    as_of = str(state.get("as_of") or "")
    output, usage = llm.invoke(
        "review_critic",
        {"as_of": as_of, "mode": state.get("mode") or "daily", "document": sanitize_for_prompt(ctx_text, 12000)},
        agent=AGENT,
        as_of=as_of,
        schema=CriticOutput,
    )
    row = memory.log_tokens(
        AGENT, as_of, usage.get("input_tokens", 0), usage.get("output_tokens", 0), bool(usage.get("estimated", True)),
        bool(state.get("context_strategy", True)), model=usage.get("model"), prompt_version=usage.get("prompt_version"),
        latency_ms=usage.get("latency_ms"), fallback_reason=usage.get("fallback_reason"),
    )  # fmt: skip
    issues: list[ReviewIssue] = []
    for item in (output.issues if output else [])[:5]:
        issues.append({"code": f"critic:{_slug(item.code)}", "target": item.target[:80], "detail": item.detail[:300],
                       "send_back_to": None, "rule_id": "R-CRITIC-01", "severity": "advisory"})  # fmt: skip
    return issues, [row]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", text.lower()).strip("_")[:40] or "issue"


def summary(review: dict) -> dict[str, Any]:
    """Counts for dashboards and evals: blocking/advisory issues by code and by agent."""
    by_code: dict[str, int] = {}
    by_agent: dict[str, int] = {}
    for issue in review.get("issues") or []:
        if issue["severity"] != "blocking":
            continue
        by_code[issue["code"]] = by_code.get(issue["code"], 0) + 1
        agent = issue["send_back_to"] or "none"
        by_agent[agent] = by_agent.get(agent, 0) + 1
    return {"passed": review.get("passed"), "by_code": by_code, "by_agent": by_agent}
