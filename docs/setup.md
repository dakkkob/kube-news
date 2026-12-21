# Setup Guide

## Prerequisites

- Python 3.11+
- AWS CLI v2
- Terraform 1.5+
- Git

---

## 1. Create the GitHub repo

```bash
# From the project root
git init
git add .
git commit -m "Initial commit: Phase 1 scaffold"

# Create repo on GitHub (public is fine — .env is gitignored)
gh repo create kube-news --public --source=. --push
```

---

## 2. Get your API keys

### GitHub Personal Access Token (free)

1. Go to https://github.com/settings/personal-access-tokens
2. Click **Generate new token** (fine-grained)
3. Name: `kube-news`, Expiration: 90 days
4. Repository access: **Only select repositories** → `dakkkob/kube-news`
5. Permissions: **Contents: Read and write** (Metadata: Read-only is added automatically)
6. Copy the token (`github_pat_...`)

The token does two jobs:

- **Ingestion rate limits** — without a token you get 60 requests/hour, with one 5,000/hour.
  Reading *public* repos needs no explicit grant, so a token scoped to just `kube-news` still
  lifts the limit for `kubernetes/kubernetes`, `kyverno`, `helm`, `istio` and the rest.
- **Triggering retraining** — `flows/drift_check.py` sends a `repository_dispatch` event to
  `dakkkob/kube-news` when confidence drift is detected. That API requires **Contents: write** on the target repo; a read-only
  token returns 403 and the automated retraining loop silently never fires.

### AWS Account (free tier)

1. Go to https://aws.amazon.com/free/ and create an account (or use existing)
2. Install AWS CLI: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html
3. Create an IAM user for local dev:
   - IAM Console → Users → Create user
   - Name: `kube-news-dev`
   - Attach policies for **day-to-day use**: `AmazonS3FullAccess`, `AmazonDynamoDBFullAccess`, `AmazonSSMFullAccess`
   - Security credentials → Create access key → CLI use case

   **Before running `terraform apply`**, temporarily add these policies (via the console or an admin user) and remove them after:
   - `AmazonEC2FullAccess` (creates EC2 instances)
   - `IAMFullAccess` (creates Lambda/EC2 IAM roles)
   - `AWSLambda_FullAccess` (creates Lambda functions)
   - `AmazonEventBridgeFullAccess` (creates scheduled rules)
4. Configure locally:
   ```bash
   aws configure
   # Enter: Access Key ID, Secret Access Key, Region (eu-north-1), Output (json)
   ```

> **Note:** AWS now recommends `aws login` via IAM Identity Center (SSO) instead of
> access keys. That's the right call for teams/orgs, but requires setting up AWS
> Organizations + Identity Center — overkill for a solo free-tier project. Our access
> key is only used locally. In production, EC2 uses an IAM instance profile (no keys)
> and CI uses GitHub OIDC (no keys).

### Prefect Cloud (free tier)

1. Sign up at https://app.prefect.cloud/ (GitHub SSO works)
2. Create a workspace (free tier gives you 3)
3. Get your API key: Profile icon → API Keys → Create
4. Get your API URL from Settings → General → copy the API URL
   - Format: `https://api.prefect.cloud/api/accounts/ACCOUNT_ID/workspaces/WORKSPACE_ID`
5. Login locally:
   ```bash
   prefect cloud login -k YOUR_API_KEY
   ```

### Phase 2 keys (processing + ML)

- **HuggingFace**: https://huggingface.co/settings/tokens (free, for zero-shot classifier)
  - Enable "Make calls to the serverless Inference API" permission
- **Qdrant Cloud**: https://cloud.qdrant.io/ (free 1GB cluster)
  - Create a cluster, get the URL and API key from the dashboard
- **MLflow on Databricks Free Edition**: https://www.databricks.com/learn/free-edition
  - Sign up for **Free Edition** (not the trial); note your workspace URL → `DATABRICKS_HOST`
  - Avatar → Settings → Developer → Access tokens → Generate new token → `DATABRICKS_TOKEN`
  - Tracking URI: `databricks`; experiment name: `/Users/<your-login-email>/kube-news-classifier`
  - (Any other MLflow server works too: set `MLFLOW_TRACKING_URI` to its URL plus `MLFLOW_TRACKING_USERNAME`/`PASSWORD`)

