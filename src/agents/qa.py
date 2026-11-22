"""Answer scoped supplier questions using saved evidence or the risk tool."""

import hashlib
import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from src import guardrails, hitl, llm, memory
from src.brief.render import output_dir
from src.brief.text import changed_claims, marker, write_prose
from src.messages import handoff
from src.provenance import direct_input_record, load_suppliers, make_claim_id, record, source_ref
from src.security import redact_secrets, sanitize_for_prompt, scan_untrusted_text
from src.tools import risk_client

AGENT = "qa"
_BOUNDARY = "Analysis of exposure only, not a recommendation."
_REDIRECT = "I can answer questions about a supplier's recorded risk or estimate exposure from a hypothetical delay."
_NUMBER_WORDS = dict(
    zip(
        ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"),
        range(13),
        strict=True,
    )
)
_DURATION = re.compile(
    r"(?<![\w.])(-?\d{1,5}(?:\.\d{1,2})?|" + "|".join(_NUMBER_WORDS) + r")\s+(day|week)s?\b", re.IGNORECASE
)
_SUPPLIER_ID = re.compile(r"\bS\d{2}\b", re.IGNORECASE)
_DAY = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_EXPOSURE_TOPIC = re.compile(r"\b(suppliers?|risk|exposure|brief|inventory|days of cover|replay)\b", re.IGNORECASE)
_COUNT_QUESTION = re.compile(r"\b(how many|count|number of)\b.*\bsuppliers?\b", re.IGNORECASE)
_FIELDS = (("risk_score", "Risk score"), ("days_of_cover", "Days of cover"), ("revenue_at_risk", "Revenue at risk"))


class ParsedDelay(BaseModel):
    """A literal quantity and unit as reported by the parser."""

    supplier_id: str | None
    amount: float | None
    unit: Literal["day", "week"] | None


def _supplier_ids(question: str, suppliers: list[dict]) -> set[str]:
    explicit = {value.upper() for value in _SUPPLIER_ID.findall(question)}
    if explicit:
        return explicit
    lowered = question.casefold()
    return {
        row["supplier_id"]
        for row in suppliers
        if any(
            re.search(rf"\b{re.escape(label.casefold())}\b", lowered)
            for label in (row["name"], row["name"].split()[0], row["city"], row["part"])
        )
    }


def _literal_delay(question: str) -> tuple[float, str] | None:
    matches = _DURATION.findall(question)
    if len(matches) != 1:
        return None
    amount, unit = matches[0]
    value = _NUMBER_WORDS.get(amount.casefold())
    parsed = float(amount) if value is None else float(value)
    return (parsed, unit.lower()) if parsed >= 0 else None


def _typed_delay(amount: float, unit: str, delay_days: float, as_of: str) -> tuple[dict, str]:
    if unit == "week" and not amount.is_integer():
        typed = direct_input_record(delay_days, "days", "delay_days", as_of)
        typed["inputs"].update(original_value=amount, original_unit="weeks")
        typed["formula"] = f"{amount:g} weeks (typed by the user) expressed in days"
        return typed, marker(typed)
    value = int(amount) if amount.is_integer() else amount
    typed = direct_input_record(value, "days" if unit == "day" else "count", f"delay_{unit}s", as_of)
    suffix = " week" if unit == "week" and amount == 1 else " weeks" if unit == "week" else ""
    return typed, marker(typed) + suffix


def _what_if(state: dict, question: str) -> tuple[str, dict, list[dict]]:
    suppliers = load_suppliers()
    ids = _supplier_ids(question, suppliers)
    literal = _literal_delay(question)
    parsed, usage = llm.invoke(
        "qa_parse",
        {
            "question": sanitize_for_prompt(question),
            "suppliers": "; ".join(f"{s['supplier_id']} {s['name']} ({s['city']}, {s['part']})" for s in suppliers),
        },
        agent=AGENT,
        as_of=state["as_of"],
        schema=ParsedDelay,
    )
    valid_ids = {row["supplier_id"] for row in suppliers}
    sid = next(iter(ids)) if len(ids) == 1 and ids <= valid_ids else None
    if parsed is not None:
        if parsed.supplier_id in ids and len(ids) == 1 and (parsed.amount, parsed.unit) == literal:
            sid = parsed.supplier_id
        else:
            usage = {**usage, "fallback_reason": "post_check_failed"}
    logs = [{**usage, "strategy": state.get("context_strategy", True)}]
    if not sid or literal is None:
        return "Please give one supplier and one delay in days or weeks.", {}, logs
    amount, unit = literal
    duration = timedelta(**{f"{unit}s": amount})
    delay_days = duration / timedelta(days=1)
    as_of = state["as_of"]
    try:
        result = risk_client.call_tool("what_if_delay", supplier_id=sid, delay_days=delay_days, as_of=as_of)
    except risk_client.ToolError:
        return "The archived inventory is unavailable for that supplier and date.", {}, logs
    typed, delay_text = _typed_delay(amount, unit, delay_days, as_of)
    typed["revision"] = state.get("revision", 0)
    cid = make_claim_id(as_of, "qa", f"what_if_{sid}_revenue_at_risk")
    inventory_date = re.search(r"inventory_date=(\d{4}-\d{2}-\d{2})", result.get("method_note") or "")
    sources = [
        source_ref("inventory", sid, published_at=inventory_date[1] if inventory_date else None),
        source_ref("company", sid),
    ]
    exposure = record(result["value"], "usd", result, sources, AGENT, as_of, state.get("revision", 0), claim_id=cid)
    answer = f"If {sid} is delayed by {delay_text}, revenue at risk is {marker(exposure)}.\n\n{_BOUNDARY}"
    return answer, {typed["claim_id"]: typed, cid: exposure}, logs


