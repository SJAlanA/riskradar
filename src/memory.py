"""Run-scoped SQLite memory and LangGraph checkpoints."""

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from src.provenance import load_config
from src.state import Event, HITLEvent, RiskRadarState, merge_events

FINISHED = ("complete", "quiet")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS event_registry (
    run_id TEXT, event_id TEXT, first_seen TEXT, PRIMARY KEY (run_id, event_id)
);
CREATE TABLE IF NOT EXISTS event_observations (
    run_id TEXT, event_id TEXT, seen_on TEXT, event TEXT, PRIMARY KEY (run_id, event_id, seen_on)
);
CREATE TABLE IF NOT EXISTS analyst_decisions (run_id TEXT, evidence_key TEXT, row TEXT);
CREATE TABLE IF NOT EXISTS alert_history (
    run_id TEXT, supplier_id TEXT, as_of TEXT, tier TEXT, PRIMARY KEY (run_id, supplier_id, as_of)
);
CREATE TABLE IF NOT EXISTS day_results (
    run_id TEXT, as_of TEXT, status TEXT, open_hitl INTEGER, results TEXT, updated_at TEXT,
    PRIMARY KEY (run_id, as_of)
);
CREATE TABLE IF NOT EXISTS replay_progress (run_id TEXT PRIMARY KEY, start TEXT, end TEXT);
"""


@contextmanager
def _db(*, write: bool = False) -> Iterator[sqlite3.Connection]:
    path = Path(os.environ.get("MEMORY_DB") or "data/state/memory.sqlite")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA)
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn


def get_checkpointer(db_path: str | None = None) -> SqliteSaver:
    """Open a saver on its own connection. The caller owns the saver and connection."""
    location = db_path or os.environ.get("CHECKPOINT_DB") or "data/state/checkpoints.sqlite"
    if location != ":memory:":
        Path(location).parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver(sqlite3.connect(location, timeout=15, check_same_thread=False))


def register_events(run_id: str, events: list[Event], as_of: str) -> dict[str, str]:
    """Register observations. A rerun of an event's first day still sees it as new."""
    if not events:
        return {}
    status = {}
    with _db(write=True) as conn:
        for event in events:
            eid = event["event_id"]
            known = conn.execute(
                "SELECT first_seen FROM event_registry WHERE run_id=? AND event_id=?", (run_id, eid)
            ).fetchone()
            observed = event.get("as_of") or as_of
            if observed > as_of:
                continue
            first_seen = min(known["first_seen"], observed) if known else observed
            conn.execute("INSERT OR REPLACE INTO event_registry VALUES (?, ?, ?)", (run_id, eid, first_seen))
            status[eid] = "new" if first_seen == as_of else "seen"
            if observed != as_of and known:
                # Intelligence passes recalled events back to us. Reading them is not a new sighting.
                continue
            prior = conn.execute(
                "SELECT event FROM event_observations WHERE run_id=? AND event_id=? AND seen_on=?",
                (run_id, eid, observed),
            ).fetchone()
            observation = dict(event, as_of=observed)
            if prior:
                observation = merge_events({eid: json.loads(prior["event"])}, {eid: observation})[eid]
            conn.execute(
                "INSERT OR REPLACE INTO event_observations VALUES (?, ?, ?, ?)",
                (run_id, eid, observed, json.dumps(observation)),
            )
    return status


def registry_events(run_id: str, as_of: str) -> list[Event]:
    """Return the registry as it was known on the requested day."""
    with _db() as conn:
        rows = conn.execute(
            """SELECT event_registry.event_id, first_seen, seen_on, event
               FROM event_observations JOIN event_registry USING (run_id, event_id)
               WHERE run_id=? AND seen_on<=? ORDER BY event_id, seen_on""",
            (run_id, as_of),
        ).fetchall()
    events = {}
    for row in rows:
        eid, first_seen, seen_on, raw = row
        event = json.loads(raw)
        event["as_of"] = first_seen
        # Cross-day reports should merge their evidence even if their graph revision numbers differ.
        event["revision"] = 0
        if eid in events:
            prior = {k: v for k, v in events[eid].items() if k != "last_seen"}
            event = merge_events({eid: prior}, {eid: event})[eid]
        events[eid] = {**event, "last_seen": seen_on}
    return list(events.values())


