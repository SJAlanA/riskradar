"""Prediction agent: P(late delivery) for every supplier on the replay day. Owner: Shruti (MLOps/DevOps).

``run(state)`` scores all 20 suppliers at ``state["as_of"]`` with the trained gradient-boosting model and the
trailing late-rate baseline, from ``build_features`` (nothing dated after ``as_of``). It makes no LLM call,
writes only ``predictions`` and ``provenance`` (it runs in parallel with Intelligence, so only reducer keys)
and stamps every record with ``state["revision"]``. Values are plain Python floats/ints.

``RISKRADAR_PREDICTOR=baseline`` (or ``RISKRADAR_AI=off``, the rules-only system) makes ``p_late`` the baseline.
Each ``p_late`` has a provenance record (``tool="model:<version>"``) whose ``inputs`` re-run with
``predict_one(**inputs)``.
"""

from __future__ import annotations

import os

from src.ml.baseline import BASELINE_VERSION, p_baseline_from_features
from src.ml.features import LABELS, build_features
from src.ml.predict import p_late, top_contributions
from src.ml.train import load_model
from src.provenance import load_config, load_suppliers, make_claim_id, record
from src.state import Prediction

AGENT = "prediction"
DECIMALS = 4


def predictor() -> str:
    """``model`` or ``baseline`` (the rules-only system always uses the baseline)."""
    if os.environ.get("RISKRADAR_AI", "on").lower() == "off":
        return "baseline"
    choice = os.environ.get("RISKRADAR_PREDICTOR", "model").lower()
    if choice not in ("model", "baseline"):
        raise ValueError(f"RISKRADAR_PREDICTOR must be 'model' or 'baseline', not {choice!r}")
    return choice


def _baseline_top(features: dict, p: float) -> list[dict]:
    """The baseline has one input, so it is its only driver."""
    return [{"feature": "late_rate_90d", "label": LABELS["late_rate_90d"], "value": features["late_rate_90d"],
             "contribution": round(p, 6)}]  # fmt: skip


def _score(supplier_id: str, as_of: str, which: str) -> dict:
    built = build_features(supplier_id, as_of)
    feats = built["features"]
    p_base = round(p_baseline_from_features(feats), DECIMALS)
    if which == "baseline":
        return {**built, "p_late": p_base, "p_baseline": p_base, "version": BASELINE_VERSION,
                "top": _baseline_top(feats, p_base)}  # fmt: skip
    bundle = load_model()
    return {**built, "p_late": round(p_late(bundle, feats), DECIMALS), "p_baseline": p_base,
            "version": bundle["version"], "top": top_contributions(bundle, feats)}  # fmt: skip


def predict_one(supplier_id: str, as_of: str, predictor: str = "model") -> float:
    """Re-compute one ``p_late`` from its provenance ``inputs`` (Review uses this to check the record)."""
    return _score(supplier_id, as_of, predictor)["p_late"]


def _formula(scored: dict, which: str, horizon: int, late_days: int) -> str:
    drivers = ", ".join(t["label"] for t in scored["top"])
    target = f"P(a delivery due in the next {horizon} days is {late_days}+ days late)"
    method = "trailing late rate over the last quarter" if which == "baseline" else f"model {scored['version']}"
    return f"{method}, data up to {scored['max_data_date']}: {target} = {scored['p_late']:.2f}; drivers: {drivers}"


def run(state: dict) -> dict:
    """Predictions and their provenance for all suppliers at ``state["as_of"]``."""
    as_of, revision = state["as_of"], int(state.get("revision", 0))
    which = predictor()
    cfg = load_config()["disruption"]
    predictions: dict[str, Prediction] = {}
    provenance: dict[str, dict] = {}
    for supplier in sorted(load_suppliers(), key=lambda s: s["supplier_id"]):
        sid = supplier["supplier_id"]
        scored = _score(sid, as_of, which)
        claim_id = make_claim_id(as_of, sid, "p_late")
        provenance[claim_id] = record(
            scored["p_late"],
            "prob",
            {
                "tool": f"model:{scored['version']}",
                "inputs": {"supplier_id": sid, "as_of": as_of, "predictor": which},
                "formula": _formula(scored, which, int(cfg["horizon_days"]), int(cfg["late_days"])),
            },
            scored["sources"],
            AGENT,
            as_of,
            revision,
            claim_id=claim_id,
        )
        predictions[sid] = {
            "supplier_id": sid,
            "as_of": as_of,
            "p_late": scored["p_late"],
            "p_baseline": scored["p_baseline"],
            "model_version": scored["version"],
            "top_features": scored["top"],
            "max_data_date": scored["max_data_date"],
            "claim_id": claim_id,
            "revision": revision,
        }
    return {"predictions": predictions, "provenance": provenance}
