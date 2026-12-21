# Backlog

Findings from the Dec 2026 re-assessment. Ordered by priority within each section.

## Data quality

- [x] ~~Silent source failures~~: not a bug. crossplane, gatekeeper, gateway-api, argo-cd, cilium
  were deliberately removed from `sources.yaml` on 2026-03-26; their old items remain in the DB.
  helm-blog just posts rarely. The KubeWeekly feed stopped upstream in May 2025 → removed.
  Added a "Source Freshness" table to the MLOps dashboard (newest item per configured source,
  flags 60+ days quiet) so this is visible at a glance.
- [x] **Link-only release bodies.** Istio GitHub releases had a body like
  `[Artifacts](...) [Release Notes](https://istio.io/...)`, so classification, embedding and RAG
  got nothing useful. Ingestion now follows a "Release Notes" / "Changelog" link when the body
  is only links, and stores the page's main text (`body_source_url` records the source).
  Existing items (57 Istio releases): `scripts/backfill_link_only_releases.py`.
- [x] Trivy releases link to `github.com/.../CHANGELOG.md#<version>` (Markdown link or bare
  URL). Ingestion now fetches the raw file from raw.githubusercontent.com and keeps only the
  anchored version's section (links reduced to labels). Existing items (8 Trivy releases):
  `scripts/backfill_link_only_releases.py`. Kyverno / Falco release candidates have empty
  bodies (nothing to follow).
- [x] **Pre-labelled items were never embedded.** CVE items are labelled `security` at ingestion,
  and process-and-embed only picked up unlabelled items, so 6 CVEs (incl. all Aug–Nov 2026 ones)
  never reached Qdrant. Now tracked via `embedded_at`; backfilled (`scripts/backfill_embedded_at.py`).
- [x] `strip_html` treated CVE version ranges (`<= v1.34.11 … >= v1.34.12`) as an HTML tag and
  deleted the affected versions, so RAG reported fixed versions as affected (20/95 CVEs).
- [x] Re-embedded those 20 CVEs (and refreshed their extracted entities) with the fixed cleaning.
- [x] Drift check (and dashboard "Avg Confidence") no longer count pre-labelled items' empty
  `confidence` as 0.

## Classifier / MLOps loop

- [x] ~~Confidence drift can't fire~~: the baseline (0.16) dated from the zero-shot era, and the
  7-day average mixed zero-shot relabels (~0.48) with v5's predictions (~0.86), so it rose
  from 0.48 to 0.86 in two weeks as the mix changed. Now only the deployed model's own
  predictions count, and the baseline is per model: a new model's first 30 predictions
  (`MIN_BASELINE_SAMPLES`) become its baseline, no verdict until then (dashboard says so).
  v5 made ~10 predictions per boot, so v6 should have a baseline within a week (~2026-12-25).

