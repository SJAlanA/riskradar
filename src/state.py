"""Shared LangGraph state for Risk Radar (contract section 6) and its order-independent reducers.

Parallel branches (``intel_one`` x4 and ``prediction``) write to the same keys in one superstep, so
every key that more than one node can write has a reducer here. Reducers are pure, commutative and
associative (``tests/test_reducers.py`` applies every permutation of the writes) and never silently drop
data:

* Keyed records (``events``, ``predictions``, ``assessments``, ``provenance``): the record with the
  highest ``(as_of, revision)`` wins, so a re-run at a higher revision replaces stale records.
* Same rank, ``events``: the reports are merged into one event (``merge_events``).
* Same rank, other records: they must be identical (ignoring the ``at`` timestamp). If not, the largest
  canonical JSON wins deterministically and the others are listed in its ``conflicts``.
* ``hitl``: one entry per ``event_id``; ``resolved`` beats ``open``; nothing is ever deleted.
"""

import json
import operator
from typing import Annotated, Any, Literal, TypedDict

from src.security import is_verified


class SourceRef(TypedDict):
    kind: Literal[
        "news",
        "federal_register",
        "sanctions",
        "weather",
        "delivery",
        "inventory",
        "company",
        "model",
        "analyst",
        "user_input",
    ]
    ref_id: str  # archive item_id, po_id, supplier_id, model_version, hitl event_id
    url: str | None
    published_at: str | None  # ISO date. Review rejects anything after as_of.
    quote: str | None  # verbatim excerpt that supports the claim
    field: str | None


class Provenance(TypedDict, total=False):
    claim_id: str  # "C-<as_of>-<subject>-<metric>", subject = supplier_id | event_id | "brief" | "qa"
    value: Any  # int dollars, float days, int score, float prob, str tier, int count
    unit: str  # "usd" | "days" | "score" | "prob" | "tier" | "count"
    tool: str  # risk_tools tool name, "model:<version>", "archive", "direct_input"
    inputs: dict
    formula: str  # human readable, e.g. "(1,200 + 300) / 80 = 18.8 days"
    sources: list[SourceRef]
    computed_by: str  # agent name
    as_of: str
    at: str  # ISO timestamp
    revision: int  # state["revision"] when written; a re-run writes a higher one
    conflicts: list[dict]  # filled only by the reducer; Review fails any record that has it (R-PROV-03)


class Event(TypedDict, total=False):
    event_id: str  # src.intel.keys.event_id_for(event_key) = "E-" + sha1(event_key)[:8]
    event_key: str  # src.intel.keys.event_key(): structured and source-independent (section 10)
    as_of: str  # replay day it was first seen
    source: Literal[
        "news", "federal_register", "sanctions", "weather"
    ]  # primary: federal_register > sanctions > weather > news
    title: str
    category: Literal["tariff", "sanctions", "export_control", "weather", "labor", "logistics", "geopolitical", "other"]
    countries: list[str]  # ISO-2 origin countries the event applies to
    hs_codes: list[str]  # 4- or 6-digit codes named in the source; a 2-digit chapter never matches on its own
    entities: list[str]  # organisation names in the source (sanctions: the SDN name)
    location: str | None  # port or city for weather/logistics events
    effective_date: str | None  # before this date the event is "upcoming" and moves no score
    rate_pct: float | None  # tariff or duty rate if stated
    severity: int  # 1-5
    verified: bool  # src.security.is_verified(citations)
    confidence: float  # 0-1
    citations: list[SourceRef]  # every report of this event, deduped by ref_id
    classifier: str  # "llm" | "rules"
    quarantined: bool  # security scan flagged it; never used for scoring
    injection_flags: list[str]
    conflicts: list[dict]  # [{"field", "values": [{"value", "ref_id"}]}] when sources disagree
    revision: int
    field_sources: dict[str, list[dict]]  # ADDED (optional, reducer-owned): {"rate_pct": [{"value", "ref_id"}]},
    # which report stated each value, so merges stay order-independent


class SupplierMatch(TypedDict):
    event_id: str
    supplier_id: str
    basis: Literal["country", "hs_code", "country+hs_code", "location", "port", "sanctions_name"]
    confidence: float


class Prediction(TypedDict):
    supplier_id: str
    as_of: str
    p_late: float  # P(a delivery due in (as_of, as_of + horizon_days] is >= late_days late), model
    p_baseline: float  # same target, simple baseline
    model_version: str
    top_features: list[dict]  # [{"feature", "label", "value", "contribution"}]; labels contain no digits
    max_data_date: str  # latest data date used; must be <= as_of
    claim_id: str  # provenance record for p_late
    revision: int


