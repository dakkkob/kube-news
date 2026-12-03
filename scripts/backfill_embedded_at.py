"""One-off: set `embedded_at` on DynamoDB items that are already in Qdrant.

process-and-embed now selects items missing `embedded_at`. Without this backfill every
existing item would be re-embedded once (harmless but slow). Items NOT in Qdrant are
left alone so the next flow run embeds them.

    python scripts/backfill_embedded_at.py [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from boto3.dynamodb.conditions import Attr  # noqa: E402

from src.config import QDRANT_COLLECTION  # noqa: E402
from src.storage.dynamodb_client import _get_table, _paginated_scan  # noqa: E402
from src.storage.qdrant_client import _get_client  # noqa: E402


def _qdrant_item_ids() -> set[str]:
    client = _get_client()
    ids: set[str] = set()
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=QDRANT_COLLECTION,
            limit=512,
            offset=offset,
            with_payload=["item_id"],
            with_vectors=False,
        )
        ids |= {p.payload["item_id"] for p in points if p.payload}
        if offset is None:
            return ids


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    in_qdrant = _qdrant_item_ids()
    pending = _paginated_scan(Attr("embedded_at").not_exists(), limit=100_000)
    to_mark = [i for i in pending if i["item_id"] in in_qdrant]
    print(
        f"{len(pending)} items without embedded_at: {len(to_mark)} already in Qdrant, "
        f"{len(pending) - len(to_mark)} left for the next process-and-embed run"
    )
    if args.dry_run:
        return

    table = _get_table()
    now = datetime.now(UTC).isoformat()
    for n, item in enumerate(to_mark, 1):
        table.update_item(
            Key={"item_id": item["item_id"]},
            UpdateExpression="SET embedded_at = :ts",
            ExpressionAttributeValues={":ts": now},
        )
        if n % 250 == 0:
            print(f"  marked {n}/{len(to_mark)}")
    print(f"Marked {len(to_mark)} items")


if __name__ == "__main__":
    main()