def _audit(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _factual(state: dict, question: str) -> tuple[str, dict]:
    day = min([state["as_of"], *_DAY.findall(question)])
    available = memory.finished_days(state["run_id"], day, inclusive=True)
    if not available:
        return f"No finished brief is available on or before {day} in this run.", {}
    saved = available[-1]
    as_of = saved["as_of"]
    audit = _audit(output_dir(state["run_id"], as_of) / "audit.json")
    provenance = {**(saved.get("provenance") or {}), **(audit.get("provenance") or {})}
    if _COUNT_QUESTION.search(question) and re.search(r"\b(flagged|high|critical)\b", question, re.IGNORECASE):
        priority = bool(re.search(r"\b(high|critical)\b", question, re.IGNORECASE))
        metric = "priority_suppliers" if priority else "flagged_suppliers"
        cid = make_claim_id(as_of, "brief", metric)
        if rec := provenance.get(cid):
            label = "Flagged suppliers at high or critical" if priority else "Flagged suppliers"
            return f"The saved brief for {as_of} records {label.lower()}: {marker(rec)}.", {cid: rec}
        return f"The finished brief for {as_of} has no saved count for that question.", {}
    suppliers = load_suppliers()
    ids = _supplier_ids(question, suppliers)
    if len(ids) != 1:
        return "Please name one supplier so I can find its recorded risk.", {}
    sid = next(iter(ids))
    if sid not in {s["supplier_id"] for s in suppliers}:
        return _REDIRECT, {}
    assessment = (audit.get("assessments") or saved.get("assessments") or {}).get(sid)
    if not assessment:
        return f"The finished brief for {as_of} has no risk assessment for {sid}.", {}
    lines = [f"The saved brief for {as_of} lists {sid} at tier {assessment['tier']}."]
    claims = {}
    for metric, label in _FIELDS:
        cid = next((cid for cid in assessment.get("claim_ids") or [] if cid.endswith(f"-{metric}")), None)
        if cid and cid in provenance:
            rec = provenance[cid]
            claims[cid] = rec
            lines.append(f"{label}: {marker(rec)}.")
    return "\n\n".join(lines), claims


def run(state: dict) -> dict:
    """Classify an untrusted question and return a grounded answer and any informational HITL."""
    raw = str((state.get("qa") or {}).get("question") or "")
    flags = scan_untrusted_text(raw)
    question = redact_secrets(raw)[:2000]
    key = hashlib.sha1(raw.encode()).hexdigest()[:8]
    records, logs, events = {}, [], []
    refused = False
    if flags:
        intent, answer, refused = "out_of_scope", "That question was flagged and was not followed.", True
        events = hitl.raise_hitl(
            state,
            "PROMPT_INJECTION",
            "qa",
            "Question flagged by the untrusted text scanner.",
            AGENT,
            f"injection:{key}",
            {"flags": flags},
        )["hitl"]
    else:
        intent = guardrails.classify_question(question)
        if (
            intent == "factual"
            and not _EXPOSURE_TOPIC.search(question)
            and not _supplier_ids(question, load_suppliers())
        ):
            intent = "out_of_scope"
        if intent == "advice":
            answer, refused = guardrails.NO_ADVICE_REFUSAL, True
            events = hitl.raise_hitl(
                state, "ADVICE_REQUEST", "qa", "A recommendation was requested and refused.", AGENT, f"advice:{key}"
            )["hitl"]
        elif intent == "out_of_scope":
            answer, refused = _REDIRECT, True
        elif intent == "what_if":
            answer, records, logs = _what_if(state, question)
        else:
            answer, records = _factual(state, question)
        if records:
            combined = {**state, "provenance": {**(state.get("provenance") or {}), **records}}
            answer, usage = write_prose("qa_answer", answer, combined, AGENT, question=sanitize_for_prompt(question))
            if intent == "what_if" and not answer.endswith(_BOUNDARY):
                answer = answer.replace(_BOUNDARY, "").rstrip() + f"\n\n{_BOUNDARY}"
            logs.append(usage)
    qa = {
        "question": question,
        "intent": intent,
        "answer": answer,
        "refused": refused,
        "claim_ids": sorted({cid for _, cid in guardrails.claim_markers(answer)}),
    }
    if state.get("revision", 0):
        records = changed_claims(state.get("provenance") or {}, records)
    return {
        "qa": qa,
        "provenance": records,
        "hitl": events,
        "token_log": logs,
        **handoff(AGENT, "orchestrator", f"Question handled ({intent})"),
    }
