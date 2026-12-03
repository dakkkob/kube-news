"""Evaluate RAG retrieval against evals/rag_questions.yaml.

Reports hit@k (any expected item in top-k) and MRR. Retrieval only, no LLM calls.

    python scripts/eval_rag.py               # print results
    python scripts/eval_rag.py --mlflow      # also log metrics to MLflow
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.rag.retriever import retrieve  # noqa: E402

QUESTIONS_FILE = ROOT / "evals" / "rag_questions.yaml"


def _age_days(published_at: str) -> float:
    try:
        dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    except ValueError:
        return float("inf")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return (datetime.now(UTC) - dt).days


def matches(item: dict[str, Any], expect: dict[str, Any]) -> bool:
    """True if a retrieved item satisfies every field of one matcher."""
    title = item.get("title", "").lower()
    source = item.get("source", "")
    if "title_contains" in expect and expect["title_contains"].lower() not in title:
        return False
    if "source" in expect and source != expect["source"]:
        return False
    if "source_prefix" in expect and not source.startswith(expect["source_prefix"]):
        return False
    return not (
        "max_age_days" in expect
        and _age_days(item.get("published_at", "")) > expect["max_age_days"]
    )


def first_hit_rank(results: list[dict[str, Any]], expects: list[dict[str, Any]]) -> int | None:
    for rank, item in enumerate(results, 1):
        if any(matches(item, e) for e in expects):
            return rank
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--mlflow", action="store_true", help="log metrics to MLflow")
    parser.add_argument("-v", "--verbose", action="store_true", help="show retrieved titles")
    args = parser.parse_args()

    questions = yaml.safe_load(QUESTIONS_FILE.read_text())["questions"]
    hits, rr_sum = 0, 0.0
    for q in questions:
        results = retrieve(q["q"], top_k=args.top_k)
        rank = first_hit_rank(results, q["expect"])
        hits += rank is not None
        rr_sum += 1 / rank if rank else 0.0
        print(f"{'HIT ' + str(rank) if rank else 'MISS  '}  {q['q']}")
        if args.verbose or rank is None:
            for r in results:
                print(f"           - {r['published_at'][:10]} {r['source']}: {r['title'][:70]}")

    n = len(questions)
    hit_rate, mrr = hits / n, rr_sum / n
    print(f"\nhit@{args.top_k}: {hit_rate:.2f} ({hits}/{n})   MRR: {mrr:.3f}")

    if args.mlflow:
        import mlflow

        from src.config import MLFLOW_EXPERIMENT_NAME, MLFLOW_TRACKING_URI

        mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
        mlflow.set_experiment(MLFLOW_EXPERIMENT_NAME)
        with mlflow.start_run(run_name="rag-retrieval-eval"):
            mlflow.set_tag("pipeline", "rag-eval")
            mlflow.log_param("top_k", args.top_k)
            mlflow.log_param("num_questions", n)
            mlflow.log_metric(f"hit_at_{args.top_k}", hit_rate)
            mlflow.log_metric("mrr", mrr)


if __name__ == "__main__":
    main()
