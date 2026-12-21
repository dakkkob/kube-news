"""Weekly drift detection flow.

Runs after process-and-embed to check whether the classifier or embedding
distribution has shifted. Confidence drift triggers the GitHub Actions retraining
workflow via repository_dispatch; embedding drift is only recorded (see RETRAIN_TRIGGERS).
"""

import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from prefect import flow, task  # noqa: E402

from src.config import GITHUB_REPO, GITHUB_TOKEN  # noqa: E402
from src.mlops.drift_detector import DriftResult, run_all_checks  # noqa: E402

# Drift checks that start a retrain. Embedding drift (PSI) is recorded and shown on the
# dashboard but doesn't retrain: the embedding model never changes in a retrain, so its PSI
# stays put and would dispatch a retrain at every run. It sat at 0.21 (threshold 0.2) on
# 2026-12-18 and 2026-12-21, from the news mix shifting, and each time asked for a retrain on
# the same training data as the live model.
RETRAIN_TRIGGERS = {"confidence"}


@task(retries=1, retry_delay_seconds=30, log_prints=True)
def detect_drift() -> list[DriftResult]:
    """Run all drift checks."""
    results = run_all_checks()
    for r in results:
        status = "DRIFTED" if r.is_drifted else "OK"
        print(
            f"  [{r.check_type}] {status} — current={r.current_value:.4f}, "
            f"baseline={r.baseline_value:.4f}"
        )
    return results


@task(retries=1, retry_delay_seconds=30, log_prints=True)
def trigger_retraining(drift_results: list[DriftResult]) -> bool:
    """If a check in RETRAIN_TRIGGERS shows drift, send repository_dispatch to GitHub."""
    recorded_only = [
        r.check_type for r in drift_results if r.is_drifted and r.check_type not in RETRAIN_TRIGGERS
    ]
    if recorded_only:
        print(f"Drift in {recorded_only}: recorded, doesn't trigger retraining.")
    drifted = [r for r in drift_results if r.is_drifted and r.check_type in RETRAIN_TRIGGERS]
    if not drifted:
        print("No confidence drift — skipping retraining trigger.")
        return False

    if not GITHUB_TOKEN:
        print("GITHUB_TOKEN not set — cannot trigger retraining.")
        return False

    print(
        f"Drift detected in {len(drifted)} check(s): "
        f"{[r.check_type for r in drifted]}. Triggering retraining."
    )

    response = httpx.post(
        f"https://api.github.com/repos/{GITHUB_REPO}/dispatches",
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
        },
        json={
            "event_type": "drift-detected",
            "client_payload": {
                "checks": [asdict(r) for r in drifted],
            },
        },
        timeout=30,
    )
    response.raise_for_status()
    print("Retraining workflow triggered successfully.")
    return True


@flow(name="drift-check", log_prints=True)
def drift_check() -> dict[str, bool]:
    """Run drift detection and optionally trigger retraining."""
    results = detect_drift()
    triggered = trigger_retraining(results)
    return {"triggered": triggered}


if __name__ == "__main__":
    drift_check()