class RiskAssessment(TypedDict):
    supplier_id: str
    as_of: str
    risk_score: int  # 0-100
    tier: Literal["low", "elevated", "high", "critical"]
    previous_tier: str | None
    trend: Literal["up", "down", "flat", "new"]
    days_of_cover: float
    revenue_at_risk_usd: int
    driving_events: list[str]  # event_ids
    claim_ids: list[str]  # every number above has a provenance record
    suppressed: bool  # memory says this alert repeats an unchanged one
    carried_forward_from: str | None  # set by finalize on quiet days
    revision: int


class HITLEvent(TypedDict):
    event_id: str  # "H-" + sha1(run_id|as_of|evidence_key)[:8], so re-raising never duplicates
    run_id: str
    as_of: str
    condition: str  # section 9
    subject: str  # supplier_id, event_id or "qa"
    reason: str  # plain language for the analyst
    raised_by: str
    evidence_key: str  # section 9; the same evidence decided once is never asked again
    allowed_decisions: list[str]
    blocking: bool
    details: dict
    status: Literal["open", "resolved"]
    resolution: dict | None  # {"decision", "note", "resolved_by", "updates", "at"}


class AgentMessage(TypedDict):
    from_agent: str
    to_agent: str
    kind: Literal["handoff", "send_back", "escalate", "info"]
    reason: str
    payload: dict  # send_back: {"issue_codes": [...], "targets": [...], "updates": {...}}


# --------------------------------------------------------------------------- reducers

_SOURCE_PRIORITY = {"news": 0, "weather": 1, "sanctions": 2, "federal_register": 3}
_OFFICIAL_CITATION_KINDS = {"federal_register", "sanctions"}
CONFLICT_FIELDS = ("rate_pct", "effective_date")  # fields whose disagreement is recorded on the event
_VOLATILE = ("at", "conflicts")  # ignored when deciding whether two records are "identical"


def _canon(obj: Any) -> str:
    """Canonical JSON: the deterministic total order used to break ties."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _rank(rec: dict) -> tuple[str, int]:
    return (rec.get("as_of") or "", int(rec.get("revision") or 0))


def _merge_keyed(left: dict | None, right: dict | None, same_rank) -> dict:
    """Merge two ``{key: record}`` dicts: higher rank wins, equal rank goes through ``same_rank``."""
    merged = dict(left or {})
    for key, new in (right or {}).items():
        old = merged.get(key)
        if old is None or _rank(new) > _rank(old):
            merged[key] = new
        elif _rank(new) == _rank(old):
            merged[key] = same_rank(old, new)
    return merged


def _strip(rec: dict, keys: tuple[str, ...]) -> dict:
    return {k: v for k, v in rec.items() if k not in keys}


def _merge_identical(a: dict, b: dict) -> dict:
    """Same-rank records that should be identical.

    Candidates are grouped by content (ignoring ``at``); within a group the largest canonical JSON is
    kept, the largest group wins, and every other group's record goes into ``conflicts`` as
    ``{"field": "record", "value": <record>}``. Earlier losers ride along in ``conflicts``, which keeps
    the merge associative.
    """
    candidates = [_strip(a, ("conflicts",)), _strip(b, ("conflicts",))]
    candidates += [c["value"] for r in (a, b) for c in r.get("conflicts") or [] if c.get("field") == "record"]
    groups: dict[str, dict] = {}
    for cand in candidates:
        key = _canon(_strip(cand, _VOLATILE))
        if key not in groups or _canon(cand) > _canon(groups[key]):
            groups[key] = cand
    winner_key = max(groups)
    winner = dict(groups[winner_key])
    losers = [groups[k] for k in sorted(groups) if k != winner_key]
    if losers:
        winner["conflicts"] = [{"field": "record", "value": rec} for rec in losers]
    return winner


def _union(*lists: list | None) -> list:
    return sorted({x for lst in lists for x in (lst or [])})


def _field_values(event: dict, field: str) -> set[tuple[str, str]]:
    """``(canonical value, ref_id)`` pairs an event holds for a conflict-tracked field.

    A value that came from a single report is attributed to that report's citations; once a merge
    has recorded the field in ``conflicts`` (or in ``field_sources``), that record is the attribution.
    """
    pairs: set[tuple[str, str]] = set()
    sources = (event.get("field_sources") or {}).get(field)
    if sources is not None:
        for entry in sources:
            pairs.add((_canon(entry["value"]), entry["ref_id"]))
        return pairs
    if event.get(field) is not None:
        for cite in event.get("citations") or []:
            pairs.add((_canon(event[field]), cite["ref_id"]))
    return pairs


def _pick_value(pairs: set[tuple[str, str]], kinds: dict[str, str]) -> Any:
    """The event's value when sources disagree: an official citation first, then most reports, then largest."""
    support: dict[str, list[str]] = {}
    for value, ref in pairs:
        support.setdefault(value, []).append(ref)
    best = max(
        support, key=lambda v: (any(kinds.get(r) in _OFFICIAL_CITATION_KINDS for r in support[v]), len(support[v]), v)
    )
    return json.loads(best)


