"""Model vs baseline evidence for the Prediction agent (contract section 19). Owner: Shruti (MLOps/DevOps).

    python -m evals.devops.backtest_eval [--quick]

Walk-forward over the 60 replay days, then writes:

* ``evals/results/devops_backtest.json``: AUC, Brier, precision/recall at the validation-chosen threshold,
  lead time per planted disruption, false alarms per 100 supplier-days, fairness slices, ablation, latency;
* ``evals/results/devops_failures.json``: missed disruptions and the worst false alarms, with the top
  features at that moment and a one-line suspected cause;
* ``docs/metrics/mlops_devops.md`` (tables), ``docs/backtest_leadtime.png`` and ``docs/calibration.png``.

``--quick`` skips the ablation (three extra trainings) for CI. Evaluation code may read the truth files;
``src/`` never does.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import subprocess
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import mean

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from sklearn.calibration import calibration_curve
from sklearn.metrics import roc_auc_score

from src.ml import backtest, features, train
from src.ml.predict import top_contributions
from src.provenance import load_config, load_suppliers

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "evals" / "results"
METRICS_MD = ROOT / "docs" / "metrics" / "mlops_devops.md"
LEADTIME_PNG = ROOT / "docs" / "backtest_leadtime.png"
CALIBRATION_PNG = ROOT / "docs" / "calibration.png"
SEED = 7
REGIONS = {
    "CN": "East Asia", "TW": "East Asia", "KR": "East Asia", "JP": "East Asia",
    "VN": "South and Southeast Asia", "IN": "South and Southeast Asia", "MY": "South and Southeast Asia",
    "TH": "South and Southeast Asia", "BD": "South and Southeast Asia",
    "US": "North America", "MX": "North America", "CA": "North America",
    "DE": "Europe", "IT": "Europe", "TR": "Europe",
}  # fmt: skip
ABLATIONS = {"no_weather": ("weather",), "no_news": ("news",), "no_weather_no_news": ("weather", "news")}

# Default dataviz palette, light surface: slot 1 blue = model, slot 2 orange = baseline.
COLORS = {"model": "#2a78d6", "baseline": "#eb6834"}
SURFACE, INK, INK_2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"


def planted_disruptions() -> list[dict]:
    """Dates from disruption_truth.csv, kinds from the same source the generator used."""
    spec = importlib.util.spec_from_file_location("generate_synthetic", ROOT / "data" / "generate_synthetic.py")
    gen = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gen
    spec.loader.exec_module(gen)
    kinds = {d["disruption_id"]: d["kind"] for d in gen.load_disruptions()}
    with open(ROOT / "data" / "synthetic" / "disruption_truth.csv", encoding="utf-8", newline="") as handle:
        return [{**row, "kind": kinds[row["disruption_id"]]} for row in csv.DictReader(handle)]


def git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], check=False, cwd=ROOT, capture_output=True, text=True
        ).stdout.strip()
    except OSError:
        return "unknown"


def _rates(rows: list[dict], predictor: str, threshold: float) -> dict:
    flagged = [r[f"p_{predictor}"] >= threshold for r in rows]
    negatives = [f for f, r in zip(flagged, rows, strict=True) if r["y"] == 0]
    positives = [f for f, r in zip(flagged, rows, strict=True) if r["y"] == 1]
    return {
        "supplier_days": len(rows),
        "false_alarm_rate": round(sum(negatives) / len(negatives), 4) if negatives else None,
        "recall": round(sum(positives) / len(positives), 4) if positives else None,
    }


def fairness(rows: list[dict], thresholds: dict) -> dict:
    """False-alarm rate and recall by origin region and by single- vs multi-source."""
    suppliers = {s["supplier_id"]: s for s in load_suppliers()}
    slices = {
        "region": lambda sid: REGIONS[suppliers[sid]["country"]],
        "sourcing": lambda sid: "single-source" if suppliers[sid]["single_source"] else "multi-source",
    }
    out = {}
    for name, key in slices.items():
        groups: dict[str, list[dict]] = {}
        for r in rows:
            groups.setdefault(key(r["supplier_id"]), []).append(r)
        out[name] = {
            g: {p: _rates(members, p, thresholds[p]) for p in backtest.PREDICTORS}
            for g, members in sorted(groups.items())
        }
    return out


def ablation(full_auc: float) -> dict:
    """Replay AUC when a feature group is dropped and the model retrained (same seed, same procedure)."""
    card = json.loads((ROOT / train.CARD_PATH).read_text(encoding="utf-8"))
    out = {"full": {"auc": full_auc, "unobserved_in_training": card["unobserved_features"]}}
    for name, groups in ABLATIONS.items():
        exclude = frozenset(f for g in groups for f in features.FEATURE_GROUPS[g])
        bundle = train.train(SEED, exclude=exclude, save=False)
        rows = backtest.walk_forward(bundle)
        auc = roc_auc_score([r["y"] for r in rows], [r["p_model"] for r in rows])
        out[name] = {
            "auc": round(float(auc), 4),
            "delta_auc": round(float(auc) - full_auc, 4),
            "dropped": sorted(exclude),
            "unobserved_in_training": bundle["card"]["unobserved_features"],
        }
    return out


def failures(rows: list[dict], result: dict, disruptions: list[dict], bundle: dict) -> dict:
    """Missed disruptions and the five most confident false alarms, with the top features then."""
    window = load_config()["early_warning_days"]
    missed = []
    for lead in result["model"]["disruptions"]:
        if lead["flagged_14_28"]:
            continue
        look = (date.fromisoformat(lead["hit_date"]) - timedelta(days=window["min"])).isoformat()
        row = next((r for r in rows if r["supplier_id"] == lead["supplier_id"] and r["as_of"] == look), None)
        top = top_contributions(bundle, features.build_features(lead["supplier_id"], look)["features"]) if row else []
        missed.append(
            {
                **lead,
                "checked_on": look if row else None,
                "p_model_then": round(row["p_model"], 4) if row else None,
                "top_features_then": top,
                "suspected_cause": (
                    "the early-warning window starts before the replay window, so it cannot be observed"
                    if not row
                    else "delivery precursors start at most three weeks before the hit and are only seen once "
                    "deliveries arrive; this cause shows up in news/events, which this model does not score"
                ),
            }
        )
    alarms = sorted(
        (r for r in rows if r["y"] == 0 and r["p_model"] >= bundle["threshold"]),
        key=lambda r: (-r["p_model"], r["as_of"], r["supplier_id"]),
    )[:5]
    false_alarms = [
        {
            "supplier_id": r["supplier_id"],
            "as_of": r["as_of"],
            "p_model": round(r["p_model"], 4),
            "top_features": top_contributions(
                bundle, features.build_features(r["supplier_id"], r["as_of"])["features"]
            ),
            "suspected_cause": "recent late deliveries (background noise or a blip) that did not turn into a "
            "five-day delay in the next four weeks",
        }
        for r in alarms
    ]
    return {"missed_disruptions": missed, "false_alarms": false_alarms}


def _style(ax) -> None:
    ax.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK_2, labelsize=9)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def plot_leadtime(result: dict) -> None:
    window = load_config()["early_warning_days"]
    ids = [d["disruption_id"] for d in result["model"]["disruptions"]]
    labels = [f"{d['disruption_id']} {d['supplier_id']}\n{d['kind']}" for d in result["model"]["disruptions"]]
    x = np.arange(len(ids))
    fig, ax = plt.subplots(figsize=(8, 4), facecolor=SURFACE)
    _style(ax)
    ax.axhspan(window["min"], window["max"], color=GRID, alpha=0.6, zorder=0)
    ax.text(-0.45, window["min"] + 0.8, "target: 14 to 28 days early", ha="left", va="bottom", fontsize=8,
            color=INK_2)  # fmt: skip
    width = 0.36
    for i, predictor in enumerate(backtest.PREDICTORS):
        leads = [d["lead_days"] or 0 for d in result[predictor]["disruptions"]]
        bars = ax.bar(x + (i - 0.5) * (width + 0.02), leads, width, color=COLORS[predictor], label=predictor)
        for bar, d in zip(bars, result[predictor]["disruptions"], strict=True):
            if d["lead_days"] is None:
                ax.text(bar.get_x() + bar.get_width() / 2, 0.4, "none", ha="center", fontsize=7, color=INK_2,
                        rotation=90)  # fmt: skip
    ax.set_xticks(x, labels)
    ax.set_ylabel("days of warning before the hit", color=INK_2, fontsize=9)
    ax.set_ylim(0, backtest.LEAD_LOOKBACK_DAYS + 2)
    ax.set_title("First alert before each planted disruption", loc="left", fontsize=11, color=INK)
    ax.legend(frameon=False, fontsize=9, loc="upper left", labelcolor=INK)
    fig.tight_layout()
    fig.savefig(LEADTIME_PNG, dpi=150, facecolor=SURFACE)
    plt.close(fig)


def plot_calibration(rows: list[dict]) -> dict:
    y = np.array([r["y"] for r in rows])
    fig, ax = plt.subplots(figsize=(5, 5), facecolor=SURFACE)
    _style(ax)
    ax.plot([0, 1], [0, 1], color=INK_2, linewidth=1, linestyle=(0, (3, 3)), label="perfectly calibrated")
    curves = {}
    for predictor in backtest.PREDICTORS:
        p = np.array([r[f"p_{predictor}"] for r in rows])
        frac, mean_p = calibration_curve(y, np.clip(p, 0, 1), n_bins=8, strategy="quantile")
        ax.plot(mean_p, frac, color=COLORS[predictor], linewidth=2, marker="o", markersize=5, label=predictor)
        curves[predictor] = {"mean_predicted": [round(float(v), 4) for v in mean_p],
                             "observed_rate": [round(float(v), 4) for v in frac]}  # fmt: skip
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_xlabel("mean predicted probability", color=INK_2, fontsize=9)
    ax.set_ylabel("observed share of positive supplier-days", color=INK_2, fontsize=9)
    ax.set_title("Calibration on the replay window", loc="left", fontsize=11, color=INK)
    ax.legend(frameon=False, fontsize=9, loc="upper left", labelcolor=INK)
    fig.tight_layout()
    fig.savefig(CALIBRATION_PNG, dpi=150, facecolor=SURFACE)
    plt.close(fig)
    return curves


def _time_training() -> float:
    """Wall-clock seconds for one full training run (not saved)."""
    started = time.perf_counter()
    train.train(SEED, save=False)
    return round(time.perf_counter() - started, 1)


def _fmt(v) -> str:
    return "n/a" if v is None else f"{v:.3f}" if isinstance(v, float) else str(v)


def write_markdown(res: dict) -> None:
    m, b = res["backtest"]["model"], res["backtest"]["baseline"]
    lines = [
        "# MLOps / DevOps metrics (Prediction agent)",
        "",
        (
            f"Generated by `python -m evals.devops.backtest_eval` at commit `{res['git_commit'][:7]}`, seed {res['seed']}, "
            f"mode {res['mode']}. Replay window {res['replay_window'][0]} to {res['replay_window'][1]}, "
            f"{m['supplier_days']} supplier-days, {m['positives']} positive."
        ),
        "",
        (
            "Target: a delivery due in the next 28 days arrives 5 or more days late. Thresholds were chosen on the "
            "validation split before the window, never on it."
        ),
        "",
        "## Model vs baseline (walk-forward over the replay window)",
        "",
        "| Metric | Model | Baseline (trailing 90-day late rate) |",
        "| --- | --- | --- |",
    ]
    for key, name in (
        ("auc", "AUC"),
        ("brier", "Brier score (lower is better)"),
        ("threshold", "Alert threshold"),
        ("precision", "Precision at threshold"),
        ("recall", "Recall at threshold"),
        ("false_alarms_per_100", "False alarms per 100 supplier-days"),
        ("flagged_14_28", "Planted disruptions flagged 14-28 days early (of 6)"),
    ):
        lines.append(f"| {name} | {_fmt(m[key])} | {_fmt(b[key])} |")
    lines += [
        "",
        "![Lead time per disruption](../backtest_leadtime.png)",
        "",
        "| Disruption | Supplier | Kind | Hit date | Model lead (days) | Baseline lead (days) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for dm, db in zip(m["disruptions"], b["disruptions"], strict=True):
        lines.append(
            f"| {dm['disruption_id']} | {dm['supplier_id']} | {dm['kind']} | {dm['hit_date']} | "
            f"{_fmt(dm['lead_days'])} | {_fmt(db['lead_days'])} |"
        )
    lines += ["", "![Calibration](../calibration.png)", "", "## Fairness slices (false-alarm rate / recall)", ""]
    for slice_name, groups in res["fairness"].items():
        lines += [f"| {slice_name} | supplier-days | model FA rate | model recall | baseline FA rate | baseline recall |",
                  "| --- | --- | --- | --- | --- | --- |"]  # fmt: skip
        for g, v in groups.items():
            lines.append(
                f"| {g} | {v['model']['supplier_days']} | {_fmt(v['model']['false_alarm_rate'])} | "
                f"{_fmt(v['model']['recall'])} | {_fmt(v['baseline']['false_alarm_rate'])} | "
                f"{_fmt(v['baseline']['recall'])} |"
            )
        lines.append("")
    if res.get("ablation"):
        lines += ["## Ablation (retrained without a feature group)", "", "| Variant | Replay AUC | Change |",
                  "| --- | --- | --- |"]  # fmt: skip
        for name, v in res["ablation"].items():
            lines.append(f"| {name} | {_fmt(v['auc'])} | {_fmt(v.get('delta_auc'))} |")
        unobserved = res["model_card"]["unobserved_features"]
        if unobserved:
            lines += ["", f"Not observed in training (archive not fetched yet): {', '.join(unobserved)}."]
        if all(v.get("delta_auc") in (None, 0.0) for v in res["ablation"].values()):
            lines += ["", ("A change of 0 here means the group carried no signal in this run (no weather rows, no "
                      "news items in the archive yet), not that the signal is useless. Re-run once the archive "
                      "is committed.")]  # fmt: skip
        lines.append("")
    lat = res["latency"]
    lines += [
        "## Latency",
        "",
        (
            f"Prediction for all 20 suppliers: mean {lat['mean_ms_per_day']} ms per replay day, "
            f"p95 {lat['p95_ms_per_day']} ms (laptop, model already loaded). Training: {lat['train_seconds']} s."
        ),
        "",
    ]
    METRICS_MD.parent.mkdir(parents=True, exist_ok=True)
    METRICS_MD.write_text("\n".join(lines), encoding="utf-8")


def run(quick: bool = False) -> dict:
    started = time.perf_counter()
    bundle = train.load_model()
    disruptions = planted_disruptions()
    rows = backtest.walk_forward(bundle)
    result = backtest.evaluate(rows, disruptions, bundle)
    thresholds = {"model": bundle["threshold"], "baseline": bundle["baseline_threshold"]}
    card = json.loads((ROOT / train.CARD_PATH).read_text(encoding="utf-8"))
    day_ms = sorted({(r["as_of"], r["day_ms"]) for r in rows})
    ms = [v for _, v in day_ms]
    res = {
        "eval": "devops_backtest",
        "git_commit": git_commit(),
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": "offline",
        "seed": SEED,
        "replay_window": [rows[0]["as_of"], rows[-1]["as_of"]],
        "model_version": bundle["version"],
        "model_card": {k: card[k] for k in ("validation_metrics", "unobserved_features", "training_range")},
        "backtest": result,
        "calibration": plot_calibration(rows),
        "fairness": fairness(rows, thresholds),
        "ablation": None if quick else ablation(result["model"]["auc"]),
        "latency": {
            "mean_ms_per_day": round(mean(ms), 1),
            "p95_ms_per_day": round(float(np.percentile(ms, 95)), 1),
            "train_seconds": _time_training(),
        },
    }
    plot_leadtime(result)
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "devops_backtest.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    fails = {k: res[k] for k in ("eval", "git_commit", "timestamp", "mode", "seed", "model_version")}
    fails = {**fails, "eval": "devops_failures", **failures(rows, result, disruptions, bundle)}
    (RESULTS / "devops_failures.json").write_text(json.dumps(fails, indent=2) + "\n", encoding="utf-8")
    write_markdown(res)
    res["seconds"] = round(time.perf_counter() - started, 1)
    return res


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--quick", action="store_true", help="skip the ablation retraining")
    args = parser.parse_args(argv)
    res = run(quick=args.quick)
    m, b = res["backtest"]["model"], res["backtest"]["baseline"]
    print(
        f"model    AUC {m['auc']}  Brier {m['brier']}  early {m['flagged_14_28']}/6  FA/100 {m['false_alarms_per_100']}"
    )
    print(
        f"baseline AUC {b['auc']}  Brier {b['brier']}  early {b['flagged_14_28']}/6  FA/100 {b['false_alarms_per_100']}"
    )
    print(f"wrote {METRICS_MD.relative_to(ROOT)}, evals/results/devops_*.json in {res['seconds']} s")


if __name__ == "__main__":
    main()
