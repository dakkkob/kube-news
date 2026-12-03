"""One-off: copy MLflow run history from DagsHub to Databricks.

Copies every run of the source experiment (params, full metric history,
tags, and small JSON/text artifacts) into the destination experiment.
Original run IDs and timestamps are kept as tags/start times.

Usage (credentials via env, nothing written to disk):

    SRC_TRACKING_URI=https://dagshub.com/<user>/kube-news.mlflow \
    SRC_USERNAME=<dagshub-user> SRC_PASSWORD=<dagshub-token> \
    DATABRICKS_HOST=https://dbc-....cloud.databricks.com DATABRICKS_TOKEN=dapi... \
    DST_EXPERIMENT=/Users/<email>/kube-news-classifier \
    python scripts/migrate_mlflow_history.py [--dry-run]
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile

SRC_EXPERIMENT = os.environ.get("SRC_EXPERIMENT", "kube-news-classifier")
MIGRATED_TAG = "migrated_from_run_id"
MAX_ARTIFACT_BYTES = 5 * 1024 * 1024


def _with_src_auth(fn):  # type: ignore[no-untyped-def]
    """Run fn with DagsHub basic-auth env vars set, then remove them."""
    os.environ["MLFLOW_TRACKING_USERNAME"] = os.environ["SRC_USERNAME"]
    os.environ["MLFLOW_TRACKING_PASSWORD"] = os.environ["SRC_PASSWORD"]
    try:
        return fn()
    finally:
        os.environ.pop("MLFLOW_TRACKING_USERNAME", None)
        os.environ.pop("MLFLOW_TRACKING_PASSWORD", None)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="List runs, copy nothing")
    args = parser.parse_args()

    from mlflow.entities import Metric, Param, RunTag
    from mlflow.tracking import MlflowClient

    src = MlflowClient(tracking_uri=os.environ["SRC_TRACKING_URI"])
    dst = MlflowClient(tracking_uri="databricks")
    dst_exp_name = os.environ["DST_EXPERIMENT"]

    def fetch_runs():  # type: ignore[no-untyped-def]
        exp = src.get_experiment_by_name(SRC_EXPERIMENT)
        if exp is None:
            sys.exit(f"Source experiment {SRC_EXPERIMENT!r} not found")
        return src.search_runs(
            [exp.experiment_id], max_results=50000, order_by=["attributes.start_time ASC"]
        )

    runs = _with_src_auth(fetch_runs)
    print(f"Found {len(runs)} runs in {SRC_EXPERIMENT!r}")
    if args.dry_run:
        for r in runs:
            print(f"  {r.info.run_id}  {r.info.run_name}  metrics={len(r.data.metrics)}")
        return 0

    dst_exp = dst.get_experiment_by_name(dst_exp_name)
    dst_exp_id = dst_exp.experiment_id if dst_exp else dst.create_experiment(dst_exp_name)

    # Idempotency: skip runs that were already copied
    done = {
        r.data.tags.get(MIGRATED_TAG)
        for r in dst.search_runs([dst_exp_id], max_results=50000)
        if MIGRATED_TAG in r.data.tags
    }

    copied = 0
    for r in runs:
        if r.info.run_id in done:
            continue

        # Full metric history (not just last value)
        def fetch_history(r=r):  # type: ignore[no-untyped-def]
            return [m for key in r.data.metrics for m in src.get_metric_history(r.info.run_id, key)]

        metrics = _with_src_auth(fetch_history)

        tags = {k: v for k, v in r.data.tags.items() if not k.startswith("mlflow.")}
        tags[MIGRATED_TAG] = r.info.run_id
        new = dst.create_run(
            dst_exp_id, start_time=r.info.start_time, tags=tags, run_name=r.info.run_name
        )
        rid = new.info.run_id

        params = [Param(k, v) for k, v in r.data.params.items()]
        metric_objs = [Metric(m.key, m.value, m.timestamp, m.step) for m in metrics]
        for i in range(0, max(len(metric_objs), 1), 1000):
            dst.log_batch(
                rid,
                metrics=metric_objs[i : i + 1000],
                params=params if i == 0 else [],
                tags=[RunTag(k, v) for k, v in tags.items()] if i == 0 else [],
            )

        # Small top-level artifacts (e.g. label_distribution.json) — nice-to-have
        with tempfile.TemporaryDirectory() as tmp:

            def download(r=r, tmp=tmp) -> list[str]:  # type: ignore[no-untyped-def]
                return [
                    src.download_artifacts(r.info.run_id, a.path, tmp)
                    for a in src.list_artifacts(r.info.run_id)
                    if not a.is_dir and (a.file_size or 0) <= MAX_ARTIFACT_BYTES
                ]

            try:
                for local_path in _with_src_auth(download):
                    dst.log_artifact(rid, local_path)
            except Exception as exc:
                print(f"  warn: artifacts for {r.info.run_id} skipped: {exc}")

        dst.set_terminated(rid, status=r.info.status, end_time=r.info.end_time)
        copied += 1
        print(f"  copied {r.info.run_name or r.info.run_id} → {rid}")

    print(f"Done: {copied} copied, {len(done)} already present")
    return 0


if __name__ == "__main__":
    sys.exit(main())
