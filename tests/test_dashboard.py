"""Dashboard (Flask test client): queue, Resolve, validation, escaping, labels, the other pages."""

import re
from html.parser import HTMLParser

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import run
from src import hitl
from src.agents import intelligence
from src.dashboard import create_app
from src.graph import build_graph, run_day
from src.state import initial_state

SANCTIONS_DAY = "2026-08-20"  # the planted near-match waits for a human
INJECTED = '<script>alert("x")</script><img src=x onerror=alert(1)>'


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.setenv("RISK_TOOLS_INPROCESS", "1")
    real = intelligence.run_one

    def with_html_title(payload):
        out = real(payload)
        if payload["as_of"] == "2026-07-16" and payload["source"] == "news":
            event = {"event_id": "E-0000beef", "event_key": "x", "as_of": payload["as_of"], "source": "news",
                     "title": INJECTED, "category": "other", "countries": [], "hs_codes": [], "entities": [],
                     "severity": 1, "verified": False, "confidence": 0.0, "classifier": "rules", "quarantined": True,
                     "injection_flags": ["instruction_override"], "conflicts": [], "revision": 0,
                     "citations": [{"kind": "news", "ref_id": "N-1", "url": "javascript:alert(1)", "published_at":
                                    payload["as_of"], "quote": INJECTED, "field": None}]}  # fmt: skip
            out["events"] = {**out.get("events", {}), "E-0000beef": event}
            out["hitl"] = [*out.get("hitl", []), *hitl.raise_hitl(payload, "PROMPT_INJECTION", "E-0000beef", INJECTED,
                                                                  "intelligence", "injection:test")["hitl"]]  # fmt: skip
        return out

    monkeypatch.setattr(intelligence, "run_one", with_html_title)
    g = build_graph(checkpointer=InMemorySaver())
    with run.planted(True):
        run_day(g, initial_state("dash", SANCTIONS_DAY))
    run_day(g, initial_state("dash", "2026-07-16"))
    return g


@pytest.fixture
def client(graph):
    app = create_app(graph)
    app.testing = True
    return app.test_client()


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def sanctions_form(page: str) -> dict:
    event_id = re.search(
        r'id="(H-[0-9a-f]{8})"[^>]*>\s*<div class="q-head">\s*<h3 class="q-title">Sanctions', page
    ).group(1)
    return {"csrf": csrf(page), "event_id": event_id, "thread_id": f"dash:{SANCTIONS_DAY}"}


class Controls(HTMLParser):
    """Every visible form control and every label's target."""

    def __init__(self):
        super().__init__()
        self.controls, self.labelled = [], set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("input", "select", "textarea") and a.get("type") != "hidden":
            self.controls.append(a.get("id"))
        if tag == "label" and a.get("for"):
            self.labelled.add(a["for"])


def test_queue_lists_open_events_with_decision_help(client):
    page = client.get("/queue").get_data(as_text=True)
    assert "Sanctions match" in page and "blocks the day" in page
    assert hitl.DECISION_HELP["SANCTIONS_MATCH"]["dismiss"] in page
    assert "Resolve" in page


def test_resolve_resumes_the_day_and_lists_the_decision(client, graph):
    form = sanctions_form(client.get("/queue").get_data(as_text=True))
    resp = client.post(
        "/resolve", data={**form, "decision": "dismiss", "note": "Different entity", "resolved_by": "ana"}
    )
    assert resp.status_code == 302 and "resumed=" in resp.headers["Location"]
    page = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Run resumed." in page and "the day is now complete" in page
    assert "Different entity" in page and ">ana<" in page
    state = graph.get_state({"configurable": {"thread_id": f"dash:{SANCTIONS_DAY}"}}).values
    assert state["status"] == "complete"


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"decision": "override", "note": "n", "resolved_by": "a"}, "Choose one of the allowed decisions"),
        ({"decision": "send_back:risk", "note": "n", "resolved_by": "a"}, "Choose one of the allowed decisions"),
        ({"decision": "dismiss", "note": "", "resolved_by": "a"}, "Add a note"),
        ({"decision": "dismiss", "note": "n", "resolved_by": ""}, "Add your name"),
    ],
)
def test_invalid_resolutions_show_an_error_and_keep_the_day_paused(client, graph, extra, message):
    form = sanctions_form(client.get("/queue").get_data(as_text=True))
    resp = client.post("/resolve", data={**form, **extra})
    assert resp.status_code == 400 and message in resp.get_data(as_text=True)
    assert graph.get_state({"configurable": {"thread_id": f"dash:{SANCTIONS_DAY}"}}).next