def active_events(run_id: str, as_of: str) -> list[Event]:
    """Recall upcoming events and observations with a recent report or effective date."""
    cutoff = (date.fromisoformat(as_of) - timedelta(days=load_config()["event_active_days"])).isoformat()
    return [
        {k: v for k, v in event.items() if k != "last_seen"}
        for event in registry_events(run_id, as_of)
        if not event.get("quarantined") and max(event["last_seen"], event.get("effective_date") or "") >= cutoff
    ]


def should_alert(run_id: str, supplier_id: str, tier: str, as_of: str) -> bool:
    """Suppress repeats until the tier rises or the configured window expires."""
    with _db() as conn:
        row = conn.execute(
            """SELECT as_of, tier FROM alert_history
               WHERE run_id=? AND supplier_id=? AND as_of<? ORDER BY as_of DESC LIMIT 1""",
            (run_id, supplier_id, as_of),
        ).fetchone()
    cfg = load_config()
    return (
        row is None
        or cfg["tiers"][tier] > cfg["tiers"][row["tier"]]
        or (date.fromisoformat(as_of) - date.fromisoformat(row["as_of"])).days >= cfg["alert_suppression_days"]
    )


def record_alerts(run_id: str, assessments: dict, as_of: str) -> None:
    """Persist the supplier alerts that were actually eligible to appear in the brief."""
    rows = [
        (run_id, sid, as_of, assessment["tier"])
        for sid, assessment in assessments.items()
        if assessment.get("tier") in {"elevated", "high", "critical"}
        and not assessment.get("suppressed")
        and not assessment.get("carried_forward_from")
    ]
    with _db(write=True) as conn:
        conn.execute("DELETE FROM alert_history WHERE run_id=? AND as_of=?", (run_id, as_of))
        conn.executemany("INSERT INTO alert_history VALUES (?, ?, ?, ?)", rows)


def record_decision(run_id: str, hitl_event: HITLEvent) -> None:
    """Save a resolved HITL event once, even when its checkpoint gets retried."""
    resolution = hitl_event.get("resolution") or {}
    if not resolution.get("decision"):
        return
    row = {key: hitl_event.get(key) for key in ("event_id", "condition", "subject", "evidence_key", "as_of")}
    row.update({key: resolution.get(key) for key in ("decision", "note", "resolved_by", "at")})
    row.update(run_id=run_id, resolution=resolution)
    with _db(write=True) as conn:
        conn.execute(
            "DELETE FROM analyst_decisions WHERE run_id=? AND json_extract(row, '$.event_id')=?",
            (run_id, row["event_id"]),
        )
        conn.execute("INSERT INTO analyst_decisions VALUES (?, ?, ?)", (run_id, row["evidence_key"], json.dumps(row)))


def lookup_decisions(
    run_id: str, condition: str | None = None, subject: str | None = None, evidence_key: str | None = None
) -> list[dict]:
    """Return matching resolved decisions in replay order, oldest first."""
    with _db() as conn:
        rows = conn.execute(
            """SELECT row FROM analyst_decisions WHERE run_id=? AND (? IS NULL OR evidence_key=?)
               ORDER BY json_extract(row, '$.as_of'), rowid""",
            (run_id, evidence_key, evidence_key),
        ).fetchall()
    return [
        row
        for (raw,) in rows
        if (row := json.loads(raw))
        and (condition is None or condition == row.get("condition"))
        and (subject is None or subject == row.get("subject"))
    ]


def save_day(run_id: str, as_of: str, results: dict) -> None:
    """Upsert a day's latest status and results, including paused checkpoint summaries."""
    open_hitl = sum(h.get("status") == "open" for h in results.get("hitl") or [])
    now = datetime.now(UTC).isoformat(timespec="seconds")
    with _db(write=True) as conn:
        if results["status"] == "escalated":
            conn.execute("DELETE FROM alert_history WHERE run_id=? AND as_of=?", (run_id, as_of))
        conn.execute(
            "INSERT OR REPLACE INTO day_results VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, as_of, results["status"], open_hitl, json.dumps(results), now),
        )


def finished_days(run_id: str, before: str, *, inclusive: bool = False) -> list[dict]:
    """Finished snapshots in chronological order up to the caller's as-of date."""
    end = "as_of<=?" if inclusive else "as_of<?"
    with _db() as conn:
        rows = conn.execute(
            f"SELECT as_of, results FROM day_results WHERE run_id=? AND {end} AND status IN (?, ?) ORDER BY as_of",
            (run_id, before, *FINISHED),
        ).fetchall()
    return [{**json.loads(raw), "as_of": day} for day, raw in rows]