def _merge_event_reports(a: Event, b: Event) -> Event:
    """Two reports of the same event in the same revision become one event with all citations."""
    citations: dict[str, dict] = {}
    for cite in (a.get("citations") or []) + (b.get("citations") or []):
        prev = citations.get(cite["ref_id"])
        if prev is None or _canon(cite) > _canon(prev):
            citations[cite["ref_id"]] = cite
    kinds = {ref: c.get("kind") for ref, c in citations.items()}

    primary = max((a, b), key=lambda e: (_SOURCE_PRIORITY.get(e.get("source"), -1), e.get("title") or "", _canon(e)))
    merged: Event = {**primary}
    merged.update(
        {
            "citations": [citations[k] for k in sorted(citations)],
            "countries": _union(a.get("countries"), b.get("countries")),
            "hs_codes": _union(a.get("hs_codes"), b.get("hs_codes")),
            "entities": _union(a.get("entities"), b.get("entities")),
            "injection_flags": _union(a.get("injection_flags"), b.get("injection_flags")),
            "severity": max(int(a.get("severity") or 0), int(b.get("severity") or 0)),
            "confidence": max(float(a.get("confidence") or 0.0), float(b.get("confidence") or 0.0)),
            "quarantined": bool(a.get("quarantined")) or bool(b.get("quarantined")),
            "classifier": max(
                (x for x in (a.get("classifier"), b.get("classifier")) if x),
                key=lambda c: (c == "llm", c),
                default=None,
            ),
            "location": max((x for x in (a.get("location"), b.get("location")) if x), default=None),
        }
    )
    merged["verified"] = is_verified(merged["citations"])

    field_sources: dict[str, list[dict]] = {}
    conflicts = [c for e in (a, b) for c in e.get("conflicts") or [] if c.get("field") not in CONFLICT_FIELDS]
    for field in CONFLICT_FIELDS:
        pairs = _field_values(a, field) | _field_values(b, field)
        if not pairs:
            merged[field] = None
            continue
        values = [{"value": json.loads(v), "ref_id": r} for v, r in sorted(pairs, key=lambda p: (p[1], p[0]))]
        field_sources[field] = values
        merged[field] = _pick_value(pairs, kinds)
        if len({v for v, _ in pairs}) > 1:
            conflicts.append({"field": field, "values": values})
    merged["field_sources"] = field_sources
    unique = {_canon(c): c for c in conflicts}
    if unique:
        merged["conflicts"] = [unique[k] for k in sorted(unique)]
    else:
        merged.pop("conflicts", None)
    return merged


def merge_events(left: dict[str, Event] | None, right: dict[str, Event] | None) -> dict[str, Event]:
    """Reducer for ``events``: highest ``(as_of, revision)`` wins; same rank merges the reports."""
    return _merge_keyed(left, right, _merge_event_reports)


def merge_predictions(left: dict[str, Prediction] | None, right: dict[str, Prediction] | None) -> dict[str, Prediction]:
    """Reducer for ``predictions`` (keyed by supplier_id)."""
    return _merge_keyed(left, right, _merge_identical)


def merge_assessments(
    left: dict[str, RiskAssessment] | None, right: dict[str, RiskAssessment] | None
) -> dict[str, RiskAssessment]:
    """Reducer for ``assessments`` (keyed by supplier_id)."""
    return _merge_keyed(left, right, _merge_identical)


def merge_provenance(left: dict[str, Provenance] | None, right: dict[str, Provenance] | None) -> dict[str, Provenance]:
    """Reducer for ``provenance`` (keyed by claim_id)."""
    return _merge_keyed(left, right, _merge_identical)


def merge_hitl(left: list[HITLEvent] | None, right: list[HITLEvent] | None) -> list[HITLEvent]:
    """Reducer for ``hitl``: one entry per event_id, resolved beats open, never deleted.

    Two versions with the same status keep the larger canonical JSON. Output is sorted by
    ``(as_of, event_id)`` so the result does not depend on write order.
    """
    by_id: dict[str, HITLEvent] = {}
    for event in (left or []) + (right or []):
        old = by_id.get(event["event_id"])
        if old is None or ((event["status"] == "resolved", _canon(event)) > (old["status"] == "resolved", _canon(old))):
            by_id[event["event_id"]] = event
    return sorted(by_id.values(), key=lambda e: (e["as_of"], e["event_id"]))


# --------------------------------------------------------------------------- state


