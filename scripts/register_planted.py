"""Record the planted test items in ``data/archive/manifest.json`` so ``verify_manifest()`` covers them.

Owner: Parth. Run after editing anything in ``data/archive/planted/``:

    python scripts/register_planted.py
"""

import json

from _fetch_common import ROOT  # noqa: F401  (puts the repo on sys.path)

from src.data import archive


def main() -> None:
    for rel in sorted(archive.PLANTED_FILES.values()):
        path = archive.ARCHIVE_DIR / rel
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not all(row.get("planted") is True for row in rows):
            raise SystemExit(f"{rel}: every planted item must carry \"planted\": true")
        archive.update_manifest(rel, "synthetic (written by hand for tests; not real data)", len(rows), planted=True)
        print(f"{rel}: {len(rows)} planted items")


if __name__ == "__main__":
    main()