def previous_results(run_id: str, as_of: str) -> dict:
    """Latest finished previous day, plus a bounded rolling summary of actual headlines."""
    days = finished_days(run_id, as_of)
    if not days:
        return {}
    latest = days[-1]
    cap = load_config()["context_strategy"]["summary_words"]
    headlines = dict.fromkeys(day["headline"] for day in reversed(days) if day.get("headline"))
    words = " / ".join(reversed(headlines)).split()
    return {
        "as_of": latest["as_of"],
        "assessments": latest.get("assessments") or {},
        "predictions": latest.get("predictions") or {},
        "provenance": latest.get("provenance") or {},
        "summary": " ".join(words[-cap:]) if cap else "",
    }


def list_runs() -> list[dict]:
    """Return each recorded day in descending date order."""
    with _db() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT run_id, as_of, status, open_hitl, updated_at FROM day_results ORDER BY as_of DESC, run_id"
            )
        ]


def replay_window(run_id: str) -> tuple[str, str] | None:
    """Return the original date range of an existing replay."""
    with _db() as conn:
        row = conn.execute("SELECT start, end FROM replay_progress WHERE run_id=?", (run_id,)).fetchone()
    return tuple(row) if row else None


def save_replay_window(run_id: str, start: str, end: str) -> None:
    """Record the planned date range before a replay starts."""
    with _db(write=True) as conn:
        conn.execute("INSERT OR REPLACE INTO replay_progress VALUES (?, ?, ?)", (run_id, start, end))


def resume_summary(run_id: str) -> str:
    """Report completed days, pending review items, and the next unfinished day."""
    from src.data.archive import replay_days

    window = replay_window(run_id)
    days = [day for day in replay_days() if not window or window[0] <= day <= window[1]]
    known = {r["as_of"]: r for r in list_runs() if r["run_id"] == run_id and r["as_of"] in days}
    done = [day for day, row in known.items() if row["status"] != "awaiting_human"]
    pending = sum(row["open_hitl"] for row in known.values())
    next_day = next((day for day in days if day not in known), None)
    last = f"stopped after {max(known)}" if known else "has no recorded days"
    items = "item" if pending == 1 else "items"
    next_text = f"Next day: {next_day}." if next_day else "Replay date range exhausted."
    return f"Replay {run_id} {last}. {len(done)} of {len(days)} days done, {pending} {items} waiting for review. {next_text}"


def reset_run(run_id: str) -> None:
    """Clear SQLite memory for the named run, preserving other runs."""
    with _db(write=True) as conn:
        for table in (
            "event_registry",
            "event_observations",
            "alert_history",
            "analyst_decisions",
            "day_results",
            "replay_progress",
        ):
            conn.execute(f"DELETE FROM {table} WHERE run_id=?", (run_id,))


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


def apply_context_strategy(messages: list, state: RiskRadarState, enabled: bool) -> list:
    """Append bounded recall or the full pre-as-of transcript to the prompt messages."""
    from src.security import sanitize_for_prompt

    run_id, as_of = state["run_id"], state["as_of"]
    config = load_config()["context_strategy"]
    recalled = registry_events(run_id, as_of)
    if enabled:
        decisions = [d for d in lookup_decisions(run_id) if (d.get("as_of") or "") <= as_of]
        max_decisions = config["max_decisions"]
        recent = decisions[-max_decisions:] if max_decisions else []
        inactive = {"dismissed", "quarantined"}
        statuses = state.get("event_status") or {}
        events = [
            e
            for e in sorted(recalled, key=lambda item: item["last_seen"], reverse=True)
            if not e.get("quarantined") and statuses.get(e["event_id"], {}).get("status") not in inactive
        ]
        active_ids = {e["event_id"] for e in active_events(run_id, as_of)}
        events = [e for e in events if e["event_id"] in active_ids][: config["max_open_events"]]
        lines = ["Previous headlines: " + ((state.get("previous") or {}).get("summary") or "None.")]
        lines.extend(f"{d['as_of']} {d['condition']} {d['subject']}: {d['decision']}" for d in recent)
        lines.extend(
            f"{e['event_id']} {e.get('category') or 'event'} {e.get('effective_date') or e['as_of']}" for e in events
        )
    else:
        lines = [(day.get("brief") or {}).get("markdown") or "" for day in finished_days(run_id, as_of)]
        lines.extend(json.dumps(e, ensure_ascii=False) for e in recalled if not e.get("quarantined"))
    recall = "\n".join(lines)
    return [*messages, {"role": "user", "content": sanitize_for_prompt(recall, max_chars=max(1, 6 * len(recall)))}]
