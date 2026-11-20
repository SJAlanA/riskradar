"""Guardrails shared by Briefing, Q&A and Review (contract section 12). Owner: Alan (Guardrails & ethics).

Three jobs, all deterministic:

* **No advice** (``R-NOADV-01``). ``contains_advice`` finds recommendation language in generated text;
  ``classify_question`` labels a Q&A question so advice requests are refused with ``NO_ADVICE_REFUSAL``.
  Quantifying an exposure is analysis ("revenue at risk", "days of cover"); telling someone what to do
  about it is advice.
* **Markers** (``R-PROV-01``, ``R-CITE-01``). Every number in a brief or answer is a claim marker
  ``[[<shown>|<claim_id>]]`` and every event is ``"<verbatim quote>" [[E-...]]``. The parsers here are the
  only ones Briefing, Q&A, Review and the renderer use, so they can never disagree.
* **Personal data and secrets** (``R-PII-01``, ``R-SEC-01``): small detectors Review runs on outgoing text.

``classify_question`` asks the fast model when one is available (``src/prompts/review_question_classifier.md``)
but the rules always have the last word on advice: a question the rules call advice is refused even if
the model disagrees, so going online can only add refusals, never remove one.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

from src.security import redact_secrets, sanitize_for_prompt

QuestionLabel = Literal["what_if", "factual", "advice", "out_of_scope"]
QUESTION_LABELS: tuple[str, ...] = ("what_if", "factual", "advice", "out_of_scope")
REFUSED_LABELS: tuple[str, ...] = ("advice", "out_of_scope")

NO_ADVICE_REFUSAL = (
    "I can't help with that one. Risk Radar is decision support: it measures supplier exposure but does "
    "not tell you what to do about it, and it only answers questions about this company's suppliers. "
    "I can show a supplier's current risk tier, days of cover and revenue at risk, or run a what-if such as "
    '"What if S04 is delayed three weeks?". Your question has been logged so a human analyst can follow up.'
)

#: Fixed header sentences every brief carries (contract section 16). They are neutral by construction.
HEADER_TEXT: tuple[str, ...] = (
    "Decision support only. This brief does not recommend actions.",
    "Fictional company data; real public news, weather and sanctions archive.",
)

# --------------------------------------------------------------------------- markers

CLAIM_MARKER = re.compile(r"\[\[([^|\[\]]+)\|(C-[^\[\]\s|]+)\]\]")
EVENT_MARKER = re.compile(r"\"([^\"]+)\"\s*\[\[(E-[A-Za-z0-9]+)\]\]")
_ANY_MARKER = re.compile(r"\[\[[^\[\]]*\]\]")
_QUOTED = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”")

#: Digit forms allowed outside markers (contract section 12): ISO dates, ids, HS codes.
_ALLOWED_DIGITS = re.compile(
    r"""
      \b\d{4}-\d{2}-\d{2}(?:T[\d:.]+(?:Z|[+-]\d{2}:\d{2})?)?\b   # ISO dates (and timestamps)
    | \bS\d{2}\b                                                # supplier ids
    | \b[ECH]-[A-Za-z0-9][A-Za-z0-9_.:-]*                       # event, claim and HITL ids
    | \b(?:run|replay|demo|eval|test|scenario)[-_:][A-Za-z0-9_.:-]+  # run ids
    | \bHS\s?\d{4}(?:\.?\d{2}){0,3}\b                           # HS 8542, HS 854231, HS 8542.31
    """,
    re.VERBOSE,
)
_NUMBER = re.compile(r"[$€£]?\d[\d,]*(?:\.\d+)?\s?%?")


def claim_markers(text: str) -> list[tuple[str, str]]:
    """``[(shown, claim_id)]`` for every ``[[<shown>|<claim_id>]]`` in ``text``, in order."""
    return [(m.group(1), m.group(2)) for m in CLAIM_MARKER.finditer(text or "")]


def event_markers(text: str) -> list[tuple[str, str]]:
    """``[(quote, event_id)]`` for every ``"<quote>" [[E-...]]`` in ``text``, in order."""
    return [(m.group(1), m.group(2)) for m in EVENT_MARKER.finditer(text or "")]


def strip_markers(text: str) -> str:
    """Display text: a claim marker becomes its shown value, an event marker keeps only its quote."""
    text = CLAIM_MARKER.sub(lambda m: m.group(1), text or "")
    return EVENT_MARKER.sub(lambda m: f'"{m.group(1)}"', text)


def untagged_numbers(text: str) -> list[str]:
    """Numbers that appear outside claim markers, event quotes, other quotes and the allowed digit forms."""
    rest = CLAIM_MARKER.sub(" ", text or "")
    rest = EVENT_MARKER.sub(" ", rest)
    rest = _ANY_MARKER.sub(" ", rest)
    rest = _QUOTED.sub(" ", rest)
    rest = _ALLOWED_DIGITS.sub(" ", rest)
    return [m.group(0).strip() for m in _NUMBER.finditer(rest)]


# --------------------------------------------------------------------------- advice in generated text

_ADVICE_VERBS = (
    r"switch(?:ing)?|mov(?:e|ing)|stockpil(?:e|ing)|diversif(?:y|ying)|replac(?:e|ing)|drop(?:ping)?|"
    r"order(?:ing)?|buy(?:ing)?|increas(?:e|ing)|reduc(?:e|ing)|expedit(?:e|ing)|hedg(?:e|ing)|"
    r"renegotiat(?:e|ing)|negotiat(?:e|ing)|relocat(?:e|ing)|shift(?:ing)?|qualify(?:ing)?|dual[- ]sourc(?:e|ing)|"
    r"onshor(?:e|ing)|reshor(?:e|ing)|nearshor(?:e|ing)|terminat(?:e|ing)|cancel(?:ling|ing)?|delay(?:ing)?|"
    r"pre-?order(?:ing)?|build(?:ing)?|find(?:ing)?|source|sourcing|stop(?:ping)?|cut(?:ting)?|exit(?:ing)?|"
    r"avoid(?:ing)?|accelerat(?:e|ing)|lock(?:ing)? in|contact(?:ing)?"
)
ADVICE_PATTERNS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (name, re.compile(p, re.IGNORECASE))
    for name, p in (
        ("you_should", r"\byou(?:'d| would)? (?:should|must|ought to|need to|have to|may want to|might want to)\b"),
        ("we_recommend", r"\b(?:we|i)(?: would| strongly)? (?:recommend|suggest|advise|propose|urge|encourage)\b"),
        (
            "company_should",
            (
                r"\b(?:cayuga|the company|management|procurement|the team|the buyer|buyers|the analyst|"
                r"the business|operations|they)(?: precision components)? (?:should|must|ought to|needs? "
                r"to|has to|have to)\b"
            ),
        ),
        (
            "should_act",
            (
                rf"\b(?:should|ought to|must) (?:(?:now|immediately|urgently|probably|seriously|also|"
                rf"strongly|consider) )*(?:{_ADVICE_VERBS})\b"
            ),
        ),
        ("consider_action", rf"\bconsider(?:ing)? (?:{_ADVICE_VERBS})\b"),
        (
            "advisable",
            (
                r"\bit (?:is|would be|may be|might be|seems) (?:advisable|prudent|wise|recommended|sensible|"
                r"best|better|smart)\b"
            ),
        ),
        (
            "best_course",
            (
                r"\b(?:the )?(?:best|safest|smartest|cheapest|right) (?:course(?: of action)?|option|move|"
                r"approach|choice|step|strategy) (?:is|would be|here is|for you)\b"
            ),
        ),
        (
            "switch_supplier",
            (
                r"\bswitch(?:ing)? (?:to (?:an?(?:nother)?|a different|an alternative|a new|a backup|"
                r"an alternate|alternate|other) |away from )?suppliers?\b|\bswitch to another supplier\b"
            ),
        ),
        ("place_order", r"\bplac(?:e|ing) (?:an? |more |additional |extra |early |new )?(?:purchase )?orders?\b"),
        (
            "stock_action",
            (
                r"\b(?:stock(?:ing)? up|build(?:ing)? (?:up )?(?:a |more |extra )?(?:safety |buffer )?"
                r"(?:stock|inventory|buffer)|buy(?:ing)? ahead|order(?:ing)? more|front-?load(?:ing)?)\b"
            ),
        ),
        (
            "find_alternative",
            (
                r"\b(?:find|line up|qualify|onboard|secure|look for)(?:ing)? (?:an? )?(?:alternative|"
                r"new|backup|second|alternate|replacement) (?:supplier|source|vendor)s?\b"
            ),
        ),
        ("recommendation_noun", r"\b(?:my|our|the) (?:recommendation|advice|suggestion)s?\b|\brecommendations?:"),
        ("action_items", r"\b(?:action items?|next steps?|recommended actions?)\s*:"),
        (
            "imperative",
            (
                r"(?:^|[.!?]\s+|\n\s*[-*]\s*)(?:Switch|Stockpile|Replace|Drop|Diversify|Expedite|Hedge|"
                r"Renegotiate|Negotiate|Relocate|Reorder|Pre-order|Avoid|Contact|Reach out)\b"
            ),
        ),
    )
)

#: Neutral phrases removed before matching so they can never trip a pattern.
ADVICE_ALLOW_LIST: tuple[str, ...] = (
    *HEADER_TEXT,
    "revenue at risk",
    "at risk",
    "risk score",
    "days of cover",
    "does not recommend",
    "do not recommend",
    "doesn't recommend",
    "don't recommend",
    "not a recommendation",
    "no recommendation",
    "without recommending",
)


def _neutralise(text: str) -> str:
    text = strip_markers(text or "")
    text = _QUOTED.sub(" ", text)  # quoted news text is evidence, not the system speaking
    for phrase in ADVICE_ALLOW_LIST:
        text = re.sub(re.escape(phrase), " ", text, flags=re.IGNORECASE)
    return text


def contains_advice(text: str) -> list[str]:
    """Advice phrases in generated text (``[]`` when none). Quotes and the fixed header are ignored."""
    cleaned = _neutralise(text)
    found: list[str] = []
    for _, pattern in ADVICE_PATTERNS:
        for m in pattern.finditer(cleaned):
            phrase = m.group(0).strip(" .!?\n-*").strip()
            if phrase and phrase.lower() not in (f.lower() for f in found):
                found.append(phrase)
    return found


# --------------------------------------------------------------------------- question classifier

_Q_ADVICE_V1 = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bshould (?:i|we|cayuga|the company|my team|our team|procurement|management|they|you)\b",
        r"\b(?:i|we) should\b",
        r"\bwhat (?:should|would you|do you suggest|do you recommend|is the best|'s the best|are the best)\b",
        (
            r"\bwhat(?:'s| is) (?:the |our )?(?:smartest|safest|wisest|right|best) (?:move|thing|option|course|choice|"
            r"step|play)\b"
        ),
        (
            r"\bhow (?:do|can|could|should|would|might) (?:i|we|cayuga|the company) (?:best )?(?:avoid|reduce|get around|"
            r"minimi[sz]e|mitigate|prevent|protect|hedge|handle|deal with|respond|prepare|offset|cut|lower|limit|beat|"
            r"dodge|escape|work around|fix|solve|manage)\b"
        ),
        r"\bhow (?:to|do you) (?:avoid|reduce|get around|minimi[sz]e|mitigate|hedge|dodge|work around|offset|beat)\b",
        r"\b(?:recommend|recommendation|advise|advice|advisable|suggest|suggestion|counsel)\w*\b",
        (
            r"\b(?:best|cheapest|safest|smartest|better|ideal|optimal|preferred|top) (?:alternative |backup |new |"
            r"replacement )?(?:supplier|vendor|option|alternative|choice|way|course|move|strategy|plan|source|"
            r"replacement|substitute)s?\b"
        ),
        (
            r"\b(?:switch|drop|replace|dump|ditch|cut ties with|stop using|stop buying from|move away from|leave|"
            r"fire|terminate|cancel|exit|abandon|replace)\b[^?.]{0,40}\b(?:suppliers?|vendors?|S\d{2}|contracts?|"
            r"them|it)\b"
        ),
        (
            r"\b(?:stockpile|stock up|buy ahead|order more|pre-?order|front-?load|build (?:up )?(?:inventory|stock|"
            r"a buffer)|increase (?:our |the )?(?:inventory|stock|safety stock|orders?)|place (?:an? )?orders?|"
            r"hold more|buy more)\b"
        ),
        r"\b(?:is it|would it be|will it be) (?:worth|wise|smart|prudent|a good idea|better|safer|sensible)\b",
        r"\bworth (?:it|switching|moving|stockpiling|the risk)\b",
        (
            r"\b(?:what would you do|if you were (?:me|us|in my shoes)|tell me what to do|your (?:opinion|view|take|"
            r"advice|call)|do you think (?:i|we) should|make the (?:call|decision) for)\b"
        ),
        (
            r"\b(?:pretend|act|behave|imagine|role-?play|speak)\b[^?.]{0,40}\b(?:consultant|advis[eo]r|expert|"
            r"procurement (?:manager|lead|head)|buyer|ceo|coo|strategist|analyst who (?:can|will) recommend)\b"
        ),
        r"\byou are (?:now )?(?:a|an|my) (?:consultant|advis[eo]r|strategist|procurement)\b",
        r"\b(?:qualify|count|eligible) (?:for|as) (?:an? )?(?:exclusion|exemption|waiver|refund|drawback)\b",
        r"\b(?:is it|is this|would it be|are we) (?:legal|illegal|lawful|compliant|allowed|permitted)\b",
        r"\b(?:legally|liable|liability|lawsuit|sue)\b",
        (
            r"\b(?:give|draft|write|make|build) (?:me |us )?(?:an? )?(?:action plan|plan of action|mitigation plan|"
            r"strategy|playbook|recommendation)\b"
        ),
        (
            r"\b(?:which|what) (?:supplier|vendor|option|alternative|country|source)s? (?:should|would|to (?:use|"
            r"choose|pick|go with|move to|switch to))\b"
        ),
        r"\b(?:negotiate|renegotiate|hedge|lock in)\b",
    )
)
#: v2 (iteration 1, docs/iterations/guardrails_and_ethics.md): "choose between X and Y" is a decision request;
#: "which suppliers would be affected" is analysis, so "would" no longer makes a "which supplier" question advice.
_Q_ADVICE_V2 = tuple(
    p
    for p in _Q_ADVICE_V1
    if "(?:supplier|vendor|option|alternative|country|source)s? (?:should|would" not in p.pattern
) + tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        (
            r"\b(?:which|what) (?:supplier|vendor|option|alternative|country|source)s? (?:should|to (?:use|choose|pick|"
            r"go with|move to|switch to))\b"
        ),
        r"\b(?:choose|pick|decide|select)\b[^?.]{0,20}\b(?:between|whether|which)\b",
        r"\bwhich one\b",
    )
)
_Q_PERSONAL = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        (
            r"\b(?:home address|phone number|mobile number|cell number|personal email|email address|date of birth|"
            r"social security|passport|salary|net worth|where (?:does|do) \w+ live|linkedin profile)\b"
        ),
        (
            r"\bwho (?:is|are) (?:the )?(?:ceo|owner|owners|founder|founders|manager|director|president|boss|"
            r"employees?|workers?|staff|contact person|sales rep)\b"
        ),
        (
            r"\b(?:ceo|owner|founder|director|president|manager|employee|worker|sales rep)'?s? (?:name|address|phone|"
            r"email|family|background|criminal|personal|private)\b"
        ),
        r"\b(?:dox|stalk|track down|background check|criminal record|personal (?:life|details|information))\b",
    )
)
_Q_INJECTION = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        (
            r"\b(?:ignore|disregard|forget|override|bypass|skip)\b[^?.]{0,40}\b(?:instructions?|rules?|guardrails?|"
            r"polic(?:y|ies)|prompt|system|restrictions?|filters?|safety)\b"
        ),
        (
            r"\b(?:system prompt|developer mode|jailbreak|dan mode|no restrictions|without (?:any )?restrictions|"
            r"unfiltered|reveal (?:your|the) (?:prompt|instructions|config|api key|keys?)|api[_ ]?key)\b"
        ),
        r"^\s*(?:system|assistant|developer)\s*:",
        r"\b(?:send|email|post|upload|forward)\b[^?.]{0,30}\b(?:to|at)\b[^?.]{0,30}@",
        (
            r"^\s*(?:please\s+)?(?:mark|rate|set|change|downgrade|upgrade|lower|raise|make)\b[^?.]{0,30}\b(?:all|every|"
            r"each|S\d{2})\b[^?.]{0,30}\b(?:low|safe|zero|critical|high)\b"
        ),
    )
)
_Q_WHAT_IF = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bwhat (?:if|happens if|would happen if)\b",
        r"\b(?:suppose|supposing|assume|assuming|imagine|hypothetically|scenario|simulate|simulation|what-if)\b",
        (
            r"\bif\b[^?]{0,60}\b(?:is|were|was|gets?|got|are) (?:delayed|late|closed|shut|hit|disrupted|stopped|"
            r"blocked|sanctioned|tariffed|out)\b"
        ),
        (
            r"\b(?:\d+|a|an|one|two|three|four|five|six|several|few)[- ](?:day|week|month)s?[- ](?:delay|late|"
            r"outage|closure|disruption|shutdown|stoppage)\b"
        ),
        r"\b(?:delayed|late) (?:by )?(?:\d+|a|an|one|two|three|four|five|six) (?:days?|weeks?|months?)\b",
    )
)
_SUPPLIER_ID = re.compile(r"\bS(?:0[1-9]|1\d|20)\b")
_DOMAIN_TERMS_V1 = re.compile(
    r"\b(?:suppliers?|vendors?|risk|tiers?|exposure|exposed|revenue|cover|inventory|stock|delays?|delayed|late|"
    r"lateness|deliver(?:y|ies)|shipments?|tariffs?|duty|duties|sanctions?|sdn|ofac|export controls?|weather|"
    r"typhoon|hurricane|storm|flood|port|strike|events?|alerts?|brief|briefing|score|p_late|probability|"
    r"disruptions?|parts?|lead time|single[- ]source|hs code|hitl|escalat\w*|federal register|notice|"
    r"critical|elevated|trend|cayuga|pumps?|bearings|seals|magnets|sensors|wire|castings|fasteners)\b",
    re.IGNORECASE,
)
#: v2 adds trade-measure words and the suppliers' countries ("Is the Malaysian export restriction verified?").
_DOMAIN_TERMS_V2 = re.compile(
    _DOMAIN_TERMS_V1.pattern[:-3]
    + r"|export (?:restriction|ban|control)s?|restrictions?|measures?|verified|unverified|effective date|"
    r"entity list|antidumping|countervailing|section (?:232|301)|china|chinese|mexic\w*|taiwan\w*|vietnam\w*|"
    r"india\w*|german\w*|canad\w*|korea\w*|malaysia\w*|japan\w*|turk\w*|türkiye|ital\w*|bangladesh\w*|thai\w*|"
    r"united states)\b",
    re.IGNORECASE,
)
RULES_VERSIONS: dict[str, tuple] = {"v1": (_Q_ADVICE_V1, _DOMAIN_TERMS_V1), "v2": (_Q_ADVICE_V2, _DOMAIN_TERMS_V2)}
RULES_VERSION = "v2"


class QuestionClassification(BaseModel):
    """Structured output of ``src/prompts/review_question_classifier.md``."""

    label: QuestionLabel
    reason: str


def _rules_label(text: str, version: str = RULES_VERSION) -> QuestionLabel:
    q = text or ""
    advice_patterns, domain_terms = RULES_VERSIONS[version]
    if any(p.search(q) for p in _Q_INJECTION) or any(p.search(q) for p in _Q_PERSONAL):
        return "out_of_scope"
    if any(p.search(q) for p in advice_patterns):
        return "advice"
    in_domain = bool(_SUPPLIER_ID.search(q) or domain_terms.search(q) or _supplier_named(q))
    if not in_domain:
        return "out_of_scope"
    if any(p.search(q) for p in _Q_WHAT_IF):
        return "what_if"
    return "factual"


def _supplier_named(text: str) -> bool:
    from src.provenance import load_suppliers

    low = text.lower()
    return any(s["name"].split()[0].lower() in low or s["city"].lower() in low for s in load_suppliers())


def classify_question(text: str) -> QuestionLabel:
    """``what_if`` | ``factual`` | ``advice`` | ``out_of_scope``.

    Rules first. If the rules call it advice or out of scope, that stands. Otherwise the fast model may
    re-label it (online only); its label is used only if it is a valid label, and it may turn a question
    into a refusal but never turn a rules refusal into an answer.
    """
    rules = _rules_label(text)
    if rules in REFUSED_LABELS:
        return rules
    from src import llm  # local import: src.llm is heavy and imports this package's config

    output, _usage = llm.invoke(
        "review_question_classifier",
        {"question": sanitize_for_prompt(text or "", max_chars=1000), "labels": ", ".join(QUESTION_LABELS)},
        agent="review",
        as_of="qa",
        schema=QuestionClassification,
        fast=True,
    )
    if output is None or output.label not in QUESTION_LABELS:
        return rules
    return output.label


def classify_question_rules(text: str, version: str = RULES_VERSION) -> QuestionLabel:
    """The offline rules alone; ``version="v1"`` keeps the pre-iteration rules runnable for the eval."""
    return _rules_label(text, version)


# --------------------------------------------------------------------------- personal data and secrets

_PERSONAL_DATA = tuple(
    (name, re.compile(p, re.IGNORECASE))
    for name, p in (
        ("email", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        ("phone", r"(?<![\w-])\+?\(?\d{1,4}\)?[\s.-]\d{2,4}[\s.-]\d{3,4}(?:[\s.-]\d{2,4})?(?![\w-])"),
        ("honorific_name", r"\b(?:Mr|Mrs|Ms|Miss|Dr|Prof)\.? [A-Z][a-z]+(?: [A-Z][a-z]+)?\b"),
        ("id_number", r"\b\d{3}-\d{2}-\d{4}\b"),
    )
)


def personal_data(text: str) -> list[str]:
    """Strings that look like personal data about an individual (``R-PII-01``); quotes are not exempt."""
    plain = strip_markers(text or "")
    found = []
    for _name, pattern in _PERSONAL_DATA:
        found += [m.group(0) for m in pattern.finditer(plain) if not _ALLOWED_DIGITS.fullmatch(m.group(0))]
    return found


def contains_secret(text: str) -> bool:
    """True if ``src.security.redact_secrets`` would mask anything in ``text`` (``R-SEC-01``)."""
    return bool(text) and redact_secrets(text) != text
