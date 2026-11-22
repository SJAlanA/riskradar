# Eval case 1 · Sourced brief and quiet follow-up

Run this from the repository root after installing the project dependencies. The quiet-day example skips GDELT news to reproduce the scenario fixture. The normal day uses the full frozen archive. A fresh state directory keeps earlier demo runs from carrying events into this one.

```bash
(
  set -e
  mkdir -p outputs
  riskradar_demo_dir="$(mktemp -d outputs/iris-demo.XXXXXX)"
  export RISKRADAR_OFFLINE=1
  export MEMORY_DB="$riskradar_demo_dir/memory.sqlite"
  export CHECKPOINT_DB="$riskradar_demo_dir/checkpoints.sqlite"
  export RISKRADAR_OUTPUT_DIR="$riskradar_demo_dir"

  RISKRADAR_SKIP_SOURCES=news python run.py --scenario demo/scenarios/scenario_1.json
  RISKRADAR_SKIP_SOURCES= python run.py --day 2026-08-04 --run-id demo-brief
  python -m src.dashboard
)
```

1. In **Runs**, find `scenario-scenario_1`. July 18 is a completed risk run. July 19 is marked **quiet**. Its trace omits `risk`, and its audit lists `carried_forward_from` on the retained assessments.
2. Open the August 4 day under `demo-brief`. Select a flagged supplier’s risk score or days of cover. The evidence panel shows its formula, inputs and sources. Open the event’s **Source** link to see the original archived source.
3. Open **brief.html** from the day view, or load `demo-brief/2026-08-04/brief.html` from the new `outputs/iris-demo.*` directory. Tab to a linked number and press Enter to open its evidence panel. The brief and its quantitative evidence are readable offline.
4. Compare **Since the last brief** in the follow-up with the previous day. The quiet brief carries forward the risk scores and does not present them as a new calculation.
