"""Write the hand-checked labels of evals/classifier_gold.yaml to DynamoDB and Qdrant.

Each item gets ``label_source = manual`` and an empty confidence (not a model prediction,
like ingestion labels). ``is_deprecation`` is recomputed with the keyword rule
(``src/processing/deprecation_rule.py``), so an item relabelled away from ``deprecation``
stays on the alerts page if its title / blog opening names a deprecation. Idempotent.

    python scripts/apply_gold_labels.py [--dry-run]
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import QDRANT_COLLECTION  # noqa: E402
from src.mlops.label_source import MANUAL  # noqa: E402
from src.processing.deprecation_rule import is_deprecation  # noqa: E402
from src.storage.dynamodb_client import _get_table  # noqa: E402
from src.storage.qdrant_client import _get_client  # noqa: E402
from src.storage.s3_client import get_item  # noqa: E402

GOLD_FILE = Path(__file__).resolve().parent.parent / "evals" / "classifier_gold.yaml"


def _point_id(item_id: str) -> int:
    """Qdrant point ID (must match qdrant_client.upsert_items)."""
    return int(hashlib.sha256(item_id.encode()).hexdigest()[:16], 16)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    gold = yaml.safe_load(GOLD_FILE.read_text())["items"]
    table = _get_table()
    qdrant = None if args.dry_run else _get_client()

    for entry in gold:
        db_item = table.get_item(Key={"item_id": entry["item_id"]}).get("Item")
        if not db_item:
            print(f"  MISSING  {entry['item_id'][:12]}  {entry['title']}")
            continue
        full_item = dict(db_item)
        if db_item.get("s3_key"):
            with contextlib.suppress(Exception):
                full_item = {**db_item, **get_item(db_item["s3_key"])}

        label = entry["label"]
        dep = is_deprecation(full_item, manual_label=label)
        print(
            f"  {db_item.get('label', '') or '-':<11} -> {label:<11} "
            f"is_deprecation {db_item.get('is_deprecation')} -> {str(dep).lower():<5}  "
            f"{entry['title'][:60]}"
        )
        if args.dry_run:
            continue

        table.update_item(
            Key={"item_id": entry["item_id"]},
            UpdateExpression=(
                "SET #lbl = :label, confidence = :conf, label_source = :src, "
                "is_deprecation = :dep, is_security = :sec"
            ),
            ExpressionAttributeNames={"#lbl": "label"},
            ExpressionAttributeValues={
                ":label": label,
                ":conf": "",
                ":src": MANUAL,
                ":dep": str(dep).lower(),
                ":sec": str(label == "security").lower(),
            },
        )
        with contextlib.suppress(Exception):  # point may not be in Qdrant yet
            qdrant.set_payload(
                collection_name=QDRANT_COLLECTION,
                payload={"label": label},
                points=[_point_id(entry["item_id"])],
            )

    print(f"{'Dry run: would write' if args.dry_run else 'Wrote'} {len(gold)} labels")


if __name__ == "__main__":
    main()
