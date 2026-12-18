"""Tests for identifying the configured classifier model."""

from pathlib import Path
from unittest.mock import patch

from src.processing import model_loader
from src.processing.model_loader import current_model_version


def test_current_model_version_from_current_model_file(tmp_path: Path) -> None:
    current = tmp_path / "CURRENT_MODEL"
    current.write_text("s3://kube-news-raw/models/classifier/v6/\n")
    with (
        patch.object(model_loader, "CLASSIFIER_MODEL_PATH", ""),
        patch.object(model_loader, "CURRENT_MODEL_FILE", current),
    ):
        assert current_model_version() == "v6"


def test_current_model_version_prefers_local_override() -> None:
    with patch.object(model_loader, "CLASSIFIER_MODEL_PATH", "/tmp/kube-news-model/v4"):
        assert current_model_version() == "v4"


def test_current_model_version_none_without_model(tmp_path: Path) -> None:
    with (
        patch.object(model_loader, "CLASSIFIER_MODEL_PATH", ""),
        patch.object(model_loader, "CURRENT_MODEL_FILE", tmp_path / "missing"),
    ):
        assert current_model_version() is None
