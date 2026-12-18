"""MLOps Dashboard — Drift monitoring and model health."""

import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import streamlit as st  # noqa: E402

from src.config import configured_sources  # noqa: E402
from src.mlops.drift_detector import MIN_BASELINE_SAMPLES  # noqa: E402
from src.mlops.label_source import model_label_source  # noqa: E402
from src.processing.model_loader import current_model_version  # noqa: E402
from src.storage.dynamodb_client import (  # noqa: E402
    get_drift_baseline,
    latest_published_at,
    query_classified_items,
    query_drift_metrics,
)
from src.version import deployed_commit  # noqa: E402

QUIET_AFTER_DAYS = 60

st.set_page_config(page_title="MLOps Dashboard | kube-news", page_icon="\U0001f4ca", layout="wide")

st.title("\U0001f4ca MLOps Dashboard")
st.caption("Drift monitoring, model health, and label distribution.")

# ---------------------------------------------------------------------------
# Current model info
# ---------------------------------------------------------------------------

st.markdown("### Current Model")

current_model_file = (
    Path(__file__).resolve().parent.parent.parent / "models" / "classifier" / "CURRENT_MODEL"
)
if current_model_file.exists():
    model_uri = current_model_file.read_text().strip()
    st.success(f"Active model: `{model_uri}`")
else:
    st.info("No fine-tuned model deployed yet. Using zero-shot BART-MNLI classifier.")

st.markdown("---")

# ---------------------------------------------------------------------------
# Confidence drift
# ---------------------------------------------------------------------------

st.markdown("### Confidence Drift")

# The baseline belongs to one model: a new model's first predictions become its baseline
try:
    version = current_model_version()
    conf_baseline = get_drift_baseline("confidence")
    if (
        version
        and conf_baseline
        and conf_baseline.get("label_source") == model_label_source(version)
    ):
        st.caption(
            f"Only {version}'s own predictions are counted. Baseline "
            f"{float(conf_baseline['mean_confidence']):.3f}: the mean of its first "
            f"{conf_baseline.get('sample_count', '?')} predictions."
        )
    elif version:
        st.info(
            f"Collecting a confidence baseline for {version}: the mean of its first "
            f"{MIN_BASELINE_SAMPLES} predictions. No drift verdict until then; the chart "
            "below is from earlier models."
        )
except Exception as e:
    st.warning(f"Failed to load the confidence baseline: {e}")

with st.spinner("Loading confidence metrics..."):
    try:
        conf_metrics = query_drift_metrics("confidence", limit=30)
        if not conf_metrics:
            st.info("No confidence drift data yet. Drift checks run after each processing cycle.")
        else:
            chart_data = []
            for m in reversed(conf_metrics):
                chart_data.append(
                    {
                        "timestamp": m.get("timestamp", "")[:16],
                        "Current Avg": float(m.get("current_value", 0)),
                        "Baseline": float(m.get("baseline_value", 0)),
                    }
                )

            st.line_chart(
                data=chart_data,
                x="timestamp",
                y=["Current Avg", "Baseline"],
                width="stretch",
            )

            # Show latest status
            latest = conf_metrics[0]
            is_drifted = latest.get("is_drifted", "false") == "true"
            delta = float(latest.get("delta", 0))
            if is_drifted:
                st.error(f"Drift detected! Confidence dropped by {delta:.4f}")
            else:
                st.success(f"No drift. Delta: {delta:.4f}")
    except Exception as e:
        st.warning(f"Failed to load confidence metrics: {e}")

st.markdown("---")

# ---------------------------------------------------------------------------
# Embedding drift (PSI)
# ---------------------------------------------------------------------------

st.markdown("### Embedding Drift (PSI)")

with st.spinner("Loading PSI metrics..."):
    try:
        psi_metrics = query_drift_metrics("embedding_psi", limit=30)
        if not psi_metrics:
            st.info("No embedding drift data yet.")
        else:
            chart_data = []
            for m in reversed(psi_metrics):
                chart_data.append(
                    {
                        "timestamp": m.get("timestamp", "")[:16],
                        "PSI": float(m.get("current_value", 0)),
                        "Threshold": 0.2,
                    }
                )

            st.line_chart(
                data=chart_data,
                x="timestamp",
                y=["PSI", "Threshold"],
                width="stretch",
            )

            latest = psi_metrics[0]
            is_drifted = latest.get("is_drifted", "false") == "true"
            psi_val = float(latest.get("current_value", 0))
            if is_drifted:
                st.error(f"Embedding drift detected! PSI: {psi_val:.4f} (threshold: 0.2)")
            else:
                st.success(f"No embedding drift. PSI: {psi_val:.4f}")
    except Exception as e:
        st.warning(f"Failed to load PSI metrics: {e}")

st.markdown("---")

# ---------------------------------------------------------------------------
# Label distribution
# ---------------------------------------------------------------------------

st.markdown("### Recent Label Distribution")

days = st.slider("Look back (days)", min_value=7, max_value=90, value=30)

with st.spinner("Loading classified items..."):
    try:
        items = query_classified_items(days=days, min_confidence=0.0, limit=2000)
        if not items:
            st.info("No classified items in this time range.")
        else:
            label_counts = Counter(item.get("label", "unknown") for item in items)
            labels_sorted = sorted(label_counts.items(), key=lambda x: x[1], reverse=True)

            chart_data = [{"Label": label, "Count": count} for label, count in labels_sorted]
            st.bar_chart(data=chart_data, x="Label", y="Count", width="stretch")

            # Summary stats
            total = len(items)
            # Only classifier confidences; items labelled at ingestion have none.
            confs = [float(i["confidence"]) for i in items if i.get("confidence")]
            avg_conf = sum(confs) / len(confs) if confs else 0.0
            col1, col2, col3 = st.columns(3)
            col1.metric("Total Items", total)
            col2.metric("Avg Confidence", f"{avg_conf:.3f}")
            col3.metric("Unique Labels", len(label_counts))
    except Exception as e:
        st.warning(f"Failed to load label distribution: {e}")

st.markdown("---")

# ---------------------------------------------------------------------------
# Source freshness
# ---------------------------------------------------------------------------

st.markdown("### Source Freshness")
st.caption(
    f"Newest item per configured source. Sources with nothing new for {QUIET_AFTER_DAYS}+ days "
    "are flagged: often just a slow upstream (EOL cycles, rarely updated blogs), but it can "
    "also mean a moved repo or a dead feed."
)


@st.cache_data(ttl=3600, show_spinner=False)
def _source_freshness() -> list[dict]:
    now = datetime.now(UTC)
    rows = []
    for source in configured_sources():
        latest = latest_published_at(source)
        try:
            dt = datetime.fromisoformat(latest.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            days = (now - dt).days
        except ValueError:
            days = None
        if days is None:
            status = "\u2753 no items"
        elif days > QUIET_AFTER_DAYS:
            status = "\u26a0\ufe0f quiet"
        else:
            status = "\u2705 ok"
        rows.append(
            {"Source": source, "Newest item": latest[:10], "Days ago": days, "Status": status}
        )
    return sorted(rows, key=lambda r: -1 if r["Days ago"] is None else -r["Days ago"])


with st.spinner("Checking sources..."):
    try:
        rows = _source_freshness()
        quiet = sum(1 for r in rows if not r["Status"].startswith("\u2705"))
        st.metric("Quiet sources", f"{quiet} / {len(rows)}")
        st.dataframe(rows, hide_index=True, width="stretch")
    except Exception as e:
        st.warning(f"Failed to load source freshness: {e}")

if commit := deployed_commit():
    st.sidebar.caption(f"Deployed version: `{commit}`")
