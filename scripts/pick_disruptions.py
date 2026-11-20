"""Pick a real archived cause for each planned disruption and write ``data/scenarios/disruptions.json``.

Owner: Parth. Reads ``data/scenarios/disruption_plan.json``. For D1-D5 it takes the earliest archive item
(news or Federal Register, by the plan's ``sources``) whose text matches every term group and whose
``event_date + delay_days`` lands inside the replay window; D6 (operational) has no cause. The result is
validated against the contract (section 4) before it is written; review the picks by hand and adjust the
plan's terms if one looks wrong. ``disruptions.json`` is evaluation-only: agents cannot open it.

    python scripts/pick_disruptions.py [--dry-run]
"""

import argparse
import json
from datetime import date, timedelta

from _fetch_common import ROOT

from src.data import archive

PLAN = ROOT / "data" / "scenarios" / "disruption_plan.json"
OUT = ROOT / "data" / "scenarios" / "disruptions.json"
KINDS = {"tariff", "weather", "sanctions", "export_control", "labor", "logistics", "operational"}


def _matches(item: dict, groups: list[list[str]]) -> bool:
    text = f"{item.get('title', '')} {item.get('abstract', '')}".lower()
    return all(any(term in text for term in group) for group in groups)


def _candidates(sources: list[str], start: str, end: str) -> list[dict]:
    lookback = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    return [i for s in sources for i in archive.load_items(s, end, lookback_days=lookback) if not i.get("planted")]


def pick(plan: dict) -> list[dict]:
    start, end = archive.replay_window()
    delay = int(plan["delay_days"])
    first = (date.fromisoformat(start) - timedelta(days=delay)).isoformat()
    last = (date.fromisoformat(end) - timedelta(days=delay)).isoformat()
    out = []
    for d in plan["disruptions"]:
        base = {"disruption_id": d["disruption_id"], "supplier_id": d["supplier_id"], "kind": d["kind"],
                "duration_days": d["duration_days"]}  # fmt: skip
        if d["kind"] == "operational":
            hit = (date.fromisoformat(start) + timedelta(days=d["hit_offset_days"])).isoformat()
            out.append({**base, "cause_item_id": None, "cause_url": None,
                        "event_date": (date.fromisoformat(hit) - timedelta(days=delay)).isoformat(),
                        "hit_date": hit, "note": d["note"]})  # fmt: skip
            continue
        items = [i for i in _candidates(d["sources"], first, last) if i["published_at"] >= first]
        found = [i for i in items if _matches(i, d["all"])] or [
            i for i in items if _matches(i, d.get("fallback_all", []))
        ]
        if not found:
            raise SystemExit(f"{d['disruption_id']}: no archived item matches {d['all']}; widen the plan's terms")
        cause = min(found, key=lambda i: (i["published_at"], i["item_id"]))
        hit = (date.fromisoformat(cause["published_at"]) + timedelta(days=delay)).isoformat()
        out.append({**base, "cause_item_id": cause["item_id"], "cause_url": cause.get("url"),
                    "event_date": cause["published_at"], "hit_date": hit,
                    "note": f"{cause.get('title', '')[:160]} (picked by terms {d['all']})"})  # fmt: skip
    return out


def validate(disruptions: list[dict], window: tuple[str, str], known_items: set[str] | None = None) -> list[str]:
    """Contract section 4 checks; returns the problems (empty when valid)."""
    problems = []
    if len(disruptions) != 6:
        problems.append(f"expected 6 disruptions, got {len(disruptions)}")
    operational = [d for d in disruptions if d["kind"] == "operational"]
    if len(operational) != 1 or operational[0]["cause_item_id"] is not None:
        problems.append("exactly one disruption must be operational with cause_item_id null")
    for d in disruptions:
        gap = (date.fromisoformat(d["hit_date"]) - date.fromisoformat(d["event_date"])).days
        if not 14 <= gap <= 35:
            problems.append(f"{d['disruption_id']}: hit_date is {gap} days after event_date (need 14-35)")
        if d["kind"] not in KINDS:
            problems.append(f"{d['disruption_id']}: unknown kind {d['kind']}")
        if d["kind"] != "operational" and known_items is not None and d["cause_item_id"] not in known_items:
            problems.append(f"{d['disruption_id']}: cause_item_id {d['cause_item_id']} is not in the archive")
    inside = sum(window[0] <= d["hit_date"] <= window[1] for d in disruptions)
    if inside < 4:
        problems.append(f"only {inside} hit dates fall inside the replay window (need at least 4)")
    if len({d["kind"] for d in disruptions}) < 4:
        problems.append("use a mix of at least four kinds")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    disruptions = pick(json.loads(PLAN.read_text(encoding="utf-8")))
    start, end = archive.replay_window()
    known = {i["item_id"] for i in _candidates(["news", "federal_register"], "2000-01-01", end)}
    if problems := validate(disruptions, (start, end), known):
        raise SystemExit("invalid disruptions:\n  " + "\n  ".join(problems))
    print(json.dumps(disruptions, indent=2))
    if not args.dry_run:
        OUT.write_text(json.dumps(disruptions, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