### Phase 3 keys (RAG chat + Streamlit app)

- **OpenAI**: https://platform.openai.com/api-keys (for RAG chat via `gpt-4o-mini`)

---

## 3. Set up your local environment

```bash
cd kube-news

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies (pick what you need)
pip install -e ".[dev]"          # linting, testing, type checking
pip install -e ".[ml]"           # Phase 2: classifier, embedder, Qdrant, MLflow
pip install -e ".[app]"          # Phase 3: Streamlit, OpenAI, RAG chat

# Create your .env from the template
cp .env.example .env
# Edit .env with your actual keys:
#   GITHUB_TOKEN=github_pat_...
#   PREFECT_API_URL=https://api.prefect.cloud/...
#   PREFECT_API_KEY=pnu_...
#   AWS_REGION=eu-north-1
#   S3_BUCKET=kube-news-raw
#   DYNAMODB_TABLE=kube-news
```

---

## 4. Run the tests

```bash
# Activate venv if not already
source .venv/bin/activate

# Lint
ruff check src/ tests/

# Type check
mypy src/

pytest -v
```

---

## 5. Deploy AWS infrastructure

```bash
cd infra/terraform

# Create terraform.tfvars from the example
cp terraform.tfvars.example terraform.tfvars
# Edit terraform.tfvars with your Prefect and GitHub credentials

# Initialize Terraform
terraform init

# Preview what will be created
terraform plan

# Deploy (creates S3, DynamoDB, EC2, Lambda, EventBridge, IAM)
terraform apply
```

This creates:
- S3 bucket: `kube-news-raw` (stores raw JSON items)
- DynamoDB tables: `kube-news` (metadata + dedup), `kube-news-drift-metrics` (Phase 4)
- EC2 t3.small: Prefect worker (auto-starts via systemd, 2GB swap for ML inference)
- Lambda: `kube-news-ec2-scheduler` (starts/stops EC2 on schedule)
- EventBridge rules: start EC2 at 05:50 UTC, stop at 08:00 UTC (Mon/Wed/Fri)
- IAM instance profile: EC2 accesses S3/DynamoDB without access keys
- IAM role for GitHub Actions OIDC (no long-lived keys in CI)
- IAM user: `kube-news-streamlit` with read-only S3/DynamoDB access (for Streamlit Cloud)

---

## 6. Test ingestion locally

```bash
source .venv/bin/activate

# Quick smoke test — fetch RSS without saving to S3
python3 -c "
from src.ingestion.rss_client import fetch_rss
items = fetch_rss('https://kubernetes.io/feed.xml', 'kubernetes-blog')
print(f'Got {len(items)} items')
print(items[0]['title'] if items else 'No items')
"

# Test CVE feed (no auth needed)
python3 -c "
from src.ingestion.cve_client import fetch_k8s_cves
items = fetch_k8s_cves()
print(f'Got {len(items)} CVEs')
"
```

---

## 7. Prefect flows

Flows run via `serve()` on EC2 (no work pools needed — Prefect free tier). The systemd
service starts `flows/serve_all.py` on boot automatically.

Schedule (Mon/Wed/Fri UTC, EC2 starts 05:50, stops 07:00):
- `06:00` — `ingest-all` (GitHub releases, RSS feeds, CVEs, end-of-life — runs sequentially)
- `06:30` — `process-and-embed` (classify, extract entities, embed to Qdrant, log to MLflow)
- `06:50` — `drift-check` (confidence + embedding drift, triggers retraining if drifted)

To run flows manually on EC2 (requires `AmazonSSMFullAccess` on your `kube-news-dev` user):
```bash
aws ssm start-session --target INSTANCE_ID --region eu-north-1
sudo su - kubenews
cd ~/app && source .venv/bin/activate
export $(grep -v '^#' .env | xargs)
python flows/process_and_embed.py
```

---

## 8. Connect to EC2 (if needed)

