"""Prediction agent: 20 predictions with provenance, plain types, baseline switch, reproducible. Owner: Shruti."""

import json
import re

import numpy as np
import pytest

from src.agents import prediction
from src.ml import features, train
from src.ml.baseline import BASELINE_VERSION
from src.ml.predict import p_late
from src.provenance import format_value
from src.state import Prediction

DAY = "2026-08-10"
PLAIN = (dict, list, str, int, float, bool, type(None))


@pytest.fixture(autouse=True)
def _with_news(monkeypatch):
    """The model's news features are trained on the full archive (CI trains before the tests), so read it too."""
    monkeypatch.delenv("RISKRADAR_SKIP_SOURCES", raising=False)


@pytest.fixture(scope="module")
def out() -> dict:
    return prediction.run({"as_of": DAY, "revision": 2})


def _plain(value) -> bool:
    if isinstance(value, dict):
        return all(isinstance(k, str) and _plain(v) for k, v in value.items())
    if isinstance(value, list):
        return all(_plain(v) for v in value)
    return type(value) in PLAIN


def test_writes_only_its_own_keys(out):
    assert set(out) == {"predictions", "provenance"}


def test_twenty_predictions_each_with_a_provenance_record(out):
    preds = out["predictions"]
    assert sorted(preds) == [f"S{i:02d}" for i in range(1, 21)]
    for sid, p in preds.items():
        assert set(p) == set(Prediction.__annotations__)
        rec = out["provenance"][p["claim_id"]]
        assert p["claim_id"] == f"C-{DAY}-{sid}-p_late"
        assert rec["value"] == p["p_late"] and rec["unit"] == "prob"
        assert rec["tool"] == f"model:{p['model_version']}" and rec["computed_by"] == "prediction"
        assert rec["sources"] and all(s["published_at"] is None or s["published_at"] <= DAY for s in rec["sources"])
        assert p["revision"] == rec["revision"] == 2 and p["as_of"] == rec["as_of"] == DAY
        assert format_value(rec)  # renders as a claim marker


def test_provenance_recomputes(out):
    for p in out["predictions"].values():
        inputs = out["provenance"][p["claim_id"]]["inputs"]
        assert prediction.predict_one(**inputs) == p["p_late"]


def test_values_are_probabilities_and_plain_python(out):
    json.dumps(out)
    assert _plain(out)
    for p in out["predictions"].values():
        assert 0.0 <= p["p_late"] <= 1.0 and 0.0 <= p["p_baseline"] <= 1.0
        assert type(p["p_late"]) is float and type(p["p_baseline"]) is float
        assert p["max_data_date"] <= DAY


def test_three_top_features_with_digit_free_labels(out):
    assert all(not re.search(r"\d", label) for label in features.LABELS.values())
    for p in out["predictions"].values():
        assert len(p["top_features"]) == 3
        assert all(not re.search(r"\d", t["label"]) for t in p["top_features"])
        assert [abs(t["contribution"]) for t in p["top_features"]] == sorted(
            (abs(t["contribution"]) for t in p["top_features"]), reverse=True
        )


def test_same_day_twice_gives_identical_output(out):
    again = prediction.run({"as_of": DAY, "revision": 2})
    strip = {k: {**v, "at": None} for k, v in again["provenance"].items()}
    assert again["predictions"] == out["predictions"]
    assert strip == {k: {**v, "at": None} for k, v in out["provenance"].items()}


@pytest.mark.parametrize("env", [{"RISKRADAR_PREDICTOR": "baseline"}, {"RISKRADAR_AI": "off"}])
def test_baseline_switch(monkeypatch, out, env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    base = prediction.run({"as_of": DAY, "revision": 2})
    for sid, p in base["predictions"].items():
        assert p["p_late"] == p["p_baseline"] == out["predictions"][sid]["p_baseline"]
        assert p["model_version"] == BASELINE_VERSION
        assert base["provenance"][p["claim_id"]]["inputs"]["predictor"] == "baseline"


def test_unknown_predictor_is_rejected(monkeypatch):
    monkeypatch.setenv("RISKRADAR_PREDICTOR", "llm")
    with pytest.raises(ValueError, match="RISKRADAR_PREDICTOR"):
        prediction.run({"as_of": DAY, "revision": 0})


def test_missing_model_fails_with_a_clear_message(monkeypatch, tmp_path):
    monkeypatch.setattr(train, "safe_path", lambda rel: tmp_path / rel.replace("/", "_"))
    train.load_model.cache_clear()
    try:
        with pytest.raises(FileNotFoundError, match="make train"):
            prediction.run({"as_of": DAY, "revision": 0})
    finally:
        train.load_model.cache_clear()


def test_training_twice_gives_identical_predictions():
    """A fresh training run with the same seed reproduces the committed model's scores exactly."""
    fresh = train.train(seed=7, save=False)
    committed = train.load_model()
    assert fresh["version"] == committed["version"], "models/ is stale: run `make train` and commit"
    rows = [features.build_features(s, d)["features"] for s in ("S04", "S11", "S15") for d in ("2026-07-20", DAY)]
    assert [p_late(fresh, r) for r in rows] == [p_late(committed, r) for r in rows]
    assert np.isclose(fresh["threshold"], committed["threshold"])
