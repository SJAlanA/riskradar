"""Walk-forward backtest over the replay window, model vs baseline. Owner: Shruti (MLOps/DevOps).

Each replay day, every supplier is scored with ``build_features`` exactly as the Prediction agent would
(nothing after that day), and compared with the label (``train.label``: a delivery due in the next
``horizon_days`` is ``late_days`` or more late).

This module never opens the evaluation-only files: lead times per planted disruption need the
disruption dates, which the caller passes in (``evals/devops/backtest_eval.py`` reads them).
"""

from __future__ import annotations

import time
from datetime import date

import numpy as np

from src.data.archive import replay_days
from src.ml.baseline import p_baseline_from_features
from src.ml.features import build_features, histories
from src.ml.predict import p_late
from src.ml.train import label, load_model, scores
from src.provenance import load_config

PREDICTORS = ("model", "baseline")
LEAD_LOOKBACK_DAYS = 35  # the contract's longest event -> hit gap; earlier flags are not about this disruption


def walk_forward(bundle: dict | None = None, days: list[str] | None = None) -> list[dict]:
    """One row per supplier-day: ``supplier_id, as_of, p_model, p_baseline, y`` (plain types)."""
    bundle = bundle or load_model()
    rows = []
    for day in days or replay_days():
        started = time.perf_counter()
        day_rows = []
        for sid in sorted(histories()):
            feats = build_features(sid, day)["features"]
            day_rows.append(
                {
                    "supplier_id": sid,
                    "as_of": day,
                    "p_model": p_late(bundle, feats),
                    "p_baseline": p_baseline_from_features(feats),
                }
            )
        ms = round((time.perf_counter() - started) * 1000, 1)  # prediction time for the day, labels excluded
        rows += [{**r, "y": label(r["supplier_id"], day), "day_ms": ms} for r in day_rows]
    return rows


def summary(rows: list[dict], predictor: str, threshold: float) -> dict:
    """AUC, Brier, precision/recall at the threshold and false alarms per 100 supplier-days."""
    y = np.array([r["y"] for r in rows])
    p = np.array([r[f"p_{predictor}"] for r in rows])
    false_alarms = int(((p >= threshold) & (y == 0)).sum())
    return {
        **scores(y, p, threshold),
        "supplier_days": len(rows),
        "positives": int(y.sum()),
        "false_alarms": false_alarms,
        "false_alarms_per_100": round(100 * false_alarms / len(rows), 2),
    }


def lead_times(rows: list[dict], disruptions: list[dict], predictor: str, threshold: float) -> list[dict]:
    """Per disruption: first flag in the ``LEAD_LOOKBACK_DAYS`` before ``hit_date``, and the lead in days.

    A disruption counts as flagged early when the supplier was flagged on any day in
    ``[hit - early_warning_days.max, hit - early_warning_days.min]`` (config, 14-28 days).
    """
    window = load_config()["early_warning_days"]
    days_in_replay = sorted({r["as_of"] for r in rows})
    out = []
    for d in disruptions:
        hit = date.fromisoformat(d["hit_date"])
        flagged = sorted(
            r["as_of"]
            for r in rows
            if r["supplier_id"] == d["supplier_id"]
            and r[f"p_{predictor}"] >= threshold
            and 0 < (hit - date.fromisoformat(r["as_of"])).days <= LEAD_LOOKBACK_DAYS
        )
        leads = [(hit - date.fromisoformat(f)).days for f in flagged]
        first_lead = max(leads) if leads else None
        observable_days = sum((hit - date.fromisoformat(x)).days >= window["min"] for x in days_in_replay)
        out.append(
            {
                "disruption_id": d["disruption_id"],
                "supplier_id": d["supplier_id"],
                "kind": d.get("kind"),
                "hit_date": d["hit_date"],
                "first_flag": flagged[0] if flagged else None,
                "lead_days": first_lead,
                "flagged_14_28": any(window["min"] <= lead <= window["max"] for lead in leads),
                "early_window_observable": observable_days > 0,
            }
        )
    return out


def evaluate(rows: list[dict], disruptions: list[dict], bundle: dict | None = None) -> dict:
    """Model and baseline summaries plus lead times, each at its validation-chosen threshold."""
    bundle = bundle or load_model()
    thresholds = {"model": bundle["threshold"], "baseline": bundle["baseline_threshold"]}
    result = {}
    for predictor in PREDICTORS:
        leads = lead_times(rows, disruptions, predictor, thresholds[predictor])
        result[predictor] = {
            **summary(rows, predictor, thresholds[predictor]),
            "flagged_14_28": sum(x["flagged_14_28"] for x in leads),
            "disruptions": leads,
        }
    return result