The EC2 instance auto-starts the Prefect worker via user data script. No SSH key needed — use SSM Session Manager:

```bash
# Connect via AWS CLI (requires Session Manager plugin)
# Install: https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html
aws ssm start-session --target INSTANCE_ID --region eu-north-1

# Check the worker is running
sudo systemctl status prefect-worker

# View setup logs
sudo cat /var/log/kube-news-setup.log
```

### Deploying code changes

Merged code deploys itself: before the worker starts, `infra/ec2/update_app.sh` runs
`git pull --ff-only` (and `pip install -e '.[ml]'` if `pyproject.toml` changed). The instance
boots on schedule, so a merge goes live on the next Mon/Wed/Fri run. A failed pull is logged
and the worker starts on the old code. Check what happened:

```bash
sudo journalctl -u prefect-worker -b | grep update_app
```

To deploy right away while the instance is running: `sudo systemctl restart prefect-worker`.

Instances created before this hook existed need it added once (user data only runs at creation):

```bash
sudo -u kubenews git -C /home/kubenews/app pull --ff-only
sudo mkdir -p /etc/systemd/system/prefect-worker.service.d
sudo tee /etc/systemd/system/prefect-worker.service.d/update.conf << 'EOF'
[Service]
ExecStartPre=-/bin/bash /home/kubenews/app/infra/ec2/update_app.sh
TimeoutStartSec=900
EOF
sudo systemctl daemon-reload && sudo systemctl restart prefect-worker
sudo journalctl -u prefect-worker -b | grep update_app
```

### Rotating the GitHub token

The fine-grained PAT expires (90 days by default) and GitHub emails a warning 7 days out. Expiry is
**silent**: `_headers()` in `src/ingestion/github_client.py` just omits the `Authorization` header, so
ingestion drops to the 60 req/hour anonymous limit, and `drift_check` starts getting 403s on dispatch.

Mint the replacement per section 2, then update the value in **three** places:

1. `.env` — local dev
2. `infra/terraform/terraform.tfvars` — `github_token`, for future instance rebuilds
3. `/home/kubenews/app/.env` **on the EC2 instance** — the value the scheduled pipeline actually uses

> ⚠️ **`terraform apply` does not update the running instance.** The token reaches the box through
> `user_data.sh.tpl`, which runs once at first boot. `user_data_replace_on_change` is unset (defaults
> to `false`), so applying only updates Terraform state. Place 3 must be edited by hand.

The instance is stopped outside pipeline hours, so start it first:

```bash
cd infra/terraform
INSTANCE_ID=$(terraform output -raw ec2_instance_id)
aws ec2 start-instances --instance-ids "$INSTANCE_ID" --region eu-north-1
aws ec2 wait instance-running --instance-ids "$INSTANCE_ID" --region eu-north-1
# give the SSM agent ~30s after 'running' before the session will connect
aws ssm start-session --target "$INSTANCE_ID" --region eu-north-1
```

Then inside the session:

```bash
sudo sed -i 's|^GITHUB_TOKEN=.*|GITHUB_TOKEN=github_pat_NEW_VALUE|' /home/kubenews/app/.env
sudo grep -c '^GITHUB_TOKEN=github_pat_' /home/kubenews/app/.env   # expect: 1
sudo systemctl restart prefect-worker   # EnvironmentFile is only read at service start
sudo systemctl status prefect-worker --no-pager
```

Verify the new token locally:

```bash
# Rate limit — expect x-ratelimit-limit: 5000, not 60
curl -sI -H "Authorization: Bearer $GITHUB_TOKEN" https://api.github.com/rate_limit \
  | grep -iE 'x-ratelimit-limit|token-expiration'
```

To verify the dispatch permission, run the `drift-check` flow (or `gh workflow run
retrain-classifier.yml`) — a 403 in the flow logs means **Contents: write** is missing.

---

## 9. Deploy to Streamlit Community Cloud

