# Eval case 2: a human decides a sanctions near-match, and the decision is remembered

Owner: Alan. Shows human-in-the-loop oversight end to end: the system finds a possible sanctions match, refuses to decide it, pauses the day for an analyst, records the analyst's decision with a note, and does not ask again the next day. About five minutes. No API key needed (offline rules).

Scenario file: `demo/scenarios/scenario_6.json`. The planted OFAC entry `CANTONFIELD MAGNETIX LTD` (fictional, `PL-SDN-01`) is a near-match (name score 92.7) to supplier S15, *Cantonfield Magnetics Co., Ltd.* (Guangzhou, rare-earth magnets, single source). 92.7 is above the "ambiguous" threshold (85) and below "probable" (95), so a human has to look.

## 1. Run the day (waits for a human)

```bash
docker compose up -d                      # or: pip install -r requirements.txt && make train
python run.py --scenario demo/scenarios/scenario_6.json --hitl-mode queue --run-id eval-case-2
python run.py --pending --run-id eval-case-2
```

What you see: day 2026-08-20 stops at `awaiting_human` with one open, blocking item:

| Field | Value |
| --- | --- |
| condition | `SANCTIONS_MATCH` |
| subject | `S15` |
| reason | "Cantonfield Magnetics Co., Ltd. resembles OFAC SDN entry CANTONFIELD MAGNETIX LTD (name score 92.7, ambiguous). The system never declares a match; an analyst must confirm or dismiss it." |
| evidence key | `sanctions:S15:PL-SDN-01` |
| allowed decisions | approve (match confirmed, handled offline), dismiss (not the same entity), stop |

No brief goes out while the item is open.

## 2. Resolve it in the dashboard

```bash
python -m src.dashboard                   # http://localhost:8000
```

1. Open **HITL queue**. The S15 item is at the top (oldest blocking item first).
2. Click it. The panel shows the SDN entry, its listing date, the score, the source link and one plain-language line per decision (from `src/hitl.py::DECISION_HELP`).
3. Choose **dismiss**.
4. Type a note, for example `Different entity: name, address and registration differ`. A note is required for dismiss, override and stop; Resolve stays disabled without one.
5. Click **Resolve**. The day resumes, re-runs with the event marked `dismissed` and finishes with a brief.

Command-line equivalent (same payload as the dashboard):

```bash
python run.py --resolve <H-id from --pending> --decision dismiss --note "Different entity: name, address and registration differ" --by grader
```

A decision outside the allowed list (for example `override`) or a dismiss without a note is rejected with a message; nothing changes.

## 3. Confirm the decision is remembered

```bash
python run.py --day 2026-08-21 --run-id eval-case-2
python run.py --pending --run-id eval-case-2      # nothing open for S15
```

The next day the same near-match is found again, but `raise_hitl` returns it already resolved: `status: resolved`, `resolution.resolved_by: memory`, `resolution.remembered_from: 2026-08-20`, so it does not block and is not asked again. Open `outputs/eval-case-2/2026-08-21/audit.json` and search for `sanctions:S15:PL-SDN-01` to see it.

## What this proves

- `R-ESC-02`: a sanctions match is never declared automatically.
- Decisions need a note for dismiss/override/stop and are rejected outside `allowed_decisions` (`tests/test_hitl.py`).
- Alert fatigue: the same evidence decided once is never asked again in the run (`tests/test_hitl.py::test_same_evidence_key_comes_back_resolved_by_memory`, scenario 6 followup).

If the graph or dashboard is not merged in your checkout, `pytest tests/test_hitl.py -v` shows the same raise → resolve → remembered cycle at the module level.
