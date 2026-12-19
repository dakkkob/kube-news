"""Reclassify items using local zero-shot BART-MNLI.

Downloads the model once, then classifies DynamoDB items locally (no HF API
calls). Updates both DynamoDB labels (with ``label_source = zero-shot``) and
Qdrant payloads. Items labelled at ingestion (CVEs, EOL cycles) or by hand are kept as is.

BART-large on CPU is slow (several seconds per item), so with ``--results`` every
classification is appended to a JSONL file and reused on the next run: an
interrupted run resumes, and a dry run followed by the real run classifies once.

Usage on EC2:
    source .venv/bin/activate
    export $(grep -v '^#' .env | xargs)
    python scripts/reclassify_all.py                            # every item
    python scripts/reclassify_all.py --fetched-since 2026-03-31 --results relabel.jsonl --dry-run
    python scripts/reclassify_all.py --fetched-since 2026-03-31 --results relabel.jsonl  # apply
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

# Ensure project root is on sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.mlops.label_source import FIXED_SOURCES, ZERO_SHOT, label_source  # noqa: E402
from src.processing.deprecation_rule import is_deprecation  # noqa: E402
from src.processing.label_policy import apply_label_policy, deprecation_label  # noqa: E402
from src.processing.text_cleaner import build_document  # noqa: E402
from src.storage.dynamodb_client import (  # noqa: E402
    _get_table,
    update_processing_results,
)
from src.storage.s3_client import get_item  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# Same labels as the zero-shot classifier
CANDIDATE_LABELS = ["deprecation", "security", "feature", "release", "blog", "end of life"]
LABEL_MAP = {"end of life": "eol"}  # Normalize
THRESHOLD = 0.3


def _qdrant_point_id(item_id: str) -> int:
    """Deterministic Qdrant point ID (must match qdrant_client.py)."""
    return int(hashlib.sha256(item_id.encode()).hexdigest()[:16], 16)


def _scan_all_items() -> list[dict]:
    """Scan entire DynamoDB table."""
    table = _get_table()
    items: list[dict] = []
    scan_kwargs: dict = {}
    while True:
        response = table.scan(**scan_kwargs)
        items.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            break
        scan_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    return items


def _load_results(path: Path | None) -> dict[str, dict[str, Any]]:
    """Classifications saved by earlier runs, by item_id."""
    if not path or not path.exists():
        return {}
    results = {}
    for line in path.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            results[row["item_id"]] = row
    return results


def _full_item(db_item: dict) -> dict:
    """The item with its S3 body if available, else DynamoDB metadata only."""
    s3_key = db_item.get("s3_key", "")
    if s3_key:
        with contextlib.suppress(Exception):
            return {**db_item, **get_item(s3_key)}
    return dict(db_item)


def _document(db_item: dict) -> str:
    """Full text of an item (S3 body if available, else DynamoDB metadata)."""
    return build_document(_full_item(db_item))


def _with_documents(db_items: list[dict]) -> Iterator[tuple[dict, str]]:
    """Yield (item, document), fetching S3 bodies in the background."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        yield from zip(db_items, pool.map(_document, db_items), strict=True)


