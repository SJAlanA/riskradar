"""Score a feature dict with the trained bundle and explain the score. Owner: Shruti (MLOps/DevOps)."""

from __future__ import annotations

import math

import numpy as np

from src.ml.features import LABELS, vector

TOP_FEATURES = 3


def p_late(bundle: dict, features: dict) -> float:
    """Model probability that a delivery due in the horizon is late by the threshold or more."""
    row = np.array([vector(features, bundle["features"])])
    return float(bundle["model"].predict_proba(row)[0, 1])


def top_contributions(bundle: dict, features: dict, k: int = TOP_FEATURES) -> list[dict]:
    """The ``k`` features that move ``p_late`` most: contribution = P - P(feature set to its training median).

    Deterministic; ties break by feature name. Values are plain Python types; labels contain no digits.
    """
    names = bundle["features"]
    base = vector(features, names)
    rows = [base]
    for i, name in enumerate(names):
        row = list(base)
        median = bundle["medians"][name]
        row[i] = math.nan if median is None else median
        rows.append(row)
    probs = bundle["model"].predict_proba(np.array(rows))[:, 1]
    p = float(probs[0])
    contribs = [(name, p - float(probs[i + 1])) for i, name in enumerate(names)]
    contribs.sort(key=lambda c: (-abs(c[1]), c[0]))
    return [
        {
            "feature": name,
            "label": LABELS[name],
            "value": features[name],
            "contribution": round(c, 6),
        }
        for name, c in contribs[:k]
    ]
