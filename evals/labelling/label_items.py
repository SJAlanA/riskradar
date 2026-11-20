"""Hand-label archive items for the classifier eval, one at a time (Alan; contract: 25 items per teammate).

Shows the next unlabelled item in your block of ``evals/labelling/queue.json`` and saves your answer to
``tests/golden/labelled_items.json`` after every item, so you can stop and resume at any time. The
system's own classification is never shown, so it cannot anchor your label.

    python -m evals.labelling.label_items --who alan          # label your block
    python -m evals.labelling.label_items --who alan --status # how many are done
    python -m evals.labelling.label_items --who alan --redo FR-2026-15014

For each item answer: relevant (y/n); if relevant, the category, the ISO-2 origin countries it applies
to and the supplier ids it really affects (judge the product, not just the country: "pasta from Italy"
affects no supplier). Type ``s`` to skip an item for now and ``q`` to quit.
"""

from __future__ import annotations

import argparse
import json
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

QUEUE = ROOT / "evals" / "labelling" / "queue.json"
LABELS = ROOT / "tests" / "golden" / "labelled_items.json"
CATEGORIES = ("tariff", "sanctions", "export_control", "weather", "labor", "logistics", "geopolitical", "other")


class Quit(Exception):
    """The labeller typed ``q``."""


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save_labels(doc: dict) -> None:
    doc["items"] = sorted(doc["items"], key=lambda x: x["item_id"])
    LABELS.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def archive_items() -> dict[str, dict]:
    from src.data import archive

    found = {}
    for source in ("news", "federal_register"):
        for item in archive.load_items(source, "2100-01-01", lookback_days=100_000):
            found[item["item_id"]] = item
    return found


def suppliers_table() -> str:
    from src.provenance import load_suppliers

    rows = [
        f"{s['supplier_id']} {s['country']} {s['city']:<17} {s['part']} (HS {s['hs_code']})" for s in load_suppliers()
    ]
    return "\n".join(rows)


def ask(prompt: str, valid=None, allow_empty: bool = False) -> str:
    while True:
        answer = input(prompt).strip()
        if answer.lower() == "q":
            raise Quit
        if answer.lower() == "s":
            return "s"
        if not answer and allow_empty:
            return ""
        if answer and (valid is None or valid(answer)):
            return answer
        print("  not understood; try again (s = skip, q = quit)")


def label_one(entry: dict, item: dict, who: str, valid_ids: set[str]) -> dict | None:
    print("\n" + "=" * 78)
    print(f"#{entry['n']}  {item['item_id']}  {item.get('published_at')}  [{item.get('source', '')}]")
    print(textwrap.fill(item.get("title") or "", 78))
    if item.get("abstract"):
        print(textwrap.fill(item["abstract"][:900], 78, initial_indent="  ", subsequent_indent="  "))
    print(f"  {item.get('url', '')}")
    relevant = ask("Relevant supply risk for any of our suppliers? [y/n] ", lambda a: a.lower() in ("y", "n"))
    if relevant == "s":
        return None
    label = {"item_id": item["item_id"], "relevant": relevant.lower() == "y", "category": None, "countries": [],
             "suppliers": []}  # fmt: skip
    if label["relevant"]:
        category = ask(f"Category {CATEGORIES}: ", lambda a: a in CATEGORIES)
        if category == "s":
            return None
        countries = ask("Origin countries, ISO-2, comma separated (blank = none): ",
                        lambda a: all(len(c.strip()) == 2 for c in a.split(",")), allow_empty=True)  # fmt: skip
        sups = ask("Supplier ids really affected, comma separated (blank = none): ",
                   lambda a: all(s.strip().upper() in valid_ids for s in a.split(",")), allow_empty=True)  # fmt: skip
        if "s" in (countries, sups):
            return None
        label["category"] = category
        label["countries"] = sorted({c.strip().upper() for c in countries.split(",") if c.strip()})
        label["suppliers"] = sorted({s.strip().upper() for s in sups.split(",") if s.strip()})
    note = input("Note (optional): ").strip()
    label.update({"labeller": who, "labelled_at": datetime.now(UTC).isoformat(timespec="seconds"), "note": note})
    return label


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--who", required=True, help="your first name, lower case (alan, iris, ...)")
    parser.add_argument("--status", action="store_true", help="show progress and exit")
    parser.add_argument("--redo", help="label this item_id again")
    args = parser.parse_args()
    queue, labels = load(QUEUE), load(LABELS)
    who = args.who.lower()
    if who not in queue["blocks"]:
        sys.exit(f"--who must be one of {sorted(queue['blocks'])}")
    done = {x["item_id"] for x in labels["items"]}
    mine = [e for e in queue["queue"] if e["labeller"] == who or e["item_id"] in queue.get("shared_for_agreement", [])]
    if args.redo:
        mine = [e for e in queue["queue"] if e["item_id"] == args.redo]
        done.discard(args.redo)
    todo = [e for e in mine if e["item_id"] not in done]
    print(f"{who}: {len(mine) - len(todo)}/{len(mine)} labelled")
    if args.status or not todo:
        return
    items = archive_items()
    from src.provenance import load_suppliers

    valid_ids = {s["supplier_id"] for s in load_suppliers()}
    print("\nSuppliers (match by origin country and product, never HQ):\n" + suppliers_table())
    try:
        for entry in todo:
            if entry["item_id"] not in items:
                print(f"skipping {entry['item_id']}: not in the archive")
                continue
            label = label_one(entry, items[entry["item_id"]], who, valid_ids)
            if label is None:
                continue
            labels["items"] = [x for x in labels["items"] if x["item_id"] != label["item_id"]] + [label]
            save_labels(labels)
    except (Quit, KeyboardInterrupt, EOFError):
        print("\nsaved; run the same command to continue")


if __name__ == "__main__":
    main()
