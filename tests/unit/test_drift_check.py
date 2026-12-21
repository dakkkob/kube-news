"""Tests for the drift flow's retraining trigger: only confidence drift retrains."""

from unittest.mock import MagicMock, patch

from flows.drift_check import trigger_retraining
from src.mlops.drift_detector import DriftResult


def _result(check_type: str, drifted: bool) -> DriftResult:
    return DriftResult(
        check_type=check_type,
        current_value=0.21,
        baseline_value=0.0,
        threshold=0.2,
        is_drifted=drifted,
        timestamp="2026-12-21T06:50:00+00:00",
    )


@patch("flows.drift_check.GITHUB_TOKEN", "token")
@patch("flows.drift_check.httpx.post")
def test_embedding_drift_alone_does_not_retrain(mock_post):
    results = [_result("embedding_psi", True), _result("confidence", False)]
    assert trigger_retraining.fn(results) is False
    mock_post.assert_not_called()


@patch("flows.drift_check.GITHUB_TOKEN", "token")
@patch("flows.drift_check.httpx.post")
def test_confidence_drift_retrains(mock_post):
    mock_post.return_value = MagicMock()
    results = [_result("embedding_psi", True), _result("confidence", True)]
    assert trigger_retraining.fn(results) is True
    checks = mock_post.call_args.kwargs["json"]["client_payload"]["checks"]
    assert [c["check_type"] for c in checks] == ["confidence"]
