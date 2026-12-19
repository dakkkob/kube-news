"""Fine-tune DistilBERT on silver labels from the zero-shot classifier.

Only zero-shot and ingestion-time labels are used: items the fine-tuned model
labelled itself are left out, and so is the hand-checked gold set, which is the test
set for models/classifier/eval_gold.py (see src/mlops/label_source.py).

The loss is weighted by inverse class frequency and the best epoch is picked by
macro F1: `deprecation` is ~2.5% of the data, and with a plain loss the model
never predicts it (v1-v5).

Quality gate: the new and the current model are both scored on the gold set, and the new
model must be no worse on accuracy and macro F1 (src.mlops.gold_eval.quality_gate).
`publish` refuses a model that failed unless given --force; the retrain workflow opens an
issue instead of a PR for it.

Designed to run on GitHub Actions (7 GB RAM).  Reads training data from
DynamoDB + S3, trains a DistilBERT sequence classifier, evaluates, logs
metrics to MLflow (Databricks Free), and uploads the model to S3.

Two stages, so the AWS credentials used for the upload are fresh (the GitHub
OIDC session expires after 1 hour, and training alone takes longer):

    python models/classifier/train.py train     # train + evaluate, save locally
    python models/classifier/train.py publish   # upload to S3, update CURRENT_MODEL
    python models/classifier/train.py publish --force   # even if the gate failed
    python models/classifier/train.py           # both
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

# Ensure project root is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import numpy as np
import torch
from datasets import Dataset
from sklearn.metrics import accuracy_score, classification_report, f1_score
from sklearn.model_selection import train_test_split
from transformers import (
    AutoModelForSequenceClassification,
    AutoTokenizer,
    Trainer,
    TrainingArguments,
)

from models.classifier.eval_gold import gold_inputs, predict
from src.config import (
    AWS_REGION,
    CLASSIFIER_S3_PREFIX,
    MLFLOW_EXPERIMENT_NAME,
    MLFLOW_TRACKING_URI,
    S3_BUCKET,
)
from src.mlops.gold_eval import (
    format_comparison_md,
    format_report,
    load_gold,
    quality_gate,
    score,
)
from src.mlops.label_source import is_trainable, label_source
from src.processing.label_policy import policy_label
from src.processing.model_loader import ensure_model_downloaded
from src.processing.text_cleaner import build_document
from src.storage.dynamodb_client import query_classified_items
from src.storage.s3_client import get_item

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

MODEL_NAME = "distilbert-base-uncased"
MAX_LENGTH = 256
MIN_SAMPLES = 100

LABEL_NAMES = ["deprecation", "security", "feature", "release", "blog", "eol"]
LABEL2ID = {name: i for i, name in enumerate(LABEL_NAMES)}
ID2LABEL = {i: name for i, name in enumerate(LABEL_NAMES)}

OUTPUT_DIR = os.environ.get("CLASSIFIER_OUTPUT_DIR", "/tmp/kube-news-classifier-output")
MODEL_DIR = f"{OUTPUT_DIR}/best_model"
CANDIDATE_FILE = f"{OUTPUT_DIR}/candidate.json"
REPORT_FILE = f"{OUTPUT_DIR}/report.md"


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------


def _load_training_data() -> tuple[list[str], list[int]]:
    """Fetch silver-labeled items from DynamoDB + S3, without the model's own labels."""
    logger.info("Fetching classified items from DynamoDB (all labeled)...")
    items = query_classified_items(days=3650, min_confidence=0.0, limit=10000)
    logger.info("Found %d candidate items", len(items))

    by_source: dict[str, int] = {}
    for item in items:
        source = label_source(item)
        by_source[source] = by_source.get(source, 0) + 1
    logger.info("Labels by source: %s", by_source)
    items = [item for item in items if is_trainable(item)]
    logger.info(
        "%d items with zero-shot / ingestion labels (model's own and gold skipped)", len(items)
    )

    texts: list[str] = []
    labels: list[int] = []

    for item in items:
        # Same source-type rule as at inference: silver labels call many releases `feature`
        label_str = policy_label(item.get("label", ""), item.get("source_type"))
        if label_str not in LABEL2ID:
            continue

        # Try to get full text from S3
        s3_key = item.get("s3_key", "")
        body = ""
        if s3_key:
            try:
                full_item = get_item(s3_key)
                body = full_item.get("body", "") or full_item.get("content", "") or ""
            except Exception:
                pass

        text = build_document(
            {
                "title": item.get("title", ""),
                "body": body,
                "content": body,
            }
        )

        if len(text.strip()) < 20:
            continue

        texts.append(text[:2000])  # Truncate long docs
        labels.append(LABEL2ID[label_str])

    return texts, labels


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def _compute_metrics(eval_pred: tuple) -> dict[str, float]:  # type: ignore[type-arg]
    """Compute accuracy, weighted F1 and macro F1 for the Trainer."""
    logits, label_ids = eval_pred
    predictions = np.argmax(logits, axis=-1)
    acc = accuracy_score(label_ids, predictions)
    f1 = f1_score(label_ids, predictions, average="weighted", zero_division=0)
    labels = list(range(len(LABEL_NAMES)))
    f1_macro = f1_score(label_ids, predictions, labels=labels, average="macro", zero_division=0)
    return {"accuracy": float(acc), "f1_weighted": float(f1), "f1_macro": float(f1_macro)}


