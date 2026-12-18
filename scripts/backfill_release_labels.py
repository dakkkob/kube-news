"""One-off: apply the source-type label rule to stored labels of GitHub releases.

The rule (src/processing/label_policy.py) now runs on every new classification: a GitHub
release is ``security`` or ``release``. This rewrites stored classifier labels (zero-shot
and fine-tuned) of GitHub releases that are anything else (mostly ``feature``) to
``release``, in DynamoDB and the Qdrant payload. Hand-checked and ingestion labels are
left alone. ``label_source`` is written explicitly (older items only had it inferred), and
the confidence is kept as is.

Training applies the same rule when it reads labels, so this only changes what the app
shows (and makes the stored labels match).

    python scripts/backfill_release_labels.py [--dry-run]
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from boto3.dynamodb.conditions import Attr  # noqa: E402

from src.config import QDRANT_COLLECTION  # noqa: E402
from src.mlops.label_source import FIXED_SOURCES, label_source  # noqa: E402
from src.processing.label_policy import GITHUB_RELEASE, policy_label  # noqa: E402
from src.storage.dynamodb_client import _get_table, _paginated_scan  # noqa: E402
from src.storage.qdrant_client import _get_client  # noqa: E402


def _point_id(item_id: str) -> int:
    """Qdrant point ID (must match qdrant_client.upsert_items)."""
    return int(hashlib.sha256(item_id.encode()).hexdigest()[:16], 16)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    releases = _paginated_scan(Attr("source_type").eq(GITHUB_RELEASE), limit=100_000)
    to_fix = [
        i
        for i in releases
        if i.get("label")
        and label_source(i) not in FIXED_SOURCES
        and policy_label(i["label"], GITHUB_RELEASE) != i["label"]
    ]
    print(f"{len(releases)} GitHub releases; {len(to_fix)} labels to change to `release`:")
    by_change = Counter((label_source(i), i["label"]) for i in to_fix)
    for (source, label), n in by_change.most_common():
        print(f"  {source:<16} {label:<12} -> release: {n}")
    print("Examples:")
    for i in sorted(to_fix, key=lambda i: i.get("published_at", ""), reverse=True)[:15]:
        print(f"  {i.get('label'):<12} {i.get('source', '')[:35]:<35} {i.get('title', '')[:50]}")
    if args.dry_run:
        print("Dry run: nothing written")
        return

    table = _get_table()
    qdrant = _get_client()
    for item in to_fix:
        table.update_item(
            Key={"item_id": item["item_id"]},
            UpdateExpression="SET #lbl = :label, label_source = :src, is_security = :sec",
            ExpressionAttributeNames={"#lbl": "label"},
            ExpressionAttributeValues={
                ":label": "release",
                ":src": label_source(item),
                ":sec": "false",
            },
        )
        with contextlib.suppress(Exception):  # point may not be in Qdrant yet
            qdrant.set_payload(
                collection_name=QDRANT_COLLECTION,
                payload={"label": "release"},
                points=[_point_id(item["item_id"])],
            )
    print(f"Changed {len(to_fix)} labels to `release`")


if __name__ == "__main__":
    main()
