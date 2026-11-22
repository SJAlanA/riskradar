# STUB: owned by Iris
"""Minimal stand-in for Iris's renderer (contract section 16); her real ``render_outputs`` replaces it.

Writes ``outputs/<run_id>/<as_of>/brief.md``, ``brief.html`` and ``audit.json``. The header carries the
fixed decision-support text. A day that ends ``escalated`` gets a "results withheld" brief that says why.
``RISKRADAR_OUTPUT_DIR`` (ADDED, optional; default ``outputs``) lets tests write to a temporary directory.
"""

import html
import json
import os
from pathlib import Path

from src.guardrails import HEADER_TEXT, strip_markers

AUDIT_KEYS = ("run_id", "as_of", "mode", "status", "quiet_day", "events", "event_status", "matches", "predictions",
              "assessments", "provenance", "brief", "review", "review_iterations", "hitl", "route_history",
              "handoffs", "node_log", "errors", "token_log", "revision")  # fmt: skip


def output_dir(run_id: str, as_of: str) -> Path:
    return Path(os.environ.get("RISKRADAR_OUTPUT_DIR") or "outputs") / run_id / as_of


def _withheld_reason(state: dict) -> str:
    stops = [h for h in state.get("hitl") or [] if (h.get("resolution") or {}).get("decision") == "stop"]
    if stops:
        return f"An analyst stopped the day at {stops[0]['condition']} {stops[0]['event_id']}."
    if state.get("errors"):
        return f"The {state['errors'][0]['node']} step failed; the error is in audit.json."
    return "The day was escalated; see audit.json."


def render_outputs(state: dict) -> dict:
    """``{"brief_md", "brief_html", "audit"}`` paths for one finished day."""
    folder = output_dir(state["run_id"], state["as_of"])
    folder.mkdir(parents=True, exist_ok=True)
    header = "\n".join(f"> {line}" for line in HEADER_TEXT)
    if state.get("status") == "escalated":
        body = f"# Risk brief {state['as_of']}\n\nResults withheld. {_withheld_reason(state)}\n"
    else:
        body = strip_markers((state.get("brief") or {}).get("markdown") or "")
    markdown = f"{header}\n\n{body}"
    paths = {"brief_md": folder / "brief.md", "brief_html": folder / "brief.html", "audit": folder / "audit.json"}
    paths["brief_md"].write_text(markdown, encoding="utf-8")
    page = f"<!doctype html><meta charset='utf-8'><title>Risk brief {html.escape(state['as_of'])}</title>"
    paths["brief_html"].write_text(f"{page}<pre>{html.escape(markdown)}</pre>\n", encoding="utf-8")
    audit = {k: state.get(k) for k in AUDIT_KEYS}
    paths["audit"].write_text(json.dumps(audit, indent=1, default=str), encoding="utf-8")
    return {k: str(v) for k, v in paths.items()}
