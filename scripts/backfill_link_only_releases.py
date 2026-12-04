"""One-off: enrich already-ingested link-only GitHub releases with their release notes.

Ingestion now follows "[Release Notes](...)" links for new releases whose body is only
links (e.g. Istio). This applies the same to items ingested before that change: the S3
body is rewritten in place, and the DynamoDB label / embedded_at are cleared so the next
process-and-embed run re-classifies and re-embeds them (Qdrant point ids are
deterministic, so the old vectors are overwritten).

    python scripts/backfill_link_only_releases.py [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from boto3.dynamodb.conditions import Attr  # noqa: E402

from src.config import S3_BUCKET  # noqa: E402
from src.ingestion.github_client import enrich_link_only_body, find_release_notes_url  # noqa: E402
from src.storage.dynamodb_client import _get_table, _paginated_scan  # noqa: E402
from src.storage.s3_client import _get_client, get_item  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    releases = _paginated_scan(Attr("source_type").eq("github_release"), limit=100_000)
    print(f"Scanning {len(releases)} GitHub releases for link-only bodies")

    table = _get_table()
    s3 = _get_client()
    enriched = failed = 0
    for db_item in releases:
        s3_key = db_item.get("s3_key")
        if not s3_key:
            continue
        item = get_item(s3_key)
        if item.get("body_source_url"):
            continue  # already enriched
        url = find_release_notes_url(item.get("body"))
        if not url:
            continue
        print(f"  {item.get('source')} {item.get('tag')}: {url}")
        if args.dry_run:
            enriched += 1
            continue
        if not enrich_link_only_body(item):
            failed += 1
            print("    fetch failed, left unchanged")
            continue

        s3.put_object(
            Bucket=S3_BUCKET,
            Key=s3_key,
            Body=json.dumps(item, ensure_ascii=False, default=str),
            ContentType="application/json",
        )
        table.update_item(
            Key={"item_id": db_item["item_id"]},
            UpdateExpression="SET #lbl = :empty REMOVE embedded_at, confidence",
            ExpressionAttributeNames={"#lbl": "label"},
            ExpressionAttributeValues={":empty": ""},
        )
        enriched += 1

    verb = "Would enrich" if args.dry_run else "Enriched"
    print(f"{verb} {enriched} releases ({failed} fetch failures)")
    if enriched and not args.dry_run:
        print("Run process-and-embed to re-classify and re-embed them.")


if __name__ == "__main__":
    main()
