"""Risk Radar dashboard (contract O3): Flask, server-rendered, offline, no JS build step. Owner: Ishitha.

``python -m src.dashboard`` serves http://localhost:8000. Pages: the overview (home), the review queue,
run history, suppliers, briefs and questions. Resolve resumes the paused day with ``Command(resume=...)`` through
``src.graph.resolve``, the same payload as ``run.py --resolve``.
"""

from __future__ import annotations

import secrets

from flask import Flask, abort, redirect, render_template, request, send_file, url_for

from src import hitl, memory
from src.dashboard import data
from src.dashboard.marked import render as render_marked
from src.data import archive
from src.graph import build_graph, next_qa_number, resolve, run_day
from src.provenance import format_value
from src.state import initial_state

EXAMPLE_QUESTIONS = (
    "What if S04 is delayed three weeks?",
    "What if S12 is delayed ten days?",
    "Should I switch suppliers for pressure sensors?",
)
TIER_CHOICES = data.TIERS
#: The sidebar's colour-theme switch. ``system`` follows the operating system; the choice is kept in a cookie
#: so the page needs no script (the CSP allows none inline).
THEMES = ("system", "light", "dark")
THEME_COOKIE = "theme"


def create_app(graph=None) -> Flask:
    app = Flask(__name__)
    app.config["GRAPH"] = graph or build_graph(checkpointer=memory.get_checkpointer())
    app.config["CSRF"] = secrets.token_urlsafe(24)
    app.jinja_env.globals.update(
        label=data.label,
        safe_url=data.safe_url,
        marked=render_marked,
        tiers=TIER_CHOICES,
        fmt=format_value,
        claim_for=data.claim_for,
        run_label=data.run_label,
        unmet_text=data.unmet_text,
    )

    def g():
        return app.config["GRAPH"]

    @app.context_processor
    def shell():
        """The sidebar's open-review count and colour theme, on every page."""
        theme = request.cookies.get(THEME_COOKIE)
        return {"open_count": len(data.queue(g())["open"]), "themes": THEMES,
                "theme": theme if theme in THEMES else "system"}  # fmt: skip

    @app.get("/theme/<mode>")
    def set_theme(mode: str):
        """Remember the colour theme and go back to the page the switch was on (local paths only)."""
        if mode not in THEMES:
            abort(404)
        target = request.args.get("next") or ""
        if not target.startswith("/") or target.startswith("//") or "\\" in target:
            target = url_for("overview")
        resp = redirect(target)
        resp.set_cookie(THEME_COOKIE, mode, max_age=365 * 24 * 3600, samesite="Lax", httponly=True)
        return resp

    @app.after_request
    def headers(resp):
        resp.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self'; img-src 'self' data:"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    def form_error(item_id: str, message: str):
        return queue_page(errors={item_id: message}, form=request.form), 400

    def queue_page(errors: dict | None = None, form=None, resumed: dict | None = None):
        q = data.queue(g())
        wanted = request.args.get("case") or next(iter(errors or {}), None) or (form or {}).get("event_id")
        selected = next((i for i in q["open"] if i["event"]["event_id"] == wanted), None) or next(iter(q["open"]), None)
        if selected:
            selected["evidence"] = data.evidence(selected)
            selected["options"] = data.decision_options(selected["event"])
        return render_template("queue.html", q=q, selected=selected, errors=errors or {}, form=form or {},
                               resumed=resumed, csrf=app.config["CSRF"], page="queue")  # fmt: skip

    @app.get("/")
    def overview():
        scenarios = data.scenarios()
        run_ids = data.order_runs(set(data.run_ids(g())) | {s["run_id"] for s in scenarios})
        run_id = request.args.get("run") or data.default_run(g())
        return render_template("overview.html", o=data.overview(g(), run_id), run_ids=run_ids, run_id=run_id,
                               scenario=data.scenario_for(run_id), ran=request.args.get("ran"),
                               csrf=app.config["CSRF"], page="overview")  # fmt: skip

    @app.post("/scenarios/run")
    def run_scenario():
        """Run a scripted scenario in-process, the same as ``run.py --scenario`` with ``--hitl-mode queue``.
        The scenario's run starts clean, its own ``hitl_resolutions`` are applied and any other case waits in
        the review queue."""
        import run
        from src.graph import reset_run

        if request.form.get("csrf") != app.config["CSRF"]:
            abort(400)
        scenario = data.scenario_for(request.form.get("run_id", ""))
        if scenario is None:
            abort(404)
        if scenario["unmet"]:
            return render_template("message.html", title="Scenario unavailable",
                                   text=f"{scenario['scenario_id']} needs data not in this checkout: "
                                        f"{', '.join(scenario['unmet'])}.", page="overview"), 409  # fmt: skip
        reset_run(g(), scenario["run_id"])
        memory.reset_run(scenario["run_id"])
        finals = run.run_scenario(str(scenario["path"]), graph=g(), resolver_mode="queue")
        if scenario["mode"] == "qa":
            return render_template("ask.html", run_ids=[scenario["run_id"]], days=archive.replay_days(),
                                   examples=EXAMPLE_QUESTIONS, answer=finals[-1], error=None,
                                   form={"question": (finals[-1].get("qa") or {}).get("question", ""),
                                         "as_of": finals[-1]["as_of"], "run_id": scenario["run_id"]},
                                   csrf=app.config["CSRF"], page="ask")  # fmt: skip
        return redirect(url_for("overview", run=scenario["run_id"], ran=scenario["scenario_id"]))

    @app.get("/queue")
    def index():
        resumed = None
        if request.args.get("resumed"):
            resumed = {"event_id": request.args["resumed"], "status": request.args.get("status", ""),
                       "waiting": request.args.get("waiting", "")}  # fmt: skip
        return queue_page(resumed=resumed)

    @app.post("/resolve")
    def resolve_event():
        f = request.form
        event_id, thread = f.get("event_id", ""), f.get("thread_id", "")
        if f.get("csrf") != app.config["CSRF"]:
            abort(400)
        item = next((i for i in data.queue(g())["open"] if i["event"]["event_id"] == event_id
                     and i["thread_id"] == thread), None)  # fmt: skip
        if item is None:
            return form_error(event_id, "This review is no longer open. It may have been resolved elsewhere.")
        event, decision = item["event"], f.get("decision", "")
        note, who = f.get("note", "").strip(), f.get("resolved_by", "").strip()
        if decision not in event["allowed_decisions"]:
            allowed = ", ".join(data.label(d) for d in event["allowed_decisions"])
            return form_error(event_id, f"Choose one of the allowed decisions: {allowed}.")
        if not note:
            return form_error(event_id, "Add a note that explains the decision.")
        if not who:
            return form_error(event_id, "Add your name so the decision is attributed.")
        updates = {}
        if decision == "override":
            if f.get("tier") not in TIER_CHOICES:
                return form_error(event_id, "Override needs the tier you are setting.")
            updates = {"tier": f["tier"]}
        payload = {"event_id": event_id, "decision": decision, "note": note, "resolved_by": who, "updates": updates}
        result = resolve(g(), thread, payload)
        if not result["ok"]:
            return form_error(event_id, result["error"])
        waiting = (result["waiting"] or {}).get("event_id", "")
        status = "awaiting_human" if waiting else result["state"].get("status", "")
        return redirect(url_for("index", resumed=event_id, status=status, waiting=waiting, _anchor="main"))

    @app.get("/runs")
    def runs():
        return render_template("runs.html", rows=data.runs(g()), page="runs")

    @app.get("/runs/<run_id>/<as_of>")
    def day(run_id: str, as_of: str):
        state = data.day_state(g(), run_id, as_of)
        if not state:
            abort(404)
        return render_template("day.html", s=state, page="runs", has_file=bool(data.brief_file(run_id, as_of)))

    @app.get("/runs/<run_id>/<as_of>/brief.html")
    def brief_file(run_id: str, as_of: str):
        path = data.brief_file(run_id, as_of)
        if path is None:
            abort(404)
        return send_file(path, mimetype="text/html")

    @app.get("/suppliers")
    def suppliers():
        run_ids = data.run_ids(g())
        run_id = request.args.get("run") or data.default_run(g())
        as_of, latest = data.latest_assessments(g(), run_id)
        return render_template("suppliers.html", suppliers=data.suppliers(), run_ids=run_ids, run_id=run_id,
                               as_of=as_of, s=latest, page="suppliers")  # fmt: skip

    @app.get("/suppliers/<supplier_id>")
    def supplier(supplier_id: str):
        info = next((s for s in data.suppliers() if s["supplier_id"] == supplier_id), None)
        if info is None:
            abort(404)
        run_ids = data.run_ids(g())
        run_id = request.args.get("run") or data.default_run(g())
        history = data.supplier_history(g(), run_id, supplier_id)
        scores = [(d["as_of"], d["assessment"]["risk_score"]) for d in history["days"] if d["assessment"]]
        p_late = [(d["as_of"], d["prediction"]["p_late"]) for d in history["days"] if d["prediction"]]
        return render_template("supplier.html", info=info, h=history, run_ids=run_ids, run_id=run_id,
                               score_chart=data.chart(scores, 0, 100), p_chart=data.chart(p_late, 0, 1),
                               page="suppliers")  # fmt: skip

    @app.route("/ask", methods=["GET", "POST"])
    def ask():
        run_ids = data.run_ids(g())
        days = archive.replay_days()
        answer = None
        error = None
        form = request.form if request.method == "POST" else request.args
        if request.method == "POST":
            if form.get("csrf") != app.config["CSRF"]:
                abort(400)
            question, as_of = form.get("question", "").strip(), form.get("as_of", "")
            run_id = form.get("run_id") or "replay"
            if not question:
                error = "Type a question."
            elif as_of not in days:
                error = "Choose a replay day."
            else:
                n = next_qa_number(g(), run_id)
                answer = run_day(g(), initial_state(run_id, as_of, "qa", qa={"question": question}), None, n=n)
        return render_template("ask.html", run_ids=run_ids or ["replay"], days=days, examples=EXAMPLE_QUESTIONS,
                               answer=answer, error=error, form=form, csrf=app.config["CSRF"], page="ask")  # fmt: skip

    @app.get("/favicon.ico")
    def favicon():
        """Browsers ask for /favicon.ico before reading the page's icon links."""
        return redirect(url_for("static", filename="favicon-32.png"), code=301)

    @app.errorhandler(404)
    def not_found(_exc):
        return render_template("message.html", title="Not found", text="There is nothing at this address.",
                               page=""), 404  # fmt: skip

    app.jinja_env.globals["DECISION_HELP"] = hitl.DECISION_HELP
    return app
