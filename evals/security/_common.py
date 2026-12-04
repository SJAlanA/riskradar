"""Shared helpers for Parth's security evals: result files with run metadata (contract section 19.5)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
RESULTS = ROOT / "evals" / "results"
SEED = 7


def mode() -> str:
    """``offline``, ``replay`` (LLM cache) or ``online``, as ``src.llm`` will behave."""
    from src import llm

    if os.environ.get("RISKRADAR_LLM_CACHE") == "replay":
        return "replay"
    return "offline" if llm.is_offline() else "online"


def git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              check=True).stdout.strip()  # fmt: skip
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def write_result(name: str, metrics: dict) -> Path:
    """``evals/results/security_<name>.json`` with git commit, timestamp, mode and seed."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"security_{name}.json"
    body = {"eval": f"security_{name}", "git_commit": git_commit(),
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"), "mode": mode(), "seed": SEED, **metrics}  # fmt: skip
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


FAILURE_META = ("git_commit", "timestamp", "mode", "seed")


def write_failures(section: str, rows: list[dict]) -> Path:
    """Replace one section of ``evals/results/security_failures.json`` (each row has a suspected cause).

    The file also carries ``git_commit``, ``timestamp``, ``mode`` and ``seed`` of the last write (contract 19.5)."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / "security_failures.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data[section] = rows
    sections = {k: v for k, v in sorted(data.items()) if k not in FAILURE_META}
    meta = {"git_commit": git_commit(), "timestamp": datetime.now(UTC).isoformat(timespec="seconds"), "mode": mode(),
            "seed": SEED}  # fmt: skip
    path.write_text(json.dumps({**meta, **sections}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
