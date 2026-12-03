"""Run every eval and regenerate the results tables in ``docs/metrics.md`` (contract section 19.5). Owner: Alan.

Discovers ``evals/<short>/*_eval.py``. Each eval exposes ``run(mode, quick) -> dict`` and writes its own
``evals/results/<short>_<name>.json``; an eval whose ``run`` takes fewer arguments is called with what it
accepts, and one without ``run`` has its ``main()`` called. One failing eval is recorded and never stops
the others. ``--quick`` is what CI runs: slow evals (the 60-day replay) keep their last full result.

    python -m evals.run_all [--quick] [--mode offline|replay|online] [--only guardrails,devops]

``--mode offline`` forces ``RISKRADAR_OFFLINE=1``; ``replay`` sets ``RISKRADAR_LLM_CACHE=replay`` (online
results from the committed cache, no key needed); ``online`` uses the key in the environment.
"""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import os
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals"
RESULTS = EVALS / "results"
METRICS_MD = ROOT / "docs" / "metrics.md"
START, END = "<!-- run_all:start -->", "<!-- run_all:end -->"
SKIP_DIRS = {"results", "labelling", "traces", "__pycache__"}
META = {"eval", "git_commit", "timestamp", "mode", "seed"}


def discover(only: set[str] | None = None) -> list[Path]:
    found = []
    for area in sorted(p for p in EVALS.iterdir() if p.is_dir() and p.name not in SKIP_DIRS):
        if only and area.name not in only:
            continue
        found += sorted(area.glob("*_eval.py"))
    return found


def _load(path: Path):
    """Import an eval by path (its folder goes on sys.path so ``from _common import ...`` works)."""
    for entry in (str(ROOT), str(path.parent)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    name = f"evals.{path.parent.name}.{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _call(module, mode: str, quick: bool):
    run = getattr(module, "run", None)
    if run is None:
        main = getattr(module, "main", None)
        if main is None:
            raise AttributeError("no run() or main()")
        argv, sys.argv = sys.argv, [module.__file__]
        try:
            return main() or {"called": "main()"}
        finally:
            sys.argv = argv
    params = inspect.signature(run).parameters
    kwargs = {k: v for k, v in (("mode", mode), ("quick", quick)) if k in params}
    return run(**kwargs)


def run_all(mode: str = "offline", quick: bool = False, only: set[str] | None = None) -> list[dict]:
    if mode == "offline":
        os.environ["RISKRADAR_OFFLINE"] = "1"
    elif mode == "replay":
        os.environ["RISKRADAR_LLM_CACHE"] = "replay"
    os.environ.setdefault("RISK_TOOLS_INPROCESS", "1")
    summary = []
    for path in discover(only):
        rel = path.relative_to(ROOT).as_posix()
        started = time.perf_counter()
        # Each eval starts from the same environment: some point RISKRADAR_INVENTORY_CSV at a fixture and do
        # not restore it, which made every later eval score the replay against the fixture's few rows.
        saved_env = dict(os.environ)
        try:
            out = _call(_load(path), mode, quick)
            status = (out or {}).get("status", "ok") if isinstance(out, dict) else "ok"
        except Exception as exc:  # noqa: BLE001 - one broken eval must not stop the others
            status = f"error: {type(exc).__name__}: {exc}"
            traceback.print_exc()
        finally:
            os.environ.clear()
            os.environ.update(saved_env)
        summary.append({"eval": rel, "status": status, "seconds": round(time.perf_counter() - started, 1)})
        print(f"{rel:<48} {status[:70]:<70} {summary[-1]['seconds']:>7}s", flush=True)
    write_metrics_md(summary, mode, quick)
    return summary


# --------------------------------------------------------------------------- docs/metrics.md


def _scalars(data: dict, prefix: str = "", depth: int = 0) -> list[tuple[str, object]]:
    """Top-level numbers, booleans and short strings (one level into ``arms``-style dicts)."""
    rows = []
    for key, value in data.items():
        if key in META or key.startswith("_"):
            continue
        name = f"{prefix}{key}"
        if isinstance(value, bool | int | float) or (isinstance(value, str) and len(value) <= 90):
            rows.append((name, value))
        elif isinstance(value, dict) and depth == 0 and key in ("arms", "metrics", "targets"):
            for sub, inner in value.items():
                if isinstance(inner, dict):
                    rows += _scalars(inner, f"{name}.{sub}.", depth + 1)
                else:
                    rows += _scalars({sub: inner}, f"{name}.", depth + 1)
    return rows[:24]


def _cell(value: object) -> str:
    text = json.dumps(value) if isinstance(value, bool) or value is None else str(value)
    return text.replace("|", "\\|")


def render(summary: list[dict], mode: str, quick: bool) -> str:
    lines = [
        START,
        (
            f"_Generated by `python -m evals.run_all{' --quick' if quick else ''} --mode {mode}` on "
            f"{datetime.now(UTC).date().isoformat()}. Do not edit between these markers; each area's discussion "
            "is in `docs/metrics/<area>.md`._"
        ),
        "",
        "### Runs",
        "",
        "| Eval | Status | Seconds |",
        "| --- | --- | --- |",
    ]
    lines += [f"| `{s['eval']}` | {_cell(s['status'])} | {s['seconds']} |" for s in summary]
    for path in sorted(RESULTS.glob("*.json")):
        if path.stem.endswith("_failures"):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        rows = _scalars(data)
        meta = ", ".join(f"{k} {data[k]}" for k in ("mode", "git_commit", "timestamp") if data.get(k))
        lines += ["", f"### `{path.name}`", "", f"_{meta}_" if meta else "", "", "| Metric | Value |", "| --- | --- |"]
        lines += [f"| {k} | {_cell(v)} |" for k, v in rows] or ["| (no scalar metrics) | |"]
    lines.append(END)
    return "\n".join(line for line in lines if line is not None) + "\n"


def write_metrics_md(summary: list[dict], mode: str, quick: bool) -> None:
    block = render(summary, mode, quick)
    if METRICS_MD.is_file():
        text = METRICS_MD.read_text(encoding="utf-8")
        if START in text and END in text:
            head, rest = text.split(START, 1)
            text = head + block.rstrip("\n") + rest.split(END, 1)[1]
        else:
            text = text.rstrip("\n") + "\n\n" + block
    else:
        text = (
            "# Metrics\n\nCompiled results of every eval (contract section 19.5). Prose and the report's tables are "
            "added at integration (Ishitha); the block below is regenerated by `python -m evals.run_all`.\n\n" + block
        )
    METRICS_MD.parent.mkdir(parents=True, exist_ok=True)
    METRICS_MD.write_text(text, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quick", action="store_true", help="fast evals only (CI); slow ones keep their last result")
    parser.add_argument("--mode", default="offline", choices=["offline", "replay", "online"])
    parser.add_argument("--only", help="comma-separated short area names, e.g. guardrails,devops")
    args = parser.parse_args()
    only = {a.strip() for a in args.only.split(",")} if args.only else None
    summary = run_all(args.mode, args.quick, only)
    errors = [s for s in summary if s["status"].startswith("error")]
    print(f"\n{len(summary)} evals, {len(errors)} errors; tables in {METRICS_MD.relative_to(ROOT)}")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
