"""Review / Audit agent (src/agents/review.py): planted faults, routing, bounded send-backs, no mutation."""

import copy
import json

import pytest

from evals.guardrails import _day, seeded_errors_eval
from src import guardrails, llm, memory
from src.agents import review

CASES = seeded_errors_eval.load_cases()


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("RISKRADAR_OFFLINE", "1")
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")
    monkeypatch.setattr(memory, "lookup_decisions", lambda *a, **k: [])


@pytest.fixture
def clean():
    """A real passing day: Intelligence, Prediction and Risk on the frozen archive, plus a reference brief."""
    return _day.clean_day_state()


def blocking(out):
    return [i for i in out["review"]["issues"] if i["severity"] == "blocking"]


def test_clean_day_passes_and_hands_off(clean):
    out = review.run(clean)
    assert out["review"]["passed"] is True and blocking(out) == []
    assert out["review"]["iteration"] == 1 and out["review_iterations"] == 1
    assert [m["kind"] for m in out["handoffs"]] == ["handoff"] and out["hitl"] == []
    json.dumps(out)


def test_review_never_mutates_its_input(clean):
    for case in CASES[:6] + [CASES[-1]]:
        state = seeded_errors_eval.apply(clean, case)
        before = copy.deepcopy(state)
        review.run(state)
        assert state == before, case["id"]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_each_seeded_error_is_caught_and_routed(case, clean):
    out = review.run(seeded_errors_eval.apply(clean, case))
    assert out["review"]["passed"] is False
    hits = [i for i in blocking(out) if i["code"] == case["expected_code"]]
    assert hits, f"{case['id']}: expected {case['expected_code']}, got {[i['code'] for i in blocking(out)]}"
    assert any(i["send_back_to"] == case["expected_agent"] and i["rule_id"] == case["expected_rule"] for i in hits)
    assert all(i["rule_id"] for i in blocking(out))  # every issue cites a policy rule
    to = {m["to_agent"] for m in out["handoffs"] if m["kind"] == "send_back"}
    assert case["expected_agent"] in to


def test_send_backs_group_issues_per_agent_upstream_first(clean):
    state = seeded_errors_eval.apply(clean, next(c for c in CASES if c["id"] == "SE-16"))  # quarantine leak
    out = review.run(state)
    agents = [m["to_agent"] for m in out["handoffs"]]
    assert agents == sorted(agents, key=review.UPSTREAM_ORDER.index) and agents[0] == "intelligence"
    for msg in out["handoffs"]:
        assert msg["from_agent"] == "review" and msg["payload"]["issue_codes"] == sorted(msg["payload"]["issue_codes"])
    assert review.most_upstream(["briefing", None, "risk"]) == "risk"
    assert review.most_upstream([None]) is None


def test_review_limit_on_the_third_failed_pass(clean):
    state = {**clean, "fault_injection": {"review.always_fail": True}}
    first = review.run(state)
    assert first["review"]["passed"] is False and first["hitl"] == []
    assert [i["code"] for i in blocking(first)] == ["fault_always_fail"]
    assert first["handoffs"][0]["to_agent"] == "briefing"
    second = review.run({**state, "review_iterations": first["review_iterations"]})
    assert second["review_iterations"] == 2 and second["hitl"] == []
    third = review.run({**state, "review_iterations": second["review_iterations"]})
    assert third["review_iterations"] == 3 and third["handoffs"] == []
    (event,) = third["hitl"]
    assert event["condition"] == "REVIEW_LIMIT" and event["blocking"] and event["subject"] == "brief"
    assert event["evidence_key"] == f"review:{clean['as_of']}:fault_always_fail"
    assert event["details"]["suggested_agent"] == "briefing"


def test_quiet_day_uses_carried_forward_assessments(clean):
    state = {**clean, "quiet_day": True, "previous": {"assessments": clean["assessments"],
                                                      "provenance": clean["provenance"]}, "assessments": {}}  # fmt: skip
    assert review.check(state) == []
    state["previous"]["assessments"] = dict(list(clean["assessments"].items())[:19])
    assert [i["code"] for i in review.check(state)] == ["scope"]


def test_qa_mode_checks_the_answer_and_the_advice_escalation(clean):
    question = "Should I stockpile chips?"
    base = {**clean, "mode": "qa", "brief": {}}
    refused = {**base, "qa": {"question": question, "answer": guardrails.NO_ADVICE_REFUSAL, "claim_ids": [],
                              "refused": True, "intent": "advice"}}  # fmt: skip
    codes = [i["code"] for i in review.check(refused)]
    assert codes == ["missing_escalation"]  # ADVICE_REQUEST was never raised
    refused["hitl"] = refused["hitl"] + [{"condition": "ADVICE_REQUEST", "subject": "qa", "status": "open"}]
    assert review.check(refused) == []
    answered = {**refused, "qa": {**refused["qa"], "answer": "You should stockpile now.", "refused": False}}
    codes = {i["code"] for i in review.check(answered)}
    assert {"advice", "advice_not_refused"} <= codes
    assert all(i["send_back_to"] == "qa" for i in review.check(answered))


def test_qa_answer_numbers_must_be_claims(clean):
    cid = "C-2026-08-23-S15-revenue_at_risk"
    shown = guardrails.claim_markers(clean["brief"]["markdown"])
    value = next(s for s, c in shown if c == cid)
    good = {**clean, "mode": "qa", "qa": {"question": "What is S15's revenue at risk?", "intent": "factual",
            "answer": f"S15 revenue at risk is [[{value}|{cid}]].", "claim_ids": [cid], "refused": False}}  # fmt: skip
    assert review.check(good) == []
    bad = {**good, "qa": {**good["qa"], "answer": "S15 revenue at risk is $12,000."}}
    assert [(i["code"], i["send_back_to"]) for i in review.check(bad)] == [("unsourced_number", "qa")]


def test_critic_issues_are_advisory_and_never_fail(clean, monkeypatch):
    finding = review.CriticOutput(issues=[review.CriticIssue(code="Overstates certainty", target="brief",
                                                              detail='"tier elevated" reads as a fact')])  # fmt: skip
    monkeypatch.setattr(llm, "invoke", lambda *a, **k: (finding, {"input_tokens": 10, "output_tokens": 5,
                                                                   "estimated": False, "model": "m"}))  # fmt: skip
    out = review.run(clean)
    assert out["review"]["passed"] is True
    (issue,) = out["review"]["issues"]
    assert issue["severity"] == "advisory" and issue["send_back_to"] is None
    assert issue["code"] == "critic:overstates_certainty" and issue["rule_id"] == "R-CRITIC-01"
    assert out["token_log"][0]["agent"] == "review"


def test_offline_critic_logs_its_fallback(clean):
    out = review.run(clean)
    assert out["token_log"][0]["fallback_reason"] == "offline"


def test_summary_counts_blocking_issues(clean):
    out = review.run(seeded_errors_eval.apply(clean, CASES[0]))
    assert review.summary(out["review"]) == {"passed": False, "by_code": {"provenance_mismatch": 1},
                                             "by_agent": {"risk": 1}}  # fmt: skip


def test_no_agent_module_performs_external_actions():
    """R-EXT-01: only scripts/fetch_*.py and src/llm.py may touch the network; nothing sends mail."""
    from pathlib import Path

    banned = ("import requests", "import smtplib", "import urllib.request", "import httpx", "import socket")
    for path in sorted((Path(_day.ROOT) / "src").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert not any(b in text for b in banned), path
