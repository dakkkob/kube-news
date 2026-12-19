"""Evaluate fine-tuned classifier versions against the hand-checked gold set.

Each model classifies the gold items exactly as the process flow does (title + cleaned body,
first 2000 chars, 256 tokens, ``unknown`` under a 0.3 top score, then the source-type and
deprecation label rules of src.processing.label_policy) and is scored with
``src.mlops.gold_eval``. Item texts are fetched from S3 once and cached. ``--raw`` skips the
label rules.

    python models/classifier/eval_gold.py                 # the production model (CURRENT_MODEL)
    python models/classifier/eval_gold.py v1 v5 v6        # versions from S3
    python models/classifier/eval_gold.py --model-dir /tmp/kube-news-classifier-output/best_model
    python models/classifier/eval_gold.py v5 --mlflow     # also log a run per model to MLflow
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from src.config import CLASSIFIER_S3_PREFIX, MLFLOW_EXPERIMENT_NAME, MLFLOW_TRACKING_URI  # noqa: E402
from src.mlops.gold_eval import UNKNOWN, format_report, load_gold, score  # noqa: E402
from src.processing.deprecation_rule import matches_deprecation_keywords  # noqa: E402
from src.processing.label_policy import apply_label_policy, deprecation_label  # noqa: E402
from src.processing.model_loader import download_model, ensure_model_downloaded  # noqa: E402
from src.processing.text_cleaner import build_document  # noqa: E402
from src.storage.dynamodb_client import _get_table  # noqa: E402
from src.storage.s3_client import get_item  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

THRESHOLD = 0.3  # as src/processing/classifier.py
MAX_CHARS = 2000
MAX_LENGTH = 256
BATCH_SIZE = 16
TEXT_CACHE = Path("/tmp/kube-news-gold-inputs.json")


def _input(item_id: str) -> dict[str, Any]:
    db_item = _get_table().get_item(Key={"item_id": item_id}).get("Item") or {}
    full_item = dict(db_item)
    if db_item.get("s3_key"):
        with contextlib.suppress(Exception):
            full_item = {**db_item, **get_item(db_item["s3_key"])}
    return {
        "text": build_document(full_item),
        "source_type": db_item.get("source_type", ""),
        "keyword_deprecation": matches_deprecation_keywords(full_item),
    }


def gold_inputs(gold: list[dict]) -> tuple[list[str], list[str], list[bool]]:
    """The document each gold item is classified on (its title if the text is missing), its
    source type and whether the deprecation keyword rule flags it. Cached across runs (the gold
    set rarely changes)."""
    cache = json.loads(TEXT_CACHE.read_text()) if TEXT_CACHE.exists() else {}
    missing = [
        g["item_id"] for g in gold if "keyword_deprecation" not in cache.get(g["item_id"], {})
    ]
    if missing:
        logger.info("Fetching %d gold items from DynamoDB / S3", len(missing))
        with ThreadPoolExecutor(max_workers=8) as pool:  # boto3's pool holds 10
            cache.update(zip(missing, pool.map(_input, missing), strict=True))
        TEXT_CACHE.write_text(json.dumps(cache))
    docs = [cache[g["item_id"]]["text"] or g["title"] for g in gold]
    sources = [cache[g["item_id"]]["source_type"] for g in gold]
    return docs, sources, [cache[g["item_id"]]["keyword_deprecation"] for g in gold]


def predict(
    model_dir: str,
    texts: list[str],
    source_types: list[str] | None = None,
    keyword_flags: list[bool] | None = None,
) -> list[str]:
    """Labels as the process flow assigns them (``unknown`` under the threshold).

    With ``source_types`` the source-type label rule applies, with ``keyword_flags`` (the
    deprecation keyword rule's verdicts) the deprecation rule, as in production.
    """
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(model_dir)
    model = AutoModelForSequenceClassification.from_pretrained(model_dir).eval()
    label_file = Path(model_dir) / "label2id.json"
    label2id = json.loads(label_file.read_text()) if label_file.exists() else model.config.label2id
    id2label = {v: k for k, v in label2id.items()}

    predictions: list[str] = []
    for start in range(0, len(texts), BATCH_SIZE):
        batch = [t[:MAX_CHARS] for t in texts[start : start + BATCH_SIZE]]
        inputs = tokenizer(
            batch, truncation=True, padding=True, max_length=MAX_LENGTH, return_tensors="pt"
        )
        with torch.no_grad():
            probs = torch.nn.functional.softmax(model(**inputs).logits, dim=-1)
        for row in probs.tolist():
            scores = {id2label[i]: p for i, p in enumerate(row)}
            top = max(scores, key=scores.__getitem__)
            label = top if scores[top] >= THRESHOLD else UNKNOWN
            if source_types is not None:
                label, _ = apply_label_policy(
                    label, scores[top], scores, source_types[len(predictions)]
                )
            if keyword_flags is not None:
                label = deprecation_label(label, keyword_flags[len(predictions)])
            predictions.append(label)
    return predictions


def _log_mlflow(name: str, result: dict, report: str, gold_size: int, raw: bool) -> None:
    import mlflow

    mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
    mlflow.set_experiment(MLFLOW_EXPERIMENT_NAME)
    rule = "none" if raw else "github_release+deprecation_keywords"  # src.processing.label_policy
    with mlflow.start_run(run_name=f"gold-eval-{name}" + ("-raw" if raw else "")):
        mlflow.set_tags({"eval_set": "gold", "model_version": name, "label_rule": rule})
        mlflow.log_params({"gold_size": gold_size, "threshold": THRESHOLD})
        mlflow.log_metrics(
            {
                "gold_accuracy": result["accuracy"],
                "gold_f1_macro": result["f1_macro"],
                "gold_f1_weighted": result["f1_weighted"],
                "gold_unknown": result["unknown"],
                **{f"gold_f1_{c}": row["f1-score"] for c, row in result["per_class"].items()},
            }
        )
        mlflow.log_text(report, "gold_report.txt")
        mlflow.log_dict(result, "gold_result.json")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "versions", nargs="*", help="model versions in S3, e.g. v5 (default: CURRENT_MODEL)"
    )
    parser.add_argument("--model-dir", action="append", default=[], help="a local model directory")
    parser.add_argument("--mlflow", action="store_true", help="log one MLflow run per model")
    parser.add_argument("--json", type=Path, help="write all results to this JSON file")
    parser.add_argument("--raw", action="store_true", help="the model alone, no label rules")
    args = parser.parse_args()

    models: dict[str, str | None] = {
        v: download_model(f"{CLASSIFIER_S3_PREFIX}{v}/") for v in args.versions
    }
    models.update({d: d for d in args.model_dir})
    if not models:
        current = ensure_model_downloaded()
        models = {Path(current).name if current else "CURRENT_MODEL": current}

    gold = load_gold()
    labels = [g["label"] for g in gold]
    docs, source_types, keyword_flags = gold_inputs(gold)

    results = {}
    for name, model_dir in models.items():
        if not model_dir:
            logger.error("%s: model not available, skipped", name)
            continue
        rules = (None, None) if args.raw else (source_types, keyword_flags)
        result = score(labels, predict(model_dir, docs, *rules))
        report = format_report(name, result)
        print(f"\n{report}\n")
        results[name] = result
        if args.mlflow and MLFLOW_TRACKING_URI:
            try:
                _log_mlflow(name, result, report, len(gold), args.raw)
            except Exception:
                logger.warning("MLflow logging failed for %s", name, exc_info=True)

    if len(results) > 1:
        print(
            f"{'model':<10} {'acc':>6} {'macroF1':>8} "
            + " ".join(f"{c[:6]:>6}" for c in next(iter(results.values()))["per_class"])
        )
        for name, r in results.items():
            per_class = " ".join(f"{row['f1-score']:>6.2f}" for row in r["per_class"].values())
            print(f"{Path(name).name:<10} {r['accuracy']:>6.3f} {r['f1_macro']:>8.3f} {per_class}")
    if args.json:
        args.json.write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
