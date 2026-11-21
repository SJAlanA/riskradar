# STUB: owned by Iris
"""Minimal stand-in for Iris's memory module (contract section 11); the real module replaces this file.

Events: the registry remembers the first day each event was seen (so ``new_event_ids`` lists only today's
new events), but nothing is carried forward as active from earlier days. Analyst decisions
and finished days are kept in ``MEMORY_DB`` (one JSON row per record, keyed by ``run_id``) so the graph,
the CLI and the dashboard work end to end: a decision is remembered the next day, ``previous_results``
feeds the quiet-day rule, and ``list_runs`` feeds the run history. Added by Ishitha for the walking
skeleton; Iris's real tables replace all of it.
"""

import json
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from src.provenance import load_config

FINISHED = ("complete", "quiet")


def _db() -> sqlite3.Connection:
    """One connection per call (parallel branches run in threads)."""
    path = Path(os.environ.get("MEMORY_DB") or "data/state/memory.sqlite")
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS analyst_decisions (run_id TEXT, evidence_key TEXT, row TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS event_registry (run_id TEXT, event_id TEXT, first_seen TEXT, "
        "PRIMARY KEY (run_id, event_id))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS day_results (run_id TEXT, as_of TEXT, status TEXT, open_hitl INTEGER, "
        "results TEXT, updated_at TEXT, PRIMARY KEY (run_id, as_of))"
    )
    return conn


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def should_alert(run_id: str, supplier_id: str, tier: str, as_of: str) -> bool:
    """The stub never suppresses (used by the Risk agent)."""
    return True


def register_events(run_id: str, events: list[dict], as_of: str) -> dict[str, str]:
    """``"new"`` on the first day an event is seen in this run (and on re-runs of that day), else ``"seen"``."""
    out = {}
    with closing(_db()) as conn, conn:
        for event in events:
            eid = event["event_id"]
            row = conn.execute("SELECT first_seen FROM event_registry WHERE run_id = ? AND event_id = ?",
                               (run_id, eid)).fetchone()  # fmt: skip
            if row is None or row[0] > as_of:
                conn.execute("INSERT OR REPLACE INTO event_registry VALUES (?, ?, ?)", (run_id, eid, as_of))
                out[eid] = "new"
            else:
                out[eid] = "new" if row[0] == as_of else "seen"
    return out


def active_events(run_id: str, as_of: str) -> list[dict]:
    return []


def lookup_decisions(
    run_id: str, condition: str | None = None, subject: str | None = None, evidence_key: str | None = None
) -> list[dict]:
    """Stored decisions for this run, oldest first, filtered by any of the given fields."""
    with closing(_db()) as conn:
        rows = [json.loads(r[0]) for r in conn.execute("SELECT row FROM analyst_decisions WHERE run_id = ? "
                                                       "ORDER BY rowid", (run_id,))]  # fmt: skip
    wanted = {"condition": condition, "subject": subject, "evidence_key": evidence_key}
    return [r for r in rows if all(v is None or r.get(k) == v for k, v in wanted.items())]


def record_decision(run_id: str, hitl_event: dict) -> None:
    """Store one resolved HITL event (called by src.hitl.apply_resolution)."""
    resolution = hitl_event.get("resolution") or {}
    row = {"run_id": run_id, "as_of": hitl_event.get("as_of"), "event_id": hitl_event.get("event_id"),
           "condition": hitl_event.get("condition"), "subject": hitl_event.get("subject"),
           "evidence_key": hitl_event.get("evidence_key"), "decision": resolution.get("decision"),
           "note": resolution.get("note"), "resolved_by": resolution.get("resolved_by"), "at": resolution.get("at")}  # fmt: skip
    with closing(_db()) as conn, conn:
        conn.execute("INSERT INTO analyst_decisions VALUES (?, ?, ?)", (run_id, row["evidence_key"], json.dumps(row)))


def get_checkpointer(db_path: str | None = None):
    """A SqliteSaver on ``CHECKPOINT_DB`` (default ``data/state/checkpoints.sqlite``)."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    path = Path(db_path or os.environ.get("CHECKPOINT_DB") or "data/state/checkpoints.sqlite")
    path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver(sqlite3.connect(path, check_same_thread=False))


def record_alerts(run_id: str, assessments: dict, as_of: str) -> None:
    """The stub keeps no alert history (should_alert never suppresses)."""


def save_day(run_id: str, as_of: str, results: dict) -> None:
    """Store a finished (or escalated) day: status, assessments, predictions, provenance, brief, hitl, headline."""
    open_hitl = sum(1 for h in results.get("hitl") or [] if h.get("status") == "open")
    with closing(_db()) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO day_results VALUES (?, ?, ?, ?, ?, ?)",
                     (run_id, as_of, results.get("status"), open_hitl, json.dumps(results, default=str), _now()))  # fmt: skip


def previous_results(run_id: str, as_of: str) -> dict:
    """The latest finished day before ``as_of``: ``{"as_of", "assessments", "predictions", "provenance", "summary"}``."""
    marks = ",".join("?" * len(FINISHED))
    with closing(_db()) as conn:
        row = conn.execute(f"SELECT as_of, results FROM day_results WHERE run_id = ? AND as_of < ? AND status IN "
                           f"({marks}) ORDER BY as_of DESC LIMIT 1", (run_id, as_of, *FINISHED)).fetchone()  # fmt: skip
    if row is None:
        return {}
    results = json.loads(row[1])
    return {"as_of": row[0], "assessments": results.get("assessments") or {},
            "predictions": results.get("predictions") or {}, "provenance": results.get("provenance") or {},
            "summary": results.get("headline") or ""}  # fmt: skip


def reset_run(run_id: str) -> None:
    """ADDED (not in contract section 11): forget one run's decisions, days and events (``run.py --demo``)."""
    with closing(_db()) as conn, conn:
        conn.execute("DELETE FROM analyst_decisions WHERE run_id = ?", (run_id,))
        conn.execute("DELETE FROM day_results WHERE run_id = ?", (run_id,))
        conn.execute("DELETE FROM event_registry WHERE run_id = ?", (run_id,))


def list_runs() -> list[dict]:
    """``[{"run_id", "as_of", "status", "open_hitl", "updated_at"}]``, newest day first."""
    with closing(_db()) as conn:
        rows = conn.execute("SELECT run_id, as_of, status, open_hitl, updated_at FROM day_results "
                            "ORDER BY as_of DESC, run_id").fetchall()  # fmt: skip
    keys = ("run_id", "as_of", "status", "open_hitl", "updated_at")
    return [dict(zip(keys, r, strict=True)) for r in rows]


def log_tokens(
    agent: str,
    as_of: str,
    input_tokens: int,
    output_tokens: int,
    estimated: bool,
    strategy: bool,
    model: str | None = None,
    prompt_version: str | None = None,
    latency_ms: int | None = None,
    fallback_reason: str | None = None,
) -> dict:
    price = load_config()["llm_prices_per_mtok"].get(model or "")
    cost = 0.0 if estimated or not price else (input_tokens * price["input"] + output_tokens * price["output"]) / 1e6
    return {"agent": agent, "as_of": as_of, "input_tokens": input_tokens, "output_tokens": output_tokens,
            "estimated": estimated, "strategy": strategy, "model": model, "prompt_version": prompt_version,
            "latency_ms": latency_ms, "fallback_reason": fallback_reason, "cost_usd": round(cost, 6)}  # fmt: skip
