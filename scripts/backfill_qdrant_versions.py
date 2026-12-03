"""One-off: add the `versions` payload field (parsed from the title) to existing Qdrant points.

New points get it on upsert; this backfills points embedded before that change.
Idempotent, safe to re-run.

    python scripts/backfill_qdrant_versions.py [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import QDRANT_COLLECTION  # noqa: E402
from src.processing.text_cleaner import extract_versions  # noqa: E402
from src.storage.qdrant_client import _get_client, ensure_indexes  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    client = _get_client()
    if not args.dry_run:
        ensure_indexes()

    offset = None
    scanned = updated = 0
    while True:
        points, offset = client.scroll(
            collection_name=QDRANT_COLLECTION,
            limit=256,
            offset=offset,
            with_payload=["title", "versions"],
            with_vectors=False,
        )
        for p in points:
            scanned += 1
            payload = p.payload or {}
            versions = extract_versions(payload.get("title", ""))
            if payload.get("versions") == versions:
                continue
            updated += 1
            if not args.dry_run:
                client.set_payload(
                    collection_name=QDRANT_COLLECTION,
                    payload={"versions": versions},
                    points=[p.id],
                )
        if offset is None:
            break

    action = "would update" if args.dry_run else "updated"
    print(f"Scanned {scanned} points, {action} {updated}")


if __name__ == "__main__":
    main()
