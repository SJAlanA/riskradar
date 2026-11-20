"""Train the disruption model on supplier-days before the replay window. Owner: Shruti (MLOps/DevOps).

    python -m src.ml.train [--seed 7]

**Target** (``config.json`` ``disruption``): for supplier *s* on day *t*, ``y = 1`` if any delivery promised
in ``(t, t + horizon_days]`` arrives ``late_days`` or more days late. The label reads the future, so only
training and evaluation call ``label``; the agent never does.

**Rows** are supplier-days from ``WARMUP_DAYS`` after the history starts until ``horizon_days`` before the
replay window, so no training label looks at a delivery due inside the window. The last
``VALIDATION_FRACTION`` of those days (after a ``horizon_days`` gap, so train and validation labels do not
overlap) picks the hyperparameters and both alert thresholds (best F1 within ``FA_BUDGET_PER_100`` false alarms
per 100 supplier-days); the final model is refit on all rows.

Writes ``models/disruption_gbm.joblib`` and ``models/model_card.json``.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import math
import time
from datetime import date, timedelta

import joblib
import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import brier_score_loss, precision_score, recall_score, roc_auc_score

from src.data.archive import replay_window
from src.ml.baseline import BASELINE_VERSION, p_baseline_from_features
from src.ml.features import DELIVERIES_CSV, FEATURES, build_features, histories, vector
from src.provenance import load_config
from src.security import safe_path

MODEL_PATH = "models/disruption_gbm.joblib"
CARD_PATH = "models/model_card.json"
MODEL_NAME = "disruption_gbm"
WARMUP_DAYS = 90
VALIDATION_FRACTION = 0.25
PARAM_GRID = tuple(
    {"learning_rate": lr, "max_leaf_nodes": leaves, "min_samples_leaf": 40, "l2_regularization": 1.0}
    for lr in (0.03, 0.1)
    for leaves in (7, 15, 31)
)
MAX_ITER = 200
FA_BUDGET_PER_100 = 5.0  # alert thresholds: at most 5 false alarms per 100 supplier-days on validation


def label(supplier_id: str, as_of: str) -> int:
    """1 if a delivery due in ``(as_of, as_of + horizon_days]`` is ``late_days`` or more late (reads the future)."""
    cfg = load_config()["disruption"]
    h = histories()[supplier_id]
    day = date.fromisoformat(as_of).toordinal()
    due = (h.promised > day) & (h.promised <= day + int(cfg["horizon_days"]))
    return int(bool((h.late_days[due] >= int(cfg["late_days"])).any()))


def history_bounds() -> tuple[str, str]:
    """First and last day a training row may have (no label reaches into the replay window)."""
    horizon = int(load_config()["disruption"]["horizon_days"])
    first_delivery = min(int(h.order.min()) for h in histories().values())
    start = date.fromordinal(first_delivery) + timedelta(days=WARMUP_DAYS)
    end = date.fromisoformat(replay_window()[0]) - timedelta(days=horizon + 1)
    return start.isoformat(), end.isoformat()


def days_between(first: str, last: str) -> list[str]:
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]


def dataset(days: list[str], names: tuple[str, ...] = FEATURES) -> dict:
    """Feature matrix, labels and baseline scores for every supplier on every day in ``days``."""
    rows, y, base, keys = [], [], [], []
    for day in days:
        for sid in sorted(histories()):
            feats = build_features(sid, day)["features"]
            rows.append(vector(feats, names))
            base.append(p_baseline_from_features(feats))
            y.append(label(sid, day))
            keys.append((sid, day))
    return {"X": np.array(rows), "y": np.array(y), "baseline": np.array(base), "keys": keys}


def _subset(data: dict, days: set[str]) -> dict:
    mask = np.array([day in days for _, day in data["keys"]])
    return {
        "X": data["X"][mask],
        "y": data["y"][mask],
        "baseline": data["baseline"][mask],
        "keys": [k for k, m in zip(data["keys"], mask, strict=True) if m],
    }


def _drop_unobserved(data: dict, names: tuple[str, ...]) -> tuple[tuple[str, ...], dict, list[str]]:
    """Drop features never observed in training (e.g. weather before the archive is fetched)."""
    keep = [i for i in range(len(names)) if not np.isnan(data["X"][:, i]).all()]
    unobserved = [n for i, n in enumerate(names) if i not in keep]
    return tuple(names[i] for i in keep), {**data, "X": data["X"][:, keep]}, unobserved


def fit(X: np.ndarray, y: np.ndarray, params: dict, seed: int) -> HistGradientBoostingClassifier:
    model = HistGradientBoostingClassifier(max_iter=MAX_ITER, early_stopping=False, random_state=seed, **params)
    return model.fit(X, y)


def choose_threshold(y: np.ndarray, p: np.ndarray, fa_budget_per_100: float | None = None) -> float:
    """The alert threshold with the best F1 on validation among those within the false-alarm budget.

    False alarms per 100 supplier-days = 100 x (flagged and y == 0) / all rows, as in ``src.ml.backtest``.
    Plain best-F1 is not enough: when the model is weak on validation, F1 peaks at "flag everything"
    (iteration log, docs/iterations/mlops_devops.md). Ties go to the higher threshold (fewer alerts). If no
    threshold that flags anything fits the budget, the highest threshold is returned.
    """
    budget = FA_BUDGET_PER_100 if fa_budget_per_100 is None else fa_budget_per_100  # read at call time
    best, best_f1 = 1.0, -1.0
    n = len(y)
    for t in sorted({round(float(v), 6) for v in p}, reverse=True):
        flagged = p >= t
        if 100 * int((flagged & (y == 0)).sum()) / n > budget:
            break  # thresholds are descending, so every lower one flags at least as many negatives
        tp = int((flagged & (y == 1)).sum())
        f1 = 2 * tp / (int(flagged.sum()) + int(y.sum())) if tp else 0.0
        if f1 > best_f1:
            best, best_f1 = t, f1
    return best


def scores(y: np.ndarray, p: np.ndarray, threshold: float) -> dict:
    """AUC, Brier score and precision/recall at ``threshold`` (plain floats)."""
    flagged = (p >= threshold).astype(int)
    return {
        "auc": round(float(roc_auc_score(y, p)), 4) if len(set(y.tolist())) == 2 else None,
        "brier": round(float(brier_score_loss(y, np.clip(p, 0, 1))), 4),
        "precision": round(float(precision_score(y, flagged, zero_division=0)), 4),
        "recall": round(float(recall_score(y, flagged, zero_division=0)), 4),
        "threshold": round(float(threshold), 6),
    }


def _version(seed: int, params: dict, names: tuple[str, ...]) -> str:
    digest = hashlib.sha256(safe_path(DELIVERIES_CSV).read_bytes())
    digest.update(json.dumps([seed, params, names], sort_keys=True).encode())
    return f"gbm-{digest.hexdigest()[:8]}"


def train(seed: int = 7, exclude: frozenset[str] = frozenset(), save: bool = True) -> dict:
    """Train, choose hyperparameters and thresholds on validation, refit on all training days.

    ``exclude`` drops feature names (ablation). Returns the bundle the agent loads.
    """
    horizon = int(load_config()["disruption"]["horizon_days"])
    first, last = history_bounds()
    days = days_between(first, last)
    n_val = math.ceil(len(days) * VALIDATION_FRACTION)
    train_days, val_days = days[: -n_val - horizon], days[-n_val:]
    full = dataset(days, tuple(n for n in FEATURES if n not in exclude))
    names, full, unobserved = _drop_unobserved(full, tuple(n for n in FEATURES if n not in exclude))
    tr, va = _subset(full, set(train_days)), _subset(full, set(val_days))

    trials = []
    for params in PARAM_GRID:
        p = fit(tr["X"], tr["y"], params, seed).predict_proba(va["X"])[:, 1]
        trials.append((roc_auc_score(va["y"], p), -brier_score_loss(va["y"], p), params, p))
    _, _, best_params, val_p = max(trials, key=lambda t: (t[0], t[1]))
    threshold = choose_threshold(va["y"], val_p)
    baseline_threshold = choose_threshold(va["y"], va["baseline"])

    model = fit(full["X"], full["y"], best_params, seed)
    medians = {n: float(np.nanmedian(full["X"][:, i])) if not np.isnan(full["X"][:, i]).all() else None
               for i, n in enumerate(names)}  # fmt: skip
    version = _version(seed, best_params, names)
    bundle = {
        "version": version,
        "model": model,
        "features": names,
        "medians": medians,
        "threshold": threshold,
        "baseline_threshold": baseline_threshold,
    }
    card = {
        "name": MODEL_NAME,
        "version": version,
        "seed": seed,
        "algorithm": f"sklearn {sklearn.__version__} HistGradientBoostingClassifier",
        "hyperparameters": {**best_params, "max_iter": MAX_ITER, "early_stopping": False},
        "hyperparameter_search": [{"params": t[2], "validation_auc": round(float(t[0]), 4)} for t in trials],
        "target": "1 if a delivery due in (as_of, as_of + horizon_days] is >= late_days late",
        "disruption_config": load_config()["disruption"],
        "training_range": {"first_as_of": first, "last_as_of": last, "rows": len(full["y"])},
        "validation_range": {"first_as_of": val_days[0], "last_as_of": val_days[-1], "rows": len(va["y"])},
        "positive_rate": {"training": round(float(full["y"].mean()), 4), "validation": round(float(va["y"].mean()), 4)},
        "features": list(names),
        "unobserved_features": unobserved,
        "excluded_features": sorted(exclude),
        "threshold": round(float(threshold), 6),
        "threshold_rule": f"best F1 on validation with at most {FA_BUDGET_PER_100:g} false alarms per 100 supplier-days",
        "baseline": {"version": BASELINE_VERSION, "threshold": round(float(baseline_threshold), 6)},
        "validation_metrics": {
            "model": scores(va["y"], val_p, threshold),
            "baseline": scores(va["y"], va["baseline"], baseline_threshold),
        },
    }
    if save:
        joblib.dump(bundle, safe_path(MODEL_PATH))
        safe_path(CARD_PATH).write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")
        load_model.cache_clear()
    return {**bundle, "card": card}


@functools.cache
def load_model() -> dict:
    """The saved bundle, loaded once per process."""
    path = safe_path(MODEL_PATH)
    if not path.exists():
        raise FileNotFoundError(f"{MODEL_PATH} is missing; run `make train` (python -m src.ml.train)")
    return joblib.load(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    started = time.perf_counter()
    card = train(args.seed)["card"]
    print(json.dumps({k: card[k] for k in ("version", "training_range", "threshold", "validation_metrics")}, indent=2))
    print(f"trained in {time.perf_counter() - started:.1f} s -> {MODEL_PATH}, {CARD_PATH}")


if __name__ == "__main__":
    main()