def _classify(classifier: Any, text: str, source_type: str | None) -> tuple[str, float]:
    result = classifier(text[:1500], CANDIDATE_LABELS, multi_label=False)
    scores = {
        LABEL_MAP.get(lab, lab): float(s)
        for lab, s in zip(result["labels"], result["scores"], strict=True)
    }
    top_label = LABEL_MAP.get(result["labels"][0], result["labels"][0])
    top_score = float(result["scores"][0])
    if top_score < THRESHOLD:
        top_label = "unknown"
    return apply_label_policy(top_label, top_score, scores, source_type)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--fetched-since",
        default="",
        help="only items with fetched_at >= this ISO date (e.g. 2026-03-31)",
    )
    parser.add_argument(
        "--results",
        type=Path,
        default=None,
        help="JSONL file to save classifications to and reuse them from (resumable)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="classify and log, but write nothing"
    )
    args = parser.parse_args()

    # 1. Select items
    db_items = _scan_all_items()
    logger.info("Found %d items in DynamoDB", len(db_items))
    if args.fetched_since:
        db_items = [i for i in db_items if i.get("fetched_at", "") >= args.fetched_since]
    db_items = [i for i in db_items if not i.get("label") or label_source(i) not in FIXED_SOURCES]

    saved = _load_results(args.results)
    to_classify = [i for i in db_items if i["item_id"] not in saved]
    logger.info(
        "%d items to reclassify (%d already in %s)",
        len(db_items),
        len(db_items) - len(to_classify),
        args.results,
    )

    # 2. Classify the rest (slow), appending each result to the results file
    if to_classify:
        from transformers import pipeline

        logger.info("Loading BART-MNLI model (first run downloads ~1.6GB)...")
        # batch_size: the candidate labels' hypotheses go through the model together
        classifier = pipeline(
            "zero-shot-classification",
            model="facebook/bart-large-mnli",
            device=-1,  # CPU
            batch_size=len(CANDIDATE_LABELS),
        )
        logger.info("Model loaded.")

        out = args.results.open("a") if args.results else None
        start = time.time()
        try:
            for n, (db_item, text) in enumerate(_with_documents(to_classify), start=1):
                if text.strip():
                    label, score = _classify(classifier, text, db_item.get("source_type"))
                    row = {"item_id": db_item["item_id"], "label": label, "confidence": score}
                else:
                    row = {"item_id": db_item["item_id"], "label": None, "confidence": None}
                saved[row["item_id"]] = row
                if out:
                    out.write(json.dumps(row) + "\n")
                    out.flush()
                if n % 25 == 0:
                    rate = n / (time.time() - start)
                    logger.info(
                        "Progress: %d/%d (%.2f items/sec, ~%.0f min left)",
                        n,
                        len(to_classify),
                        rate,
                        (len(to_classify) - n) / rate / 60,
                    )
        finally:
            if out:
                out.close()

    # 3. Summarise
    changes: dict[tuple[str, str], int] = {}
    new_dist: dict[str, int] = {}
    for db_item in db_items:
        new = saved[db_item["item_id"]]["label"] or "(skipped, empty text)"
        key = (db_item.get("label", "") or "-", new)
        changes[key] = changes.get(key, 0) + 1
        new_dist[new] = new_dist.get(new, 0) + 1
    logger.info("Label changes (old -> new):")
    for (old, new), count in sorted(changes.items(), key=lambda x: -x[1]):
        logger.info("  %s -> %s: %d", old, new, count)
    logger.info("New labels: %s", dict(sorted(new_dist.items(), key=lambda x: -x[1])))

    if args.dry_run:
        logger.info("Dry run: nothing written")
        return

    # 4. Write DynamoDB + Qdrant
    qdrant_client = None
    try:
        from src.config import QDRANT_COLLECTION
        from src.storage.qdrant_client import _get_client

        qdrant_client = _get_client()
        logger.info("Connected to Qdrant — will update payloads too")
    except Exception:
        logger.warning("Qdrant not available — will only update DynamoDB")

    # The deprecation keyword rule reads the body, which the saved results don't keep
    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = [i["item_id"] for i in db_items]
        full_items = dict(zip(ids, pool.map(_full_item, db_items), strict=True))

    written = 0
    for db_item in db_items:
        row = saved[db_item["item_id"]]
        if row["label"] is None:
            continue
        is_dep = is_deprecation(full_items[row["item_id"]])
        label = deprecation_label(row["label"], is_dep)
        update_processing_results(
            item_id=row["item_id"],
            label=label,
            confidence=row["confidence"],
            is_deprecation=is_dep,
            is_security=label == "security",
            label_source=ZERO_SHOT,
        )
        if qdrant_client:
            with contextlib.suppress(Exception):  # point may not exist in Qdrant yet
                qdrant_client.set_payload(
                    collection_name=QDRANT_COLLECTION,
                    payload={"label": label},
                    points=[_qdrant_point_id(row["item_id"])],
                )
        written += 1
    logger.info("Wrote %d labels to DynamoDB", written)


if __name__ == "__main__":
    main()
