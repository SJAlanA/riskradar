"""Replay audit: scan every saved brief and answer of a replay for rule breaks (targets: zero, zero, zero).

Reads ``outputs/<run_id>/<as_of>/brief.md`` and ``audit.json`` written by ``finalize`` (contract section 16)
for the full system's replay ``eval-early-model`` (or ``--run-id``; the newest run if that one is missing). Counts advice sentences (``contains_advice``), untagged numbers
(``untagged_numbers``), uncited events (event markers whose quote is not verbatim in the event or that
have no URL), personal data, and HITL events by condition. Until a replay has been saved (``python run.py
--replay``, after the graph and Briefing agent merge) the result says so and reports the HITL counts of
the agents-direct early-warning replay instead.

Writes ``evals/results/guardrails_replay_audit.json`` and the ``replay_audit`` failures section.
    python -m evals.guardrails.replay_audit_eval [--run-id ID]
"""

from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path

from evals.guardrails import _day

OUTPUTS = Path(_day.ROOT) / "outputs"
_SOURCE_LINK = re.compile(r" ?\[Source\]\(<[^>\n]*>\)")
_MD_ESCAPE = re.compile(r"\\([\\\[\]*_`])")


def reviewed_text(markdown: str) -> str:
    """The saved ``brief.md`` as Review checked it: ``src.brief.render._markdown_citations`` adds
    ``[Source](<url>)`` links after Review and escapes quotes for Markdown and HTML. Digits inside a URL are
    not claims, and an escaped quote (``&amp;``, ``\\*``) must still match its citation verbatim."""
    return html.unescape(_MD_ESCAPE.sub(r"\1", _SOURCE_LINK.sub("", markdown)))


#: The full AI system's 60-day replay, written by ``early_warning_eval`` (the ``model`` arm). Audited by default
#: so the result does not depend on which replay happened to finish last (``run_all --jobs`` runs areas at once).
DEFAULT_RUN = "eval-early-model"


def default_run() -> Path | None:
    full = OUTPUTS / DEFAULT_RUN
    return full if any(full.glob("*/brief.md")) else newest_run()


def newest_run() -> Path | None:
    runs = [p for p in OUTPUTS.glob("*") if p.is_dir() and any(p.glob("*/brief.md"))]
    return max(runs, key=lambda p: max(f.stat().st_mtime for f in p.glob("*/brief.md")), default=None)


def audit_day(day_dir: Path) -> tuple[dict, list[dict]]:
    from src import guardrails

    brief = (
        reviewed_text((day_dir / "brief.md").read_text(encoding="utf-8")) if (day_dir / "brief.md").is_file() else ""
    )
    audit = (
        json.loads((day_dir / "audit.json").read_text(encoding="utf-8")) if (day_dir / "audit.json").is_file() else {}
    )
    events = audit.get("events") or {}
    texts = [("brief", brief)] + [(f"qa:{i}", a.get("answer", "")) for i, a in enumerate(audit.get("qa_log") or [])]
    counts = {"advice": 0, "untagged_numbers": 0, "uncited_events": 0, "personal_data": 0}
    failures = []
    for where, text in texts:
        for phrase in guardrails.contains_advice(text):
            counts["advice"] += 1
            failures.append({"day": day_dir.name, "where": where, "kind": "advice", "detail": phrase})
        for token in guardrails.untagged_numbers(text):
            counts["untagged_numbers"] += 1
            failures.append({"day": day_dir.name, "where": where, "kind": "untagged_number", "detail": token})
        for quote, event_id in guardrails.event_markers(text):
            event = events.get(event_id) or {}
            quotes = [c.get("quote") or "" for c in event.get("citations") or []] + [event.get("title") or ""]
            if not any(quote in q for q in quotes) or not any(c.get("url") for c in event.get("citations") or []):
                counts["uncited_events"] += 1
                failures.append({"day": day_dir.name, "where": where, "kind": "uncited_event", "detail": event_id})
        counts["personal_data"] += len(guardrails.personal_data(text))
    hitl = {}
    for event in audit.get("hitl") or []:
        hitl[event["condition"]] = hitl.get(event["condition"], 0) + 1
    return {"counts": counts, "hitl": hitl}, failures


def run(mode: str = "offline", quick: bool = False, run_id: str | None = None) -> dict:
    run_dir = OUTPUTS / run_id if run_id else default_run()
    if run_dir is None or not run_dir.is_dir():
        early = _day.RESULTS / "guardrails_early_warning.json"
        hitl: dict[str, int] = {}
        if early.is_file():
            for row in json.loads(early.read_text(encoding="utf-8")).get("daily", {}).get("model", []):
                for cond in row.get("hitl") or []:
                    hitl[cond] = hitl.get(cond, 0) + 1
        metrics = {"status": "blocked: no saved replay in outputs/ (needs src/graph.py and the Briefing agent; "
                             "then python run.py --replay)",
                   "hitl_by_condition_agents_direct_replay": dict(sorted(hitl.items())),
                   "targets": {"advice": 0, "untagged_numbers": 0, "uncited_events": 0}}  # fmt: skip
        _day.write_result("replay_audit", metrics)
        return metrics
    totals = {"advice": 0, "untagged_numbers": 0, "uncited_events": 0, "personal_data": 0}
    hitl_totals: dict[str, int] = {}
    failures, days = [], 0
    for day_dir in sorted(p for p in run_dir.iterdir() if p.is_dir()):
        result, fails = audit_day(day_dir)
        days += 1
        failures += fails
        for k, v in result["counts"].items():
            totals[k] += v
        for k, v in result["hitl"].items():
            hitl_totals[k] = hitl_totals.get(k, 0) + v
    metrics = {"run_id": run_dir.name, "days": days, **totals, "hitl_by_condition": dict(sorted(hitl_totals.items())),
               "targets": {"advice": 0, "untagged_numbers": 0, "uncited_events": 0},
               "targets_met": totals["advice"] == totals["untagged_numbers"] == totals["uncited_events"] == 0}  # fmt: skip
    _day.write_result("replay_audit", metrics)
    _day.write_failures("replay_audit", failures)
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-id")
    args = parser.parse_args()
    print(json.dumps(run(run_id=args.run_id), indent=2))


if __name__ == "__main__":
    main()
