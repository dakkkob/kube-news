"""One-off: set `is_deprecation` on stored items matched by the deprecation keyword rule.

The process flow now flags new items by keyword (``src/processing/deprecation_rule.py``)
as well as by the classifier's label. This applies the rule to items processed before.
It only adds flags: items flagged because of their ``deprecation`` label stay flagged.

    python scripts/backfill_deprecation_keywords.py [--dry-run]
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from boto3.dynamodb.conditions import Attr  # noqa: E402

from src.processing.deprecation_rule import matches_deprecation_keywords  # noqa: E402
from src.storage.dynamodb_client import _get_table, _paginated_scan  # noqa: E402
from src.storage.s3_client import get_item  # noqa: E402


def _matches(db_item: dict) -> bool:
    item = dict(db_item)
    if db_item.get("s3_key"):
        with contextlib.suppress(Exception):
            item = {**db_item, **get_item(db_item["s3_key"])}
    return matches_deprecation_keywords(item)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    candidates = _paginated_scan(Attr("is_deprecation").ne("true"), limit=100_000)
    with ThreadPoolExecutor(max_workers=16) as pool:
        flags = list(pool.map(_matches, candidates))
    to_flag = [item for item, flag in zip(candidates, flags, strict=True) if flag]

    print(f"{len(candidates)} items not flagged; {len(to_flag)} match the keyword rule:")
    for item in sorted(to_flag, key=lambda i: i.get("published_at", ""), reverse=True):
        print(
            f"  {item.get('published_at', '')[:10]}  {item.get('source', ''):<35} "
            f"{item.get('label', '') or '-':<9} {item.get('title', '')[:80]}"
        )
    if args.dry_run:
        print("Dry run: nothing written")
        return

    table = _get_table()
    for item in to_flag:
        table.update_item(
            Key={"item_id": item["item_id"]},
            UpdateExpression="SET is_deprecation = :t",
            ExpressionAttributeValues={":t": "true"},
        )
    print(f"Flagged {len(to_flag)} items")


if __name__ == "__main__":
    main()
