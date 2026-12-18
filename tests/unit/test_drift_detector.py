"""Tests for drift detection (PSI computation and confidence drift)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from src.mlops.drift_detector import (
    MIN_BASELINE_SAMPLES,
    _compute_psi,
    _fit_pca,
    _project_pca,
    check_confidence_drift,
)

# ---------------------------------------------------------------------------
# PSI unit tests
# ---------------------------------------------------------------------------


def test_psi_identical_distributions() -> None:
    """PSI should be ~0 for identical distributions."""
    rng = np.random.default_rng(42)
    data = rng.normal(0, 1, size=1000)
    psi = _compute_psi(data, data)
    assert psi < 0.01


def test_psi_shifted_distribution() -> None:
    """PSI should be significant for a clearly shifted distribution."""
    rng = np.random.default_rng(42)
    expected = rng.normal(0, 1, size=1000)
    actual = rng.normal(2, 1, size=1000)  # Mean-shifted by 2 std devs
    psi = _compute_psi(expected, actual)
    assert psi > 0.2  # Should exceed "moderate shift" threshold


def test_psi_slightly_shifted() -> None:
    """PSI should be moderate for a slight shift."""
    rng = np.random.default_rng(42)
    expected = rng.normal(0, 1, size=1000)
    actual = rng.normal(0.3, 1, size=1000)  # Slight shift
    psi = _compute_psi(expected, actual)
    assert 0.0 < psi < 0.5  # Detectable but not extreme


def test_psi_non_negative() -> None:
    """PSI should always be non-negative."""
    rng = np.random.default_rng(42)
    for _ in range(10):
        expected = rng.normal(0, 1, size=200)
        actual = rng.normal(rng.uniform(-1, 1), 1, size=200)
        psi = _compute_psi(expected, actual)
        assert psi >= 0


# ---------------------------------------------------------------------------
# PCA unit tests
# ---------------------------------------------------------------------------


def test_pca_fit_and_project() -> None:
    """PCA should reduce dimensions and preserve relative structure."""
    rng = np.random.default_rng(42)
    vectors = rng.normal(0, 1, size=(100, 384))
    pca = _fit_pca(vectors, n_components=10)

    assert pca["mean"].shape == (384,)
    assert pca["components"].shape == (10, 384)

    projected = _project_pca(vectors, pca)
    assert projected.shape == (100, 10)


def test_pca_projection_consistency() -> None:
    """Same vectors should project to same coordinates."""
    rng = np.random.default_rng(42)
    vectors = rng.normal(0, 1, size=(50, 384))
    pca = _fit_pca(vectors, n_components=5)

    p1 = _project_pca(vectors, pca)
    p2 = _project_pca(vectors, pca)
    np.testing.assert_array_almost_equal(p1, p2)


# ---------------------------------------------------------------------------
# Confidence drift check (mocked DynamoDB)
# ---------------------------------------------------------------------------

V6 = "distilbert-v6"
V6_BASELINE = {"mean_confidence": "0.88", "label_source": V6}


def _items(*confidences: str, source: str = V6) -> list[dict[str, str]]:
    return [{"confidence": c, "label": "release", "label_source": source} for c in confidences]


@pytest.fixture
def drift_db():
    """Mocked storage and CURRENT_MODEL = v6."""
    with (
        patch("src.mlops.drift_detector.current_model_version", return_value="v6"),
        patch("src.mlops.drift_detector.query_classified_items") as query,
        patch("src.mlops.drift_detector.get_drift_baseline") as get_baseline,
        patch("src.mlops.drift_detector.save_drift_baseline") as save_baseline,
        patch("src.mlops.drift_detector.save_drift_metric") as save_metric,
    ):
        yield SimpleNamespace(
            query=query, get_baseline=get_baseline, save_baseline=save_baseline, save=save_metric
        )


def test_confidence_drift_no_drift(drift_db: SimpleNamespace) -> None:
    drift_db.query.return_value = _items("0.85", "0.90", "0.88")
    drift_db.get_baseline.return_value = V6_BASELINE
    result = check_confidence_drift(days=7)
    assert not result.is_drifted
    assert result.check_type == "confidence"
    assert drift_db.save.call_args.args[2]["label_source"] == V6


def test_confidence_drift_detected(drift_db: SimpleNamespace) -> None:
    drift_db.query.return_value = _items("0.60", "0.55", "0.58")
    drift_db.get_baseline.return_value = V6_BASELINE
    result = check_confidence_drift(days=7)
    assert result.is_drifted
    assert result.details["delta"] > 0.05


def test_confidence_drift_counts_only_the_deployed_model(drift_db: SimpleNamespace) -> None:
    """Zero-shot relabels, earlier models and ingestion labels don't count."""
    drift_db.query.return_value = (
        _items("0.88", "0.86")
        + _items("0.40", "0.45", source="zero-shot")
        + _items("0.95", source="distilbert-v5")
        + [{"confidence": "", "label": "security", "label_source": "ingestion"}]
    )
    drift_db.get_baseline.return_value = V6_BASELINE
    result = check_confidence_drift(days=7)
    assert not result.is_drifted
    assert abs(result.current_value - 0.87) < 1e-6
    assert result.details["sample_count"] == 2


def test_confidence_drift_collects_baseline_for_new_model(drift_db: SimpleNamespace) -> None:
    """After a model change, no verdict until the new model has made enough predictions."""
    drift_db.query.return_value = _items(*["0.70"] * (MIN_BASELINE_SAMPLES - 1))
    v5_baseline = {"mean_confidence": "0.86", "label_source": "distilbert-v5"}
    drift_db.get_baseline.return_value = v5_baseline
    result = check_confidence_drift(days=7)
    assert not result.is_drifted
    assert result.details == {
        "action": "collecting_baseline",
        "model": V6,
        "sample_count": MIN_BASELINE_SAMPLES - 1,
    }
    drift_db.save_baseline.assert_not_called()
    drift_db.save.assert_not_called()


def test_confidence_drift_creates_baseline_for_new_model(drift_db: SimpleNamespace) -> None:
    drift_db.query.return_value = _items(*["0.70"] * MIN_BASELINE_SAMPLES) + _items(
        "0.95", source="distilbert-v5"
    )
    drift_db.get_baseline.return_value = {"mean_confidence": "0.16"}  # old, no model recorded
    result = check_confidence_drift(days=7)
    assert not result.is_drifted
    assert result.details["action"] == "baseline_created"
    saved = drift_db.save_baseline.call_args.args[1]
    assert saved["label_source"] == V6
    assert abs(float(saved["mean_confidence"]) - 0.70) < 1e-6
    assert saved["sample_count"] == str(MIN_BASELINE_SAMPLES)


def test_confidence_drift_no_recent_items(drift_db: SimpleNamespace) -> None:
    drift_db.query.return_value = _items("0.80", source="zero-shot")
    drift_db.get_baseline.return_value = V6_BASELINE
    result = check_confidence_drift(days=7)
    assert not result.is_drifted
    assert result.details.get("error") == "no_recent_items"


def test_confidence_drift_without_deployed_model() -> None:
    with patch("src.mlops.drift_detector.current_model_version", return_value=None):
        result = check_confidence_drift(days=7)
    assert not result.is_drifted
    assert result.details == {"error": "no_model_deployed"}