def test_a_post_without_the_page_token_is_refused(client):
    form = sanctions_form(client.get("/queue").get_data(as_text=True))
    resp = client.post(
        "/resolve", data={**form, "csrf": "forged", "decision": "approve", "note": "n", "resolved_by": "a"}
    )
    assert resp.status_code == 400


def test_archive_html_is_escaped_and_bad_links_are_dropped(client):
    page = client.get("/queue").get_data(as_text=True)
    assert INJECTED not in page and "<script>alert" not in page and "onerror=alert(1)>" not in page
    assert "&lt;script&gt;" in page
    assert 'href="javascript:' not in page
    day = client.get("/runs/dash/2026-07-16").get_data(as_text=True)
    assert "<script>alert" not in day


@pytest.mark.parametrize("path", ["/queue", "/ask", "/suppliers"])
def test_every_form_control_has_a_label(client, path):
    parser = Controls()
    parser.feed(client.get(path).get_data(as_text=True))
    assert parser.controls, path
    assert None not in parser.controls
    assert set(parser.controls) <= parser.labelled


def test_overview_shows_the_run_open_reviews_and_ranked_suppliers(client):
    page = client.get("/").get_data(as_text=True)
    assert "Overview" in page and "Needs a decision" in page and "Sanctions match" in page
    assert (
        re.search(r"Supplier risk, 2026-\d\d-\d\d", page)
        and "Suppliers at elevated or above" in page
        and 'class="prov"' in page
    )
    assert INJECTED not in page and "<script>alert" not in page
    assert 'href="/queue?case=H-' in page


def test_runs_day_supplier_and_brief_pages(client):
    runs = client.get("/runs").get_data(as_text=True)
    assert SANCTIONS_DAY in runs and "awaiting human" in runs and "2026-07-16" in runs
    day = client.get("/runs/dash/2026-07-16").get_data(as_text=True)
    assert "Route trace" in day and "review passed on pass 1" in day and 'class="prov"' in day
    supplier = client.get("/suppliers/S15?run=dash").get_data(as_text=True)
    assert "Waiting on a human" in supplier and "Risk score" in supplier
    assert client.get("/runs/dash/2026-07-16/brief.html").status_code == 200
    assert client.get("/runs/dash/2026-07-16/../../etc/passwd").status_code == 404
    assert client.get("/suppliers/S99").status_code == 404


def test_ask_runs_the_question_flow(client):
    page = client.get("/ask").get_data(as_text=True)
    resp = client.post("/ask", data={"csrf": csrf(page), "question": "What if S04 is delayed three weeks?",
                                     "as_of": "2026-08-04", "run_id": "dash"})  # fmt: skip
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200 and "what if" in body and "answered" in body and 'class="prov"' in body
    refused = client.post("/ask", data={"csrf": csrf(page), "question": "Should I switch suppliers?",
                                        "as_of": "2026-08-04", "run_id": "dash"}).get_data(as_text=True)  # fmt: skip
    assert "Risk Radar is decision support" in refused and "refused" in refused


def test_pages_link_the_favicon_and_it_is_served(client):
    page = client.get("/").get_data(as_text=True)
    assert 'rel="icon" href="/static/favicon.svg"' in page and 'rel="apple-touch-icon"' in page
    assert client.get("/favicon.ico").status_code == 301
    for name in ("favicon.svg", "favicon-32.png", "apple-touch-icon.png"):
        assert client.get(f"/static/{name}").status_code == 200


def test_theme_switch_sets_the_page_theme_and_returns_to_the_page(client):
    page = client.get("/runs").get_data(as_text=True)
    assert '<html lang="en">' in page and 'href="/theme/light?next=/runs' in page
    resp = client.get("/theme/light", query_string={"next": "/runs?run=dash"})
    assert resp.status_code == 302 and resp.headers["Location"] == "/runs?run=dash"
    page = client.get("/runs").get_data(as_text=True)
    assert 'data-theme="light"' in page and re.search(r'href="/theme/light[^"]*" aria-current="true"', page)
    client.get("/theme/system")
    assert "data-theme" not in client.get("/").get_data(as_text=True)


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example/", "/\\evil.example", ""])
def test_theme_switch_never_redirects_off_the_dashboard(client, target):
    resp = client.get("/theme/dark", query_string={"next": target})
    assert resp.status_code == 302 and resp.headers["Location"] == "/"


def test_unknown_theme_is_not_found(client):
    assert client.get("/theme/blue").status_code == 404