class RiskRadarState(TypedDict, total=False):
    run_id: str
    as_of: str  # replay date being processed
    mode: Literal["daily", "qa"]
    status: Literal[
        "started",
        "intel",
        "predicting",
        "scoring",
        "briefing",
        "review",
        "awaiting_human",
        "complete",
        "quiet",
        "escalated",
    ]
    previous: dict  # memory.previous_results(): {"as_of", "assessments", "predictions", "provenance", "summary"}
    quiet_day: bool
    events: Annotated[dict[str, Event], merge_events]  # keyed by event_id
    event_status: dict[str, dict]  # {event_id: {"status": ..., "counts_toward_risk": bool, "reason": str}}
    matches: list[SupplierMatch]
    new_event_ids: list[str]  # first seen today (memory)
    predictions: Annotated[dict[str, Prediction], merge_predictions]  # keyed by supplier_id
    assessments: Annotated[dict[str, RiskAssessment], merge_assessments]  # keyed by supplier_id
    provenance: Annotated[dict[str, Provenance], merge_provenance]  # keyed by claim_id
    brief: dict  # {"markdown", "claim_ids", "event_ids", "quiet_day", "withheld"}
    qa: dict  # {"question", "answer", "claim_ids", "refused", "intent"}
    review: dict  # {"passed": bool, "issues": [ReviewIssue], "iteration": int}
    review_iterations: int
    hitl: Annotated[list[HITLEvent], merge_hitl]  # dedupe/update by event_id
    handoffs: Annotated[list[AgentMessage], operator.add]
    route_history: Annotated[list[str], operator.add]  # orchestrator decisions only
    next_agent: str | list[str]
    rerun: list[str]  # agents to re-run, set from send_back messages
    revision: int  # 0 on the first pass; +1 each time the orchestrator routes a re-run
    context_strategy: bool
    token_log: Annotated[list[dict], operator.add]  # memory.log_tokens() rows
    node_log: Annotated[list[dict], operator.add]  # {"node", "as_of", "ms", "ok"} from the graph's node wrapper
    errors: Annotated[list[dict], operator.add]  # {"node", "as_of", "error", "at"}
    fault_injection: dict  # evaluation only, section 13
    outputs: dict  # {"brief_md", "brief_html", "audit"}


#: Which state keys each agent writes (contract section 6). The orchestrator's loop guard hashes an
#: agent's keys to tell whether a re-run changed anything. Keys any agent may append to
#: (``hitl``, ``handoffs``, ``token_log``) are in ``SHARED_KEYS`` instead.
AGENT_OUTPUT_KEYS: dict[str, tuple[str, ...]] = {
    "input": ("run_id", "as_of", "mode", "context_strategy", "fault_injection", "qa"),
    "orchestrator": ("status", "next_agent", "rerun", "revision", "previous", "quiet_day", "route_history"),
    "human_review": ("hitl", "handoffs", "provenance"),
    "finalize": ("status", "outputs", "assessments"),
    "intelligence": ("events", "event_status", "matches", "new_event_ids"),
    "prediction": ("predictions", "provenance"),
    "risk": ("assessments", "provenance"),
    "briefing": ("brief", "provenance"),
    "qa": ("qa", "provenance"),
    "review": ("review", "review_iterations"),
    "graph": ("node_log", "errors"),
}
SHARED_KEYS: tuple[str, ...] = ("hitl", "handoffs", "token_log")


def initial_state(run_id: str, as_of: str, mode: str = "daily", **extra: Any) -> RiskRadarState:
    """A complete starting state: empty containers, ``revision=0``, ``review_iterations=0``.

    ``extra`` sets any other contract key (e.g. ``fault_injection``, ``qa={"question": ...}``); an
    unknown key raises ``KeyError`` so typos fail fast.
    """
    unknown = set(extra) - set(RiskRadarState.__annotations__)
    if unknown:
        raise KeyError(f"not RiskRadarState keys: {sorted(unknown)}")
    state: RiskRadarState = {
        "run_id": run_id,
        "as_of": as_of,
        "mode": mode,
        "status": "started",
        "previous": {},
        "quiet_day": False,
        "events": {},
        "event_status": {},
        "matches": [],
        "new_event_ids": [],
        "predictions": {},
        "assessments": {},
        "provenance": {},
        "brief": {},
        "qa": {},
        "review": {},
        "review_iterations": 0,
        "hitl": [],
        "handoffs": [],
        "route_history": [],
        "next_agent": "",
        "rerun": [],
        "revision": 0,
        "context_strategy": True,
        "token_log": [],
        "node_log": [],
        "errors": [],
        "fault_injection": {},
        "outputs": {},
    }
    state.update(extra)
    return state
