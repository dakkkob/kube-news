"""Relabel training items with gpt-4o-mini (src/processing/llm_labeller.py).

For RSS items by default: their zero-shot labels call nearly every article ``feature``.
Writes ``label`` (``label_source = gpt-4o-mini``, no confidence) to DynamoDB and the Qdrant
payload. ``is_security`` follows the label; ``is_deprecation`` (keyword rule) is left alone.
Hand-checked, ingestion and existing LLM labels are skipped.

Every answer is appended to the --results JSONL and reused on the next run: an interrupted
run resumes, and a dry run followed by the real run calls the API once.

    python scripts/llm_relabel.py --results rss.jsonl --dry-run
    python scripts/llm_relabel.py --results rss.jsonl            # write
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from boto3.dynamodb.conditions import Attr  # noqa: E402

from src.config import QDRANT_COLLECTION  # noqa: E402
from src.mlops.label_source import FIXED_SOURCES, LLM, label_source  # noqa: E402
from src.processing.llm_labeller import llm_label  # noqa: E402
from src.processing.text_cleaner import build_document  # noqa: E402
from src.storage.dynamodb_client import _get_table, _paginated_scan  # noqa: E402
from src.storage.s3_client import get_item  # noqa: E402


def _point_id(item_id: str) -> int:
    """Qdrant point ID (must match qdrant_client.upsert_items)."""
    return int(hashlib.sha256(item_id.encode()).hexdigest()[:16], 16)


def _document(db_item: dict) -> str:
    item = dict(db_item)
    if db_item.get("s3_key"):
        with contextlib.suppress(Exception):
            item = {**db_item, **get_item(db_item["s3_key"])}
    return build_document(item)


def _load(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    rows = (json.loads(line) for line in path.read_text().splitlines() if line.strip())
    return {row["item_id"]: row for row in rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source-type", default="rss")
    parser.add_argument("--results", type=Path, required=True, help="JSONL of LLM answers")
    parser.add_argument("--dry-run", action="store_true", help="label and summarise, no writes")
    args = parser.parse_args()

    items = _paginated_scan(Attr("source_type").eq(args.source_type), limit=100_000)
    items = [i for i in items if i.get("label") and label_source(i) not in FIXED_SOURCES]
    saved = _load(args.results)
    todo = [i for i in items if i["item_id"] not in saved]
    print(f"{len(items)} {args.source_type} items to relabel ({len(items) - len(todo)} saved)")

    if todo:
        from openai import OpenAI

        client = OpenAI()

        def work(db_item: dict) -> dict:
            label, tokens = llm_label(client, _document(db_item) or db_item.get("title", ""))
            return {"item_id": db_item["item_id"], "label": label, "tokens": tokens}

        with args.results.open("a") as out, ThreadPoolExecutor(max_workers=4) as pool:
            for row in pool.map(work, todo):
                saved[row["item_id"]] = row
                out.write(json.dumps(row) + "\n")

    tokens = sum(saved[i["item_id"]]["tokens"] for i in items)
    print(f"Tokens: {tokens:,} (~${tokens * 0.15 / 1e6:.2f} at $0.15/M input)")
    print("New labels:", dict(Counter(saved[i["item_id"]]["label"] for i in items).most_common()))
    changes = Counter((i["label"], saved[i["item_id"]]["label"]) for i in items)
    print("Changes (old -> new):")
    for (old, new), n in changes.most_common():
        print(f"  {old:<12} -> {new:<12} {n}{'' if old != new else '  (same)'}")
    print("Random examples of changes:")
    changed = [i for i in items if i["label"] != saved[i["item_id"]]["label"]]
    for i in random.Random(0).sample(changed, min(20, len(changed))):
        new = saved[i["item_id"]]["label"]
        print(f"  {i['label']:<11} -> {new:<11} {i.get('source', '')[:24]:<24} {i['title'][:60]}")
    if args.dry_run:
        print("Dry run: nothing written")
        return

    table = _get_table()
    from src.storage.qdrant_client import _get_client

    qdrant = _get_client()
    for item in items:
        label = saved[item["item_id"]]["label"]
        table.update_item(
            Key={"item_id": item["item_id"]},
            UpdateExpression="SET #lbl = :label, confidence = :conf, label_source = :src, "
            "is_security = :sec",
            ExpressionAttributeNames={"#lbl": "label"},
            ExpressionAttributeValues={
                ":label": label,
                ":conf": "",
                ":src": LLM,
                ":sec": str(label == "security").lower(),
            },
        )
        with contextlib.suppress(Exception):  # point may not be in Qdrant yet
            qdrant.set_payload(
                collection_name=QDRANT_COLLECTION,
                payload={"label": label},
                points=[_point_id(item["item_id"])],
            )
    print(f"Wrote {len(items)} labels (label_source = {LLM})")


if __name__ == "__main__":
    main()
