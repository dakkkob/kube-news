# Backlog

Findings from the Dec 2026 re-assessment. Ordered by priority within each section.

## Data quality

- [ ] **Silent source failures.** No new items since Feb–Mar 2026 from crossplane, gatekeeper,
  gateway-api, argo-cd, cilium (GitHub releases) and eol/argo-cd, eol/cilium. kubeweekly
  (since 2025-05) and helm-blog (since 2026-06) look dead. Fix the sources, and add a
  per-source freshness check ("no new item in N days") to the drift-check flow or the
  MLOps dashboard so this gets noticed.
- [ ] **Link-only release bodies.** Istio GitHub releases (and probably others) have a body like
  `[Release Notes](https://istio.io/...)`, so classification, embedding and RAG get nothing
  useful. Follow the release-notes link during ingestion when the body is shorter than ~200 chars.
- [x] **Pre-labelled items were never embedded.** CVE items are labelled `security` at ingestion,
  and process-and-embed only picked up unlabelled items, so 6 CVEs (incl. all Aug–Nov 2026 ones)
  never reached Qdrant. Now tracked via `embedded_at`; backfilled (`scripts/backfill_embedded_at.py`).
- [x] `strip_html` treated CVE version ranges (`<= v1.34.11 … >= v1.34.12`) as an HTML tag and
  deleted the affected versions, so RAG reported fixed versions as affected (20/95 CVEs).
- [x] Re-embedded those 20 CVEs (and refreshed their extracted entities) with the fixed cleaning.
- [ ] Drift check counts pre-labelled items' empty `confidence` as 0, dragging the 7-day average
  down whenever CVEs arrive. Exclude items without a classifier confidence.

## Classifier / MLOps loop

- [ ] **Self-training loop.** `train.py` trains on labels stored in DynamoDB, which since v1 come
  from v1 itself. Store `model_version` on each item and train only on zero-shot or gold labels.
- [ ] **Gold eval set.** Hand-label ~150–200 items as a fixed classifier test set, so metrics
  measure real accuracy instead of agreement with silver labels.
- [ ] **Label skew.** ~45% of items are `security` (CNCF blog: 134, Karpenter/Kyverno releases
  labelled security); `deprecation` is only 28 items (1.3%), and it's the class the deprecation
  alerts and the Kyverno CEL use case depend on. Add keyword rules or a deprecation-specific check.
- [ ] **Retrain loop never fired.** Only one (manual) retrain since April 2026. Run drift-check by
  hand to check whether thresholds are too loose or the GitHub dispatch fails silently.

## RAG chat

Retrieval is the bottleneck, not the LLM. Measured by `scripts/eval_rag.py` (questions in
`evals/rag_questions.yaml`).

- [x] Retrieval eval set + hit@k / MRR script, optionally logged to MLflow.
- [x] "Latest / what's new in X" queries: all items of the named project's / intent's sources
  are pulled from Qdrant and ranked mostly by date (70%) rather than similarity.
- [x] Version-aware retrieval: `versions` payload in Qdrant (backfilled via
  `scripts/backfill_qdrant_versions.py`), extra version-filtered search + score boost.
  Baseline → now: hit@5 0.67 → 1.00, MRR 0.549 → 0.889 (24 questions).
- [ ] **RAG chat feels very slow.** Measured locally (2026-12-03), one question takes ~5–10 s:
  - LLM call 4–9 s, and the answer isn't streamed, so the user watches a spinner the whole
    time. Stream it (`stream=True` + `st.write_stream`) so text starts after <1 s. Biggest win.
  - S3 body fetches ~0.9 s (5 sequential `get_object` calls, worse from Streamlit Cloud's US
    region to eu-north-1). Fetch in parallel (thread pool), or store a trimmed body in the
    Qdrant payload and skip S3 entirely.
  - Cold start ~7 s (import `sentence_transformers` 6 s + model load 1 s) on the first question
    after the app wakes up. Load it with `st.cache_resource` at page load, not on first question.
  - Qdrant search + query embedding are negligible (~0.1–0.3 s).
- [ ] Prompt example "(e.g. … CVEs … are from 2023)" gets parroted: an Istio answer ended with
  "Note: the most recent CVEs in our knowledge base are from 2023". Drop the concrete example.
- [ ] Grow the eval set as real chat questions fail; add an answer-quality check (LLM-as-judge)
  once retrieval is solid. Questions with `max_age_days` will need refreshing if sources go quiet.
- [ ] Chunk long posts (~300 tokens) before embedding. MiniLM truncates at 256 tokens, so long
  blog posts are effectively searched by their intro only.
- [ ] Hybrid keyword + vector search (Qdrant sparse vectors / BM25) instead of only
  regex-based version boosting.
- [x] Version questions drop results naming only other versions (1.37/1.38 Sneak Peek for a 1.35
  question); `eol/*` support-date records demoted unless the question is about support/EOL.
- [ ] Rerank ~25 candidates with a small CPU cross-encoder (e.g. ms-marco-MiniLM).
- [x] Prompt: when bodies are thin, summarise what metadata says (versions, dates) instead of refusing.

## Housekeeping

- [ ] README (can be built from `docs/architecture.md`).
- [ ] `tests/integration/` is empty. Add one end-to-end smoke test on a fixture item.
- [ ] CI runs Python 3.11 while local dev runs 3.14+. Pick one target or test both.
- [ ] `test_mlflow_tracker::test_log_classification_batch` fails when real MLflow env vars are
  loaded (passes in CI). Make the test independent of the environment.
- [ ] Qdrant client 1.20 vs server 1.17 compatibility warning. Pin the client to 1.17.x/1.18.x.
- [ ] EC2 never updates its code (repo cloned once by user_data). Add
  `ExecStartPre=/usr/bin/git -C /home/kubenews/app pull --ff-only` (+ `pip install -e '.[ml]'`
  when deps change) to `prefect-worker.service`, so merges deploy on the next scheduled boot.
- [ ] Streamlit Cloud doesn't reload `src/` modules on redeploy (only files under `app/`), so
  after merging changes to `src/` the app must be rebooted ("Manage app" → Reboot) to pick
  them up. Document it in setup.md, or automate the reboot.
- [ ] Local Prefect API key expired (401). Dev IAM user can't `ec2:DescribeInstances`
  (would help health checks).
