"""The non-AI baseline the model must beat. Owner: Shruti (MLOps/DevOps).

p_baseline = the supplier's trailing 90-day late rate: the share of its deliveries received in the last
90 days that arrived after their promised date. It uses ``build_features``, so it sees exactly the
same data as the model and nothing after ``as_of``.
"""

from src.ml.features import build_features

BASELINE_VERSION = "baseline-late-rate-90d"


def p_baseline_from_features(features: dict) -> float:
    """Baseline probability from a feature dict (0.0 when the supplier delivered nothing in 90 days)."""
    rate = features["late_rate_90d"]
    return 0.0 if rate is None else float(rate)


def p_baseline(supplier_id: str, as_of: str) -> float:
    return p_baseline_from_features(build_features(supplier_id, as_of)["features"])
