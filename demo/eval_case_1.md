# Eval case 1 · Sourced brief and quiet follow-up

Use the integrated app after the graph and CLI changes land. The examples use the frozen archive and need no model key.

```bash
RISKRADAR_OFFLINE=1 python run.py --scenario demo/scenarios/scenario_1.json
RISKRADAR_OFFLINE=1 python run.py --day 2026-08-04 --run-id demo-brief
RISKRADAR_OFFLINE=1 python -m src.dashboard
```

1. In **Runs**, find `scenario-scenario_1`. July 18 is a completed risk run. July 19 is marked **quiet**. Its trace omits `risk`, and its audit lists `carried_forward_from` on the retained assessments.
2. Open the August 4 day under `demo-brief`. Select a flagged supplier’s risk score or days of cover. The evidence panel shows its formula, inputs and sources. Open the event’s **Source** link to see the original archived source.
3. Open **brief.html** from the day view, or load `outputs/demo-brief/2026-08-04/brief.html` directly. Tab to a linked number and press Enter to open its evidence panel. The brief and its quantitative evidence are readable offline.
4. Compare **Since the last brief** in the follow-up with the previous day. The quiet brief carries forward the risk scores and does not present them as a new calculation.

The regular and quiet days should publish without an analyst action. The scenario runner's older substring assertion can report `recommend` because that word appears in the required decision-support disclaimer. Review's advice detector should accept the disclaimer.
