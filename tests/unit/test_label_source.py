from unittest.mock import MagicMock, patch

from src.mlops.label_source import is_trainable, label_source, model_label_source
from src.storage.dynamodb_client import save_metadata, update_processing_results


def test_explicit_label_source_wins():
    item = {"label_source": "zero-shot", "confidence": "0.9", "fetched_at": "2026-12-01"}
    assert label_source(item) == "zero-shot"
    assert is_trainable(item)


def test_model_label_is_not_trainable():
    assert not is_trainable({"label_source": model_label_source("v4"), "confidence": "0.9"})


def test_legacy_items_inferred_from_date_and_confidence():
    # Ingestion labels (CVE, EOL) are stored without a classifier confidence
    assert label_source({"confidence": "", "fetched_at": "2026-12-01"}) == "ingestion"
    # Before the fine-tuned model went live: zero-shot (reclassify_all.py)
    assert label_source({"confidence": "0.45", "fetched_at": "2026-03-27T06:00:00"}) == "zero-shot"
    # Since: the fine-tuned model's own prediction
    after = {"confidence": "0.80", "fetched_at": "2026-04-01T06:00:00"}
    assert label_source(after).startswith("distilbert-")
    assert not is_trainable(after)


@patch("src.storage.dynamodb_client._get_table")
def test_update_processing_results_stores_label_source(mock_table):
    table = MagicMock()
    mock_table.return_value = table
    update_processing_results("id1", "feature", 0.8, False, False, label_source="distilbert-v4")
    kwargs = table.update_item.call_args.kwargs
    assert "label_source = :src" in kwargs["UpdateExpression"]
    assert kwargs["ExpressionAttributeValues"][":src"] == "distilbert-v4"


@patch("src.storage.dynamodb_client._get_table")
def test_save_metadata_marks_ingestion_labels(mock_table):
    table = MagicMock()
    mock_table.return_value = table
    save_metadata({"item_id": "cve1", "label": "security"}, s3_key="k")
    save_metadata({"item_id": "rss1"}, s3_key="k")
    saved = [c.kwargs["Item"] for c in table.put_item.call_args_list]
    assert saved[0]["label_source"] == "ingestion"
    assert "label_source" not in saved[1]


def test_manual_label_is_held_out_and_fixed():
    from src.mlops.label_source import FIXED_SOURCES, MANUAL

    assert not is_trainable({"label_source": MANUAL, "confidence": ""})
    assert MANUAL in FIXED_SOURCES


def test_gold_file_is_valid():
    from pathlib import Path

    import yaml

    labels = {"deprecation", "security", "feature", "release", "blog", "eol"}
    path = Path(__file__).resolve().parents[2] / "evals" / "classifier_gold.yaml"
    items = yaml.safe_load(path.read_text())["items"]
    assert len({i["item_id"] for i in items}) == len(items)
    assert all(i["label"] in labels for i in items)


def test_llm_labels_are_trainable_and_kept_by_zero_shot_relabels():
    from src.mlops.label_source import FIXED_SOURCES, LLM, is_trainable

    assert is_trainable({"label": "blog", "label_source": LLM})
    assert LLM in FIXED_SOURCES
