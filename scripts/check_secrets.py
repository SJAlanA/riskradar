"""Fail if any tracked file contains something that looks like a real credential. Owner: Parth.

Run by CI (``secrets`` job) on every push. Scans every file ``git ls-files`` reports (or the whole tree
outside ``.git`` when git is unavailable), skipping binaries and files over 5 MB. A line can opt out with
the marker ``check-secrets: allow`` (for documented, obviously fake examples); placeholders such as
``ANTHROPIC_API_KEY=`` with an empty value never match. Matches are printed redacted.

    python scripts/check_secrets.py [paths...]
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 5 * 1024 * 1024
ALLOW_MARKER = "check-secrets: allow"
PLACEHOLDERS = ("your", "xxx", "placeholder", "changeme")
PATTERNS: dict[str, re.Pattern] = {
    "anthropic_key": re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    "openai_style_key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}"),
    "github_token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "slack_token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{20,}"),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "assigned_secret": re.compile(
        r"(?i)\b[A-Z0-9_]*(?:api[_-]?key|secret|token|password)[A-Z0-9_]*\s*[:=]\s*['\"]?([A-Za-z0-9_\-/+]{24,})['\"]?"
    ),
}


def tracked_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
        return [ROOT / p for p in out.decode().split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]


def _redact(text: str) -> str:
    return text[:6] + "***" if len(text) > 6 else "***"


def scan_text(text: str) -> list[tuple[int, str, str]]:
    """``(line number, pattern name, redacted match)`` for every suspicious string in ``text``."""
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if ALLOW_MARKER in line:
            continue
        for name, pattern in PATTERNS.items():
            for m in pattern.finditer(line):
                value = m.group(1) if m.groups() else m.group(0)
                if name == "assigned_secret" and (value.isdigit() or value.lower().startswith(PLACEHOLDERS)):
                    continue
                hits.append((n, name, _redact(m.group(0))))
    return hits


def scan_file(path: Path) -> list[tuple[int, str, str]]:
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        return []
    raw = path.read_bytes()
    if b"\0" in raw[:4096]:
        return []
    return scan_text(raw.decode("utf-8", errors="replace"))


def main(argv: list[str]) -> int:
    paths = [Path(a).resolve() for a in argv] or tracked_files()
    found = 0
    for path in paths:
        for line, name, shown in scan_file(path):
            found += 1
            print(f"{path.relative_to(ROOT) if ROOT in path.parents else path}:{line}: {name}: {shown}")
    if found:
        print(f"{found} possible secret(s) found. Remove them (and rotate the key) or mark a fake example with "
              f"'{ALLOW_MARKER}'.")  # fmt: skip
        return 1
    print(f"no secrets found in {len(paths)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
