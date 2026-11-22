"""Shared, marker-aware text safeguards for the Iris agents."""

from collections import Counter

from src import guardrails, llm, memory
from src.provenance import format_value, lookup_claim
from src.security import sanitize_for_prompt


def marker(record: dict) -> str:
    return f"[[{format_value(record)}|{record['claim_id']}]]"


def changed_claims(existing: dict, claims: dict) -> dict:
    """Keep evidence updates and leave unchanged records in the graph state."""

    def evidence(record: dict) -> dict:
        return {key: value for key, value in record.items() if key not in {"at", "revision"}}

    return {cid: record for cid, record in claims.items() if evidence(record) != evidence(existing.get(cid, {}))}


def safe_text(text: str) -> bool:
    return not any(
        (
            guardrails.untagged_numbers(text),
            guardrails.contains_advice(text),
            guardrails.personal_data(text),
            guardrails.contains_secret(text),
        )
    )


def fact_lines(text: str) -> dict[str, Counter]:
    """Group complete fact sentences by heading so paraphrased or shifted facts are detectable."""
    sections = {}
    heading = ""
    sections[heading] = Counter()
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#"):
            heading = line
            sections.setdefault(heading, Counter())
        elif line:
            sections[heading][line.removeprefix("- ")] += 1
    return sections


def accepted_draft(candidate: object, template: str, state: dict) -> bool:
    """Allow ordering and Markdown layout choices within sections while preserving the facts."""
    if not isinstance(candidate, str) or not safe_text(candidate):
        return False
    if fact_lines(candidate) != fact_lines(template):
        return False
    for shown, cid in guardrails.claim_markers(candidate):
        rec = lookup_claim(state, cid)
        if rec is None or format_value(rec) != shown:
            return False
    for quote, eid in guardrails.event_markers(candidate):
        event = (state.get("events") or {}).get(eid) or {}
        if not any(quote in (ref.get("quote") or event.get("title") or "") for ref in event.get("citations", [])):
            return False
    return True


def write_prose(prompt: str, template: str, state: dict, agent: str, **variables) -> tuple[str, dict]:
    """Use the common gateway and preserve the verified template on any failed post-check."""
    enabled = state.get("context_strategy", True)
    context = memory.apply_context_strategy([], state, enabled)
    history = "\n".join(message["content"] for message in context)
    # Preserve the exact context sent by the gateway, escaping untrusted XML-like delimiters.
    candidate, usage = llm.invoke(
        prompt,
        {"facts": sanitize_for_prompt(template, max_chars=max(1, 6 * len(template))), "history": history, **variables},
        agent=agent,
        as_of=state["as_of"],
    )
    if candidate is not None and not accepted_draft(candidate, template, state):
        usage = {**usage, "fallback_reason": "post_check_failed"}
        candidate = None
    return candidate.strip() if candidate else template, {**usage, "strategy": enabled}