# ---------------------------------------------------------------------------
# Class weighting
# ---------------------------------------------------------------------------


def _class_weights(labels: list[int]) -> list[float]:
    """Balanced inverse-frequency weights: n / (num_classes * count).

    A class absent from the training labels gets weight 1.0.
    """
    counts = np.bincount(labels, minlength=len(LABEL_NAMES))
    total = len(labels)
    return [float(total / (len(LABEL_NAMES) * count)) if count else 1.0 for count in counts]


class WeightedTrainer(Trainer):
    """Trainer with a class-weighted cross-entropy loss."""

    def __init__(self, *args: object, class_weights: list[float], **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.class_weights = torch.tensor(class_weights, dtype=torch.float)

    def compute_loss(  # type: ignore[override]
        self,
        model: torch.nn.Module,
        inputs: dict[str, torch.Tensor],
        return_outputs: bool = False,
        num_items_in_batch: object = None,
    ) -> torch.Tensor | tuple[torch.Tensor, object]:
        labels = inputs.pop("labels")
        outputs = model(**inputs)
        loss_fn = torch.nn.CrossEntropyLoss(weight=self.class_weights.to(outputs.logits.device))
        loss = loss_fn(outputs.logits, labels)
        return (loss, outputs) if return_outputs else loss


# ---------------------------------------------------------------------------
# S3 upload
# ---------------------------------------------------------------------------


def _next_model_version() -> int:
    """Determine the next model version number from S3."""
    import boto3

    s3 = boto3.client("s3", region_name=AWS_REGION)
    prefix = CLASSIFIER_S3_PREFIX
    response = s3.list_objects_v2(Bucket=S3_BUCKET, Prefix=prefix, Delimiter="/")
    versions = []
    for cp in response.get("CommonPrefixes", []):
        folder = cp["Prefix"].rstrip("/").split("/")[-1]
        if folder.startswith("v") and folder[1:].isdigit():
            versions.append(int(folder[1:]))
    return max(versions, default=0) + 1


def _upload_model_to_s3(local_dir: str, version: int) -> str:
    """Upload model directory to S3. Returns the S3 prefix."""
    import boto3

    s3 = boto3.client("s3", region_name=AWS_REGION)
    s3_prefix = f"{CLASSIFIER_S3_PREFIX}v{version}/"

    for root, _dirs, files in os.walk(local_dir):
        for filename in files:
            local_path = os.path.join(root, filename)
            relative = os.path.relpath(local_path, local_dir)
            s3_key = f"{s3_prefix}{relative}"
            s3.upload_file(local_path, S3_BUCKET, s3_key)
            logger.info("Uploaded %s → s3://%s/%s", relative, S3_BUCKET, s3_key)

    return s3_prefix


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _github_output(**values: object) -> None:
    """Expose values to later workflow steps (no-op outside GitHub Actions)."""
    github_output = os.environ.get("GITHUB_OUTPUT", "")
    if github_output:
        with open(github_output, "a") as f:
            for key, value in values.items():
                f.write(f"{key}={value}\n")


def _load_current_model() -> tuple[str, str, AutoModelForSequenceClassification] | None:
    """Download the production model (CURRENT_MODEL) for a side-by-side comparison.

    Done before training, while the AWS credentials are still valid.
    """
    local_dir = ensure_model_downloaded()
    if not local_dir:
        logger.warning("Current model unavailable; PR will have no comparison")
        return None
    model = AutoModelForSequenceClassification.from_pretrained(local_dir)
    if model.config.label2id != LABEL2ID:
        logger.warning(
            "Current model has different labels %s; skipping comparison", model.config.label2id
        )
        return None
    return Path(local_dir).name, local_dir, model


def train() -> None:
    """Train and evaluate a candidate model; save it locally (no upload)."""
    texts, labels = _load_training_data()

    if len(texts) < MIN_SAMPLES:
        logger.error(
            "Not enough training data: %d samples (minimum %d). "
            "Wait for more items to be classified.",
            len(texts),
            MIN_SAMPLES,
        )
        sys.exit(1)

    current = _load_current_model()

    # Gold set texts and the current model's gold score, while AWS credentials are valid
    gold = load_gold()
    gold_labels = [g["label"] for g in gold]
    gold_docs, gold_sources, gold_keywords = gold_inputs(gold)
    current_gold = (
        score(gold_labels, predict(current[1], gold_docs, gold_sources, gold_keywords))
        if current
        else None
    )
    if current_gold:
        logger.info("Current model on gold:\n%s", format_report(current[0], current_gold))

    # Label distribution
    label_dist = {name: labels.count(i) for name, i in LABEL2ID.items()}
    logger.info("Label distribution: %s", label_dist)
    logger.info("Total training samples: %d", len(texts))

    # Train/val split
    train_texts, val_texts, train_labels, val_labels = train_test_split(
        texts, labels, test_size=0.2, stratify=labels, random_state=42
    )
    logger.info("Train: %d, Val: %d", len(train_texts), len(val_texts))

    class_weights = _class_weights(train_labels)
    weights_by_name = {name: round(class_weights[i], 3) for name, i in LABEL2ID.items()}
    logger.info("Class weights: %s", weights_by_name)

    # Tokenize
    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
    train_encodings = tokenizer(train_texts, truncation=True, padding=True, max_length=MAX_LENGTH)
    val_encodings = tokenizer(val_texts, truncation=True, padding=True, max_length=MAX_LENGTH)

    # Create datasets
    train_dataset = Dataset.from_dict(
        {
            **train_encodings,
            "labels": train_labels,
        }
    )
    val_dataset = Dataset.from_dict(
        {
            **val_encodings,
            "labels": val_labels,
        }
    )

    # Model
    model = AutoModelForSequenceClassification.from_pretrained(
        MODEL_NAME,
        num_labels=len(LABEL_NAMES),
        id2label=ID2LABEL,
        label2id=LABEL2ID,
    )

    # Training
    output_dir = OUTPUT_DIR
    training_args = TrainingArguments(
        output_dir=output_dir,
        num_train_epochs=5,
        per_device_train_batch_size=16,
        per_device_eval_batch_size=32,
        learning_rate=2e-5,
        weight_decay=0.01,
        eval_strategy="epoch",
        save_strategy="epoch",
        load_best_model_at_end=True,
        metric_for_best_model="f1_macro",
        greater_is_better=True,
        logging_steps=50,
        report_to="none",  # We log to MLflow manually
    )

    trainer = WeightedTrainer(
        model=model,
        args=training_args,
        train_dataset=train_dataset,
        eval_dataset=val_dataset,
        compute_metrics=_compute_metrics,
        class_weights=class_weights,
    )

    logger.info("Starting training...")
    trainer.train()

    # Evaluate
    eval_results = trainer.evaluate()
    logger.info("Eval results: %s", eval_results)

    # Detailed classification report
    predictions = trainer.predict(val_dataset)
    pred_labels = np.argmax(predictions.predictions, axis=-1)
    report = classification_report(
        val_labels,
        pred_labels,
        labels=list(range(len(LABEL_NAMES))),
        target_names=LABEL_NAMES,
        zero_division=0,
    )
    logger.info("Classification report:\n%s", report)

    # Same validation split, current production model
    current_results: dict[str, float] = {}
    current_report = ""
    if current:
        current_name, _, current_model = current
        current_trainer = Trainer(
            model=current_model,
            args=training_args,
            eval_dataset=val_dataset,
            compute_metrics=_compute_metrics,
        )
        current_results = current_trainer.evaluate()
        current_pred = np.argmax(current_trainer.predict(val_dataset).predictions, axis=-1)
        current_report = classification_report(
            val_labels,
            current_pred,
            labels=list(range(len(LABEL_NAMES))),
            target_names=LABEL_NAMES,
            zero_division=0,
        )
        logger.info("Current model (%s) on same split: %s", current_name, current_results)

    # Save model locally
    trainer.save_model(MODEL_DIR)
    tokenizer.save_pretrained(MODEL_DIR)
    with open(f"{MODEL_DIR}/label2id.json", "w") as f:
        json.dump(LABEL2ID, f, indent=2)

    # Quality gate: new vs current on the hand-checked gold set
    candidate_gold = score(gold_labels, predict(MODEL_DIR, gold_docs, gold_sources, gold_keywords))
    gold_report = format_report("new", candidate_gold)
    logger.info("New model on gold:\n%s", gold_report)
    gate_passed, gate_reasons = quality_gate(candidate_gold, current_gold)
    logger.info("Quality gate %s: %s", "passed" if gate_passed else "FAILED", gate_reasons)

    accuracy = eval_results.get("eval_accuracy", 0.0)
    f1_weighted = eval_results.get("eval_f1_weighted", 0.0)

    # Log to MLflow (Databricks token, not AWS, so no expiry issue here)
    mlflow_run_id = ""
    if MLFLOW_TRACKING_URI:
        try:
            import mlflow

            mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
            mlflow.set_experiment(MLFLOW_EXPERIMENT_NAME)

            with mlflow.start_run(run_name="distilbert-candidate") as run:
                mlflow_run_id = run.info.run_id
                mlflow.log_params(
                    {
                        "model_name": MODEL_NAME,
                        "max_length": MAX_LENGTH,
                        "num_epochs": 5,
                        "learning_rate": 2e-5,
                        "batch_size": 16,
                        "train_samples": len(train_texts),
                        "val_samples": len(val_texts),
                        "class_weighting": "balanced",
                        "best_model_metric": "f1_macro",
                    }
                )
                for key, value in eval_results.items():
                    if isinstance(value, (int, float)):
                        mlflow.log_metric(key.replace("eval_", ""), value)
                for key, value in current_results.items():
                    if isinstance(value, (int, float)):
                        mlflow.log_metric("current_" + key.replace("eval_", ""), value)
                for prefix, result in [("gold_", candidate_gold), ("current_gold_", current_gold)]:
                    if result:
                        mlflow.log_metrics(
                            {
                                prefix + "accuracy": result["accuracy"],
                                prefix + "f1_macro": result["f1_macro"],
                                prefix + "f1_weighted": result["f1_weighted"],
                            }
                        )
                mlflow.set_tag("quality_gate", "pass" if gate_passed else "fail")
                mlflow.log_text(gold_report, "gold_report.txt")
                mlflow.set_tag("model_type", "distilbert-finetuned")
                mlflow.set_tag("published", "false")
                mlflow.log_dict(label_dist, "label_distribution.json")
                mlflow.log_dict(weights_by_name, "class_weights.json")
                mlflow.log_text(report, "classification_report.txt")

            logger.info("Logged training run to MLflow")
        except Exception:
            logger.warning("MLflow logging failed", exc_info=True)

    with open(CANDIDATE_FILE, "w") as f:
        json.dump({"mlflow_run_id": mlflow_run_id, "quality_gate_passed": gate_passed}, f)

    # Markdown for the PR body (or the issue, if the gate failed)
    current_label = f"Current ({current[0]})" if current else "Current"
    lines = [
        f"## Quality gate: {'✅ passed' if gate_passed else '❌ failed'}",
        "",
        *[f"- {reason}" for reason in gate_reasons],
        "",
        f"Scored on the hand-checked gold set ({candidate_gold['n']} items, "
        "`evals/classifier_gold.yaml`), which neither model was trained on. "
        "The new model must be no worse on accuracy and macro F1. Class sizes in brackets: "
        "small classes move a lot with a few items.",
        "",
        format_comparison_md(candidate_gold, current_gold, current_label),
        "",
        "<details><summary>Gold report: new</summary>",
        "",
        f"```\n{gold_report}\n```",
        "</details>",
    ]
    if current and current_gold:
        lines += [
            "<details><summary>Gold report: current</summary>",
            "",
            f"```\n{format_report(current[0], current_gold)}\n```",
            "</details>",
        ]
    lines += [
        "",
        "## Agreement with silver labels (same validation split)",
        "| Metric | New | Current |",
        "|--------|-----|---------|",
    ]
    for label, key in [
        ("Accuracy", "eval_accuracy"),
        ("F1 (weighted)", "eval_f1_weighted"),
        ("F1 (macro)", "eval_f1_macro"),
    ]:
        cur = f"{current_results[key]:.4f}" if key in current_results else "n/a"
        lines.append(f"| {label} | {eval_results.get(key, 0.0):.4f} | {cur} |")
    lines += [
        f"| Training samples | {len(texts)} | |",
        "",
        "> Agreement with zero-shot / ingestion silver labels, not accuracy: the gold set above",
        "> is the real measure.",
        "> Trained with class-weighted loss, best epoch by macro F1; class weights:",
        "> " + ", ".join(f"`{name}` {w}" for name, w in weights_by_name.items()) + ".",
        "",
        "<details><summary>Per-class report: new</summary>",
        "",
        f"```\n{report}\n```",
        "</details>",
    ]
    if current_report:
        lines += [
            "<details><summary>Per-class report: current</summary>",
            "",
            f"```\n{current_report}\n```",
            "</details>",
        ]
    Path(REPORT_FILE).write_text("\n".join(lines) + "\n")

    _github_output(
        ACCURACY=f"{accuracy:.4f}",
        F1_WEIGHTED=f"{f1_weighted:.4f}",
        NUM_SAMPLES=len(texts),
        GATE="pass" if gate_passed else "fail",
    )
    logger.info(
        "Training complete: accuracy=%.4f, f1=%.4f, samples=%d", accuracy, f1_weighted, len(texts)
    )


def publish(force: bool = False) -> None:
    """Upload the trained model to S3 and point CURRENT_MODEL at it.

    Refuses a model that failed the quality gate unless ``force``.
    """
    if not os.path.exists(f"{MODEL_DIR}/config.json"):
        logger.error("No trained model at %s; run the train stage first", MODEL_DIR)
        sys.exit(1)
    candidate_file = Path(CANDIDATE_FILE)
    candidate = json.loads(candidate_file.read_text()) if candidate_file.exists() else {}
    if candidate.get("quality_gate_passed") is False:
        if not force:
            logger.error("The model failed the quality gate (see %s); not published", REPORT_FILE)
            sys.exit(1)
        logger.warning("The model failed the quality gate; publishing anyway (--force)")

    version = _next_model_version()
    s3_prefix = _upload_model_to_s3(MODEL_DIR, version)
    logger.info("Model uploaded to s3://%s/%s", S3_BUCKET, s3_prefix)

    current_model_path = Path(__file__).parent / "CURRENT_MODEL"
    current_model_path.write_text(f"s3://{S3_BUCKET}/{s3_prefix}\n")
    logger.info("Wrote %s", current_model_path)

    run_id = candidate.get("mlflow_run_id", "")
    if MLFLOW_TRACKING_URI and run_id:
        try:
            import mlflow

            mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
            client = mlflow.MlflowClient()
            client.set_tag(run_id, "mlflow.runName", f"distilbert-v{version}")
            client.set_tag(run_id, "model_version", f"v{version}")
            client.set_tag(run_id, "s3_path", f"s3://{S3_BUCKET}/{s3_prefix}")
            client.set_tag(run_id, "published", "true")
        except Exception:
            logger.warning("MLflow tagging failed", exc_info=True)

    _github_output(MODEL_VERSION=version)
    logger.info("Published v%d", version)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", nargs="?", choices=["train", "publish", "all"], default="all")
    parser.add_argument("--force", action="store_true", help="publish even if the gate failed")
    args = parser.parse_args()
    stage = args.stage
    if stage in ("train", "all"):
        train()
    if stage in ("publish", "all"):
        publish(force=args.force)