- [ ] **v1 collapsed onto `security`; deprecation flagging dead since 2026-03-31.**
  Audit 2026-12-09 (v1 run locally over all 1952 stored items):
  - v1 predicts `security` 87%, `eol` 10%, `feature` 3%; never `release`, `blog`, `deprecation`.
    `is_deprecation` = label == `deprecation` (`flows/process_and_embed.py`), so no classified
    item has been flagged as a deprecation since v1 went live (only EOL items, flagged at ingestion).
  - Stored labels: items fetched before 2026-03-31 (1137, 58%) carry zero-shot BART labels from
    `reclassify_all.py` (v1 agrees on 35%); items since (807) carry v1's own labels (100% agree).
    Training/production input text is identical, so that is not the cause.
  - v4 (PR #21, trained on that mix) merged 2026-12-09: better than v1 overall, still 0 on `deprecation`.
  Next steps:
  1. [x] Relabelled the 887 items fetched since 2026-03-31 with zero-shot BART (2026-12-13,
     `reclassify_all.py --fetched-since 2026-03-31 --results …`; ~95 min on a 4-core laptop,
     results saved to a JSONL so the write reuses them). Model labels → zero-shot: security
     786 → 169, feature 2 → 394, release 2 → 219, deprecation 0 → 20 (kube-proxy IPVS removal,
     ExternalIPs, cgroup v2, Sneak Peeks, release notes). Trainable labels now 2021 (deprecation 48).
  2. [x] **Self-training loop** (PR #23): each item now records `label_source` (`ingestion`,
     `zero-shot`, `distilbert-vN`); `train.py` trains only on zero-shot / ingestion labels. Older
     items are inferred (`src/mlops/label_source.py`). As of 2026-12-13: 1244 zero-shot, 8 ingestion,
     887 model labels (excluded until step 1 relabels them). Note: items the deployed model labels
     never enter training unless relabelled, so step 1 will need repeating (or the gold set).
  3. [x] Retrained (2026-12-13). **v5 (PR #25, live until v6):** accuracy 0.85 vs v4 0.61 on the same
     split, `security` precision 0.36 → 0.80, but `deprecation` 0/10 and `blog` 0/8.
     **v6 (PR #27, closed):** class-weighted loss + best epoch by macro F1 (PR #26, kept in
     `train.py`): `blog` 5/8, but `deprecation` precision 0.11 (would flood the alerts page),
     accuracy 0.81. Conclusion: the zero-shot `deprecation` labels are inconsistent (release
     notes such as containerd API 1.12.0-rc.0 / Prometheus 3.11.0 vs hundreds of similar
     `release` items), so no weighting can learn the class. Labels, not the model, are the limit.
  4. [x] **Keyword rule for `is_deprecation`** (`src/processing/deprecation_rule.py`), used by
     the process flow and `reclassify_all.py` alongside the label: title names a deprecation /
     removal / retirement / end of support (any source), or an RSS post's first 400 chars do.
     Release-note bodies are not searched (containerd alone has 20 releases with a
     "Deprecations" heading). Dry run 2026-12-18: 24 of 2172 items match, 15 not yet flagged
     (Ingress NGINX retirement posts, Helm 3 EOL, Falco 0.44 eBPF deprecation, AWS Copilot
     CLI, Bitnami ECR removal, LWKD weeks...). Backfill: `scripts/backfill_deprecation_keywords.py`.
     The alerts page's 0.5 confidence threshold now only applies to label-flagged items.
  5. [x] Hand-checked the 48 `deprecation` labels (2026-12-18): only 9 are deprecation notices
     (Sneak Peeks, ExternalIPs, IPVS removal, cgroup v2, KEP remove-selflink, helmfile v1.0.0);
     27 → `release` (release notes listing a deprecation), 8 → `feature` (mostly body-less
     KEPs), 3 → `blog`, 1 → `security`. Stored with `label_source = manual` (trainable, kept by
     `reclassify_all.py`) via `scripts/apply_gold_labels.py`; file `evals/classifier_gold.yaml`.
     Alerts page: 40 → 26 items, release-note noise gone.
- [ ] **EOL cycles aren't flagged as deprecations.** `ingest_eol.py` sets `is_deprecation` for
  `is_eol` cycles, but all 136 stored ones have `is_deprecation = false` (found 2026-12-18), so
  the alerts page shows no EOL notices despite its caption. Decide whether they belong there
  (136 cycle records would crowd it; maybe only recent / upcoming EOLs), then fix or drop the flag.
- [ ] **Gold eval set.** Hand-label ~150–200 items as a fixed classifier test set, so metrics
  measure real accuracy instead of agreement with silver labels. **167 items** in
  `evals/classifier_gold.yaml` (2026-12-18): the 48 former `deprecation` labels + a stratified
  random sample of 119 (reviewed by the owner, no overrides). Labels: release 77, blog 29,
  security 18, feature 16, deprecation 14, eol 13. Only 61/119 (51%) of the sample agreed with
  the stored label. Rules: security-fix patch releases are `security`; retirement / EOL posts
  are `deprecation`; `eol` is endoflife.date cycle records.
  1. [x] `models/classifier/eval_gold.py [vN ...] [--mlflow]` scores model versions on it
     (`src/mlops/gold_eval.py`; runs tagged `eval_set=gold` in MLflow). First results
     (2026-12-18), accuracy / macro F1: v1 0.19 / 0.21, v2 0.49 / 0.43, v3 0.40 / 0.37,
     v4 0.33 / 0.33, **v5 0.44 / 0.41**, v6 (live since 2026-12-18) 0.49 / 0.53. So v5's
     "0.85 accuracy" was agreement with silver labels. v6 is the only one with any
     `deprecation` (7/14 found, precision 0.27) or `blog` signal. Every model's main error:
     `release` predicted as `feature` (v5: 43 of 77). Caveat: v1–v6 were trained on silver
     labels of most gold items (before the hold-out), so these figures are if anything optimistic.
  2. [x] `manual` labels are held out of training (`TRAINABLE_SOURCES`).
  3. [x] Retrain quality gate: train.py scores new vs current on the gold set; a new model
     worse on accuracy or macro F1 isn't uploaded and the workflow opens an issue instead of a
     PR (manual run with `force` overrides). Checked on v6 vs v5 (passes) and v5 vs v6 (fails).
     `feature` / `deprecation` / `eol` are thin (13–16 items), so they aren't gated on.
  4. [x] **v6 deployed** (2026-12-18, CURRENT_MODEL; better than v5 on gold, passes the gate).
     `is_deprecation` now comes from the keyword rule only (or a hand-checked label), never the
     classifier's label: v6's `deprecation` precision on gold is 0.27. No stored flags changed:
     all 26 flagged items and all 24 keyword matches are gold items. Stored labels are not
     relabelled with v6 (only new items get v6 labels): on the sample, stored labels agreed
     with gold 51% of the time, v6 49%, so a relabel would not obviously help.
  5. [x] **`release` predicted as `feature`** (v6: 29 of 77 releases). Cause: the silver labels
     call 321 GitHub releases `feature` (gold: 0 of 80). Fix: source-type label rule
     (`src/processing/label_policy.py`), a GitHub release is `security` if that's the top
     class, else `release`; applied in the classifier, `reclassify_all.py`, the gold eval /
     retrain gate, and to training labels. v6 on gold: accuracy 0.485 → 0.725, macro F1
     0.534 → 0.658 (`release` F1 0.45 → 0.89). Caveat: rule chosen after seeing the gold set.
     Stored labels: `scripts/backfill_release_labels.py` (406 GitHub releases → `release`,
     run 2026-12-18).
  6. [x] **`blog` predicted as `feature`** (v6: 16 of 29 blog posts). Cause: the silver labels
     call 382 of ~600 RSS items `feature` and 19 `blog`. Zero-shot can't fix it: on the 57 gold
     RSS items it scores at best 0.47 accuracy / 0.46 blog F1 (v6: 0.37 / 0.48). gpt-4o-mini
     with label definitions scores 0.79 / 0.85 (`src/processing/llm_labeller.py`; definitions
     written after reading the gold set, so somewhat optimistic). Plan (distillation):
     a. [x] relabel RSS training items with it (`scripts/llm_relabel.py`, `label_source =
        gpt-4o-mini`; written 2026-12-18: 613 items, 324 blog / 118 feature / 111 release,
        $0.05; answers in `/data/kube-news/llm_rss.jsonl`);
     b. [x] retrain: **v7** (PR #38, merged 2026-12-19) on gold: accuracy 0.725 → 0.832, macro
        F1 0.658 → 0.713, `blog` F1 0.48 → 0.81, `feature` 0.47 → 0.70. But `deprecation`
        F1 0.48 → 0.00: only 6 of 1925 training labels were deprecations.
  7. [x] **Deprecation label follows the keyword rule** (`deprecation_label` in
     `src/processing/label_policy.py`): an item flagged for the alerts page is labelled
     `deprecation` unless the classifier says `security`. Applied in the process flow,
     `reclassify_all.py` and the gold eval / retrain gate. v7 on gold: accuracy 0.832 → 0.862,
     macro F1 0.713 → 0.850 (`deprecation` 0.00 → 0.63). No stored labels change: all 26
     flagged items have hand-checked labels. Precision is 0.50 (12 of 24 gold matches): the
     misses are migration posts and newsletters matched on their opening text; title-only
     matching is 7 of 7 right but finds half the deprecations, and would also shrink the
     alerts page.
- [ ] **Label skew.** ~45% of items are `security` (CNCF blog: 134, Karpenter/Kyverno releases
  labelled security); `deprecation` is only 28 items (1.3%), and it's the class the deprecation
  alerts and the Kyverno CEL use case depend on. Add keyword rules or a deprecation-specific check.
- [ ] Nearly all Istio releases are labelled `security` (confidence 0.3–0.5), even link-only
  pre-releases and the 1.32.0 feature release. Part of the label-skew problem above.
- [x] **Embedding drift kept asking for retrains** (PSI 0.21 vs threshold 0.2 on 2026-12-18 and
  2026-12-21; both runs cancelled): only confidence drift triggers a retrain now
  (`RETRAIN_TRIGGERS` in `flows/drift_check.py`); embedding drift is recorded only.
- [ ] Retrain when enough new trainable labels (ingestion, zero-shot, gpt-4o-mini) have
  arrived since the live model was trained, the trigger embedding drift was standing in for.
- [ ] Refresh the embedding-PSI reference set: 200 vectors from the early data; a larger,
  recent sample would make the dashboard figure meaningful again.
- [x] ~~Retrain loop never fired~~: it did. Drift detection dispatched a retrain on 2026-12-07
  and the workflow opened PR #12 (classifier v3), but nobody noticed: the bot PR had no
  assignee or reviewer. The workflow now assigns the repo owner and requests their review.
- [x] ~~Retrain PRs don't run CI~~: PRs opened by `github-actions[bot]` end in `action_required`.
  Decided: approving the CI run by hand is fine, as long as the owner is notified (above).
- [x] ~~Retrain Classifier workflow disabled~~ 2026-12-09 after an unapproved retrain failed
  (OIDC creds expired mid-run); re-enabled after PR #20 merged and a test run passed.
- [x] ~~Retrains run without approval~~: the job now uses the `retrain` environment (owner as
  required reviewer), refreshes AWS credentials before uploading, and opens an issue on failure.
- [x] ~~No quality gate on retraining~~: retrains are gated on the gold set (see the gold set
  item above). The old comparison on a random split of stored labels stays in the PR as
  "agreement with silver labels", which always favoured the model that produced the labels.

## RAG chat

Retrieval is the bottleneck, not the LLM. Measured by `scripts/eval_rag.py` (questions in
`evals/rag_questions.yaml`).

- [x] Retrieval eval set + hit@k / MRR script, optionally logged to MLflow.
- [x] "Latest / what's new in X" queries: all items of the named project's / intent's sources
  are pulled from Qdrant and ranked mostly by date (70%) rather than similarity.
- [x] Version-aware retrieval: `versions` payload in Qdrant (backfilled via
  `scripts/backfill_qdrant_versions.py`), extra version-filtered search + score boost.
  Baseline → now: hit@5 0.67 → 1.00, MRR 0.549 → 0.889 (24 questions).
- [x] **RAG chat felt very slow** (~5–10 s of spinner). Now: answer is streamed (first text
  after ~0.7–2.5 s locally), S3 bodies fetched in parallel through one shared boto3 client
  (was a new client per call), embedding model + Qdrant indexes warmed up after the page
  renders (`st.cache_resource`) instead of on the first question.
- [ ] If still slow from Streamlit Cloud: store a trimmed body in the Qdrant payload to skip S3
  (US → eu-north-1 round trips), and/or reduce `max_tokens`.
- [x] The "most recent … are from 2023" note was parroted from the prompt example. The note is
  now computed in code (only for "latest" questions whose newest result is >90 days old).
- [ ] Grow the eval set as real chat questions fail; add an answer-quality check (LLM-as-judge)
  once retrieval is solid. Questions with `max_age_days` will need refreshing if sources go quiet.
- [ ] Chunk long posts (~300 tokens) before embedding. MiniLM truncates at 256 tokens, so long
  blog posts are effectively searched by their intro only.
- [ ] Hybrid keyword + vector search (Qdrant sparse vectors / BM25) instead of only
  regex-based version boosting.
- [x] Version questions drop results naming only other versions (1.37/1.38 Sneak Peek for a 1.35
  question); `eol/*` support-date records demoted unless the question is about support/EOL.
- [x] Pre-releases (empty / link-only `-alpha/-beta/-rc` bodies embed as just their title) outranked
  the GA release for "what changed in Istio 1.32.0"; now demoted unless the question asks for them.
- [x] "Latest Kyverno release" only searched `eol/kyverno` (the kyverno intent overrode the named
  project), so the v1.20.0 GA release never surfaced.
- [ ] Exact identifiers (GHSA-…, CVE-… inside release notes) aren't found: "Which Istio release
  fixed GHSA-r567-vfff-9c27?" misses 1.32.1 although its body has the ID (deep in a 14k-char
  page, past MiniLM's 256 tokens). Needs chunking and/or hybrid keyword search (below).
- [x] `extract_relevant_snippet` stopped at the last keyword-matching sentence, so long bodies
  whose keywords sit in the intro sent the LLM ~500 of 3000 chars (Istio 1.32.0: only the
  "thanks to contributors" intro, answer said "details not provided"). Now fills the budget.
- [x] Answers grounded in earlier chat turns cited unrelated [Source N]: after asking about
  1.30.9, "Which release fixed GHSA-r567…?" answered "1.30.9" (from history) citing 1.29.9.
  Earlier answers now go back without their [Source N] markers, and a reminder right before the
  question says to cite only the current sources (a system-prompt rule alone didn't work).
  The fact from history is still repeated, just no longer attributed to a current source.
- [x] List-style answers ("latest Trivy / Istio releases") had no [Source N] citations: the
  prompt's own example for release lists had none. Example now cites; 18/18 answers cite
  (was 8/12) across 6 question types.
- [ ] Rerank ~25 candidates with a small CPU cross-encoder (e.g. ms-marco-MiniLM).
- [x] Prompt: when bodies are thin, summarise what metadata says (versions, dates) instead of refusing.
- [ ] **No current date in the prompt.** "Gateway API vs Ingress?" (2026-12-07) called the
  Ingress-NGINX retirement "scheduled for March 2026" / "impending", repeating a Nov 2025 post,
  though it happened 9 months earlier (the CVE answer even says maintenance ended in March 2026).
  Add today's date and ask the model to place dated events relative to it. Easy.
- [ ] "What's new in Istio?" returned only three 2026-12-02 patch releases (+ the 1.30 EOL post),
  not the 1.32.0 feature release (2026-11-09): the date-heavy ranking for "latest" questions
  lets near-identical newer patches push it out of the top 5. Prefer the newest minor (x.y.0)
  release / its release notes for "what's new" questions, or collapse same-day patch releases.
- [ ] "What's deprecated in Kubernetes 1.35?" is built mainly on the v1.35 *Sneak Peek* preview;
  the official release post (Timbernetes) was retrieved as Source 5 but never cited. Prefer
  the release announcement over the sneak peek for released versions (rank or prompt).

## Housekeeping

- [ ] README (can be built from `docs/architecture.md`).
- [ ] `tests/integration/` is empty. Add one end-to-end smoke test on a fixture item.
- [ ] CI runs Python 3.11 while local dev runs 3.14+. Pick one target or test both.
- [x] `test_mlflow_tracker` no longer depends on the real MLflow env vars.
- [x] Sidebar shows the deployed commit (`src/version.py`), so a stale Streamlit app is obvious.
- [x] ~~Qdrant client 1.20 vs server 1.17 compatibility warning~~: Qdrant Cloud upgraded the
  server to 1.20.3 (checked 2026-12-07), the warning is gone. Don't pin the client.
- [x] EC2 never updated its code (repo cloned once by user_data). `prefect-worker.service` now
  runs `infra/ec2/update_app.sh` before start (`git pull --ff-only`, `pip install` only when
  `pyproject.toml` changed), so merges deploy on the next scheduled boot. Existing instance:
  one-time drop-in, see setup.md "Deploying code changes".
- [ ] Streamlit Cloud doesn't reload `src/` modules on redeploy (only files under `app/`), so
  after merging changes to `src/` the app must be rebooted ("Manage app" → Reboot) to pick
  them up. Document it in setup.md, or automate the reboot.
- [ ] Local Prefect API key expired (401). Dev IAM user can't `ec2:DescribeInstances`
  (would help health checks).
