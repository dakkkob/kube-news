"""Prefect flow: Run all ingestion flows sequentially.

Consolidates the 4 ingestion flows into a single deployment to stay within
Prefect Cloud free-tier limits (5 deployments max).
"""

from __future__ import annotations

import logging

from prefect import flow

from flows.ingest_cves import ingest_k8s_cves
from flows.ingest_eol import ingest_endoflife
from flows.ingest_github import ingest_github_releases
from flows.ingest_rss import ingest_rss_feeds

logger = logging.getLogger(__name__)


@flow(name="ingest-all", log_prints=True)
def ingest_all() -> dict:
    """Run all ingestion sources sequentially.

    Each source is isolated: a failure in one (e.g. GitHub) must not prevent the
    others (RSS, CVEs, EOL) from running.
    """
    results = {}

    sources = [
        ("github", ingest_github_releases),
        ("rss", ingest_rss_feeds),
        ("cves", ingest_k8s_cves),
        ("eol", ingest_endoflife),
    ]

    for name, run_source in sources:
        logger.info("Starting %s ingestion...", name)
        try:
            results[name] = run_source()
        except Exception as exc:
            logger.error("%s ingestion failed: %s", name, exc)
            print(f"{name} ingestion FAILED — {exc}")
            results[name] = {"error": str(exc)}

    logger.info("All ingestion complete: %s", results)
    return results