1. Push your code to GitHub (the `app/` directory must be in the repo)
2. Go to https://share.streamlit.io and connect your `dakkkob/kube-news` repo
3. Set **Main file path** to `app/streamlit_app.py`
4. In app **Settings → Secrets**, paste the credentials in TOML format:
   ```toml
   OPENAI_API_KEY = "sk-..."
   QDRANT_URL = "https://your-cluster.qdrant.io"
   QDRANT_API_KEY = "..."
   AWS_ACCESS_KEY_ID = "..."       # Use kube-news-streamlit keys (read-only)
   AWS_SECRET_ACCESS_KEY = "..."   # NOT your kube-news-dev keys
   AWS_DEFAULT_REGION = "eu-north-1"
   S3_BUCKET = "kube-news-raw"
   DYNAMODB_TABLE = "kube-news"
   QDRANT_COLLECTION = "kube-news"
   HF_API_TOKEN = "hf_..."         # Zero-shot classifier fallback
   HF_TOKEN = "hf_..."             # Same value — used by transformers library for model downloads
   DRIFT_METRICS_TABLE = "kube-news-drift-metrics"
   ```

   Get the Streamlit IAM credentials after `terraform apply` (outputs are hidden by default):
   ```bash
   terraform output -raw streamlit_aws_access_key_id
   terraform output -raw streamlit_aws_secret_access_key
   ```

5. Click **Deploy**

> The `kube-news-streamlit` IAM user can only read from S3 and query DynamoDB — no
> writes, no deletes, no access to other AWS services. Even if Streamlit Cloud were
> compromised, the blast radius is minimal.

---

## 10. GitHub Actions (automated retraining)

The retraining workflow triggers automatically when drift is detected, or manually.

1. **Enable PR creation:** Settings → Actions → General → check **"Allow GitHub Actions to create and approve pull requests"**
2. **Add repository secrets** (Settings → Secrets and variables → Actions):
   - `AWS_ROLE_ARN` — from `terraform output -raw github_actions_role_arn`
   - `MLFLOW_TRACKING_URI` — `databricks`
   - `MLFLOW_EXPERIMENT_NAME` — `/Users/<your-login-email>/kube-news-classifier`
   - `DATABRICKS_HOST` — your workspace URL
   - `DATABRICKS_TOKEN` — your Databricks personal access token
3. **Approval gate:** Settings → Environments → create **`retrain`** with yourself as a
   **required reviewer** (leave "Prevent self-review" off: the drift dispatch is sent with your
   token, so the run counts as yours). Or:
   ```bash
   ID=$(gh api users/<you> -q .id)
   echo "{\"reviewers\":[{\"type\":\"User\",\"id\":$ID}]}" | \
     gh api -X PUT repos/<you>/kube-news/environments/retrain --input -
   ```
4. **Manual trigger:** `gh workflow run retrain-classifier.yml` (add `-f force=true` to
   publish even if the new model fails the quality gate)
5. **Automated trigger:** The drift-check flow sends a `repository_dispatch` event when drift is detected

Every run waits for your approval (GitHub emails you; approve under Actions → the run →
**Review deployments**). Ignored runs expire after 30 days. The workflow then trains DistilBERT
on silver labels (~70 min) and scores the new and the current model on the hand-checked gold
set (`evals/classifier_gold.yaml`). **Quality gate:** if the new model is worse on accuracy or
macro F1, nothing is uploaded and you get an issue with the comparison instead of a PR.
Otherwise it logs in to AWS again (the OIDC session lasts 1 hour), uploads to S3, and opens a
PR assigned to you with both models' gold and silver metrics. Merge the PR to promote the
model, close it to discard. If any step fails, it opens an issue assigned to you.

---

## Security notes

- `.env` is in `.gitignore` — never committed
- `.env.example` has only placeholder values — safe to commit
- GitHub Actions uses OIDC (temporary credentials) — no AWS keys stored in repo
- The GitHub token is scoped to a single repo (`kube-news`) with **Contents: write** — the minimum
  for `repository_dispatch`. Public repo reads need no grant at all.
- Streamlit Cloud uses a dedicated read-only IAM user (`kube-news-streamlit`) — not your dev keys
- Streamlit secrets are encrypted at rest and only visible to the app owner
- EC2 uses an IAM instance profile — no access keys on the instance
- Making the repo public exposes zero secrets
