"""src/messages.py: message helpers return partial updates; lookups find the right messages."""

from src.messages import escalate, handoff, info, latest_for, send_back, send_backs_for


def test_helpers_return_one_message_partial_updates():
    for helper, kind in ((handoff, "handoff"), (escalate, "escalate"), (info, "info")):
        update = helper("risk", "orchestrator", "done", {"n": 1})
        assert update == {
            "handoffs": [
                {"from_agent": "risk", "to_agent": "orchestrator", "kind": kind, "reason": "done", "payload": {"n": 1}}
            ]
        }


def test_send_back_payload_shape():
    msg = send_back(
        "review",
        "risk",
        "formula mismatch",
        issue_codes=["PROV_MISMATCH", "NO_PROV"],
        targets=["C-2026-08-03-S04-risk_score"],
    )["handoffs"][0]
    assert msg["kind"] == "send_back"
    assert msg["payload"] == {
        "issue_codes": ["NO_PROV", "PROV_MISMATCH"],
        "targets": ["C-2026-08-03-S04-risk_score"],
        "updates": {},
    }


def test_lookups():
    state = {
        "handoffs": (
            send_back("review", "risk", "first", issue_codes=["A"])["handoffs"]
            + info("risk", "briefing", "fyi")["handoffs"]
            + send_back(
                "human_review", "risk", "override", issue_codes=["OVERRIDE"], updates={"S04": {"tier": "high"}}
            )["handoffs"]
            + handoff("risk", "orchestrator", "scored")["handoffs"]
        )
    }
    assert latest_for(state, "risk")["reason"] == "override"
    assert latest_for(state, "qa") is None
    assert [m["reason"] for m in send_backs_for(state, "risk")] == ["first", "override"]
    assert send_backs_for({}, "risk") == []
