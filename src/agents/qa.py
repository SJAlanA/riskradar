# STUB: owned by Iris
"""Minimal stand-in for Iris's Q&A agent (contract sections 6, 9, 12); her real agent replaces it.

Advice and out-of-scope questions get ``NO_ADVICE_REFUSAL`` (advice also raises the non-blocking
``ADVICE_REQUEST``). A what-if delay question ("What if S11 is delayed three weeks?") is answered with
the ``what_if_delay`` tool and claim markers. Anything else gets a plain "not supported by the stub" line.
"""

import hashlib
import re

from src import guardrails, hitl
from src.messages import handoff
from src.provenance import direct_input_record, format_value, make_claim_id, record, source_ref
from src.tools import risk_client

AGENT = "qa"
_SUPPLIER = re.compile(r"\bS\d{2}\b")
_DELAY = re.compile(r"\b(\d+|one|two|three|four|five|six|seven|eight)\s+(day|week)s?\b", re.IGNORECASE)
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}


def _delay_days(question: str) -> int | None:
    found = _DELAY.search(question)
    if not found:
        return None
    count = int(found.group(1)) if found.group(1).isdigit() else _WORDS[found.group(1).lower()]
    return count * (7 if found.group(2).lower() == "week" else 1)


def _what_if(state: dict, question: str) -> dict | None:
    supplier, delay = _SUPPLIER.search(question), _delay_days(question)
    if not supplier or delay is None:
        return None
    as_of, sid = state["as_of"], supplier.group(0)
    typed = direct_input_record(delay, "days", "delay_days", as_of)
    result = risk_client.call_tool("what_if_delay", supplier_id=sid, delay_days=delay, as_of=as_of)
    claim_id = make_claim_id(as_of, "qa", f"what_if_{sid}_revenue_at_risk")
    rar = record(result["value"], "usd", result, [source_ref("inventory", sid), source_ref("company", sid)], AGENT,
                 as_of, int(state.get("revision") or 0), claim_id=claim_id)  # fmt: skip
    answer = (
        f"If {sid} is delayed [[{format_value(typed)}|{typed['claim_id']}]], revenue at risk is "
        f"[[{format_value(rar)}|{claim_id}]] (latest inventory on or before {as_of})."
    )
    return {"answer": answer, "claim_ids": [typed["claim_id"], claim_id],
            "provenance": {typed["claim_id"]: typed, claim_id: rar}}  # fmt: skip


def run(state: dict) -> dict:
    """``qa`` (answer, claim ids, refused, intent), its ``provenance`` and any ``ADVICE_REQUEST``."""
    question = str((state.get("qa") or {}).get("question") or "")
    intent = guardrails.classify_question(question)
    qa = {"question": question, "intent": intent, "answer": "", "claim_ids": [], "refused": False}
    out: dict = {"provenance": {}, "hitl": []}
    if intent in guardrails.REFUSED_LABELS:
        qa.update(answer=guardrails.NO_ADVICE_REFUSAL, refused=True)
        if intent == "advice":
            key = f"advice:{hashlib.sha1(question.encode()).hexdigest()[:8]}"
            out["hitl"] = hitl.raise_hitl(state, "ADVICE_REQUEST", "qa", "A question asked for a recommendation; it "
                                          "was refused.", AGENT, key, {"question": question})["hitl"]  # fmt: skip
    else:
        answered = _what_if(state, question) if intent == "what_if" else None
        if answered:
            out["provenance"] = answered.pop("provenance")
            qa.update(answered)
        else:
            qa["answer"] = "The stand-in Q&A agent only answers what-if delay questions about one supplier."
    out["qa"] = qa
    return {**out, **handoff(AGENT, "orchestrator", f"question answered ({intent})")}
