# AI Code Reviewer — Complete Production Deployment Guide

This guide walks you from **zero to a fully running production system on AWS EKS**, covering every single account, tool, command, secret, CI/CD workflow, Kubernetes manifest, dashboard, test, and teardown step.

It updates and replaces the older setup guide (`CODE/README.md`) to match the **current repository**:
* **Actual GitHub repository:** `Shivanshvyas1729/GitHub-PR-Code-Reviewer`
* **Secrets Management:** Runtime app secrets (**all 8 keys, including `REDIS_URL`**) are stored in **Infisical (`prod`)** and pushed directly to EKS `app-secrets` via CLI (never committed to Git). [infra/k8s/secret.yaml](./infra/k8s/secret.yaml) and [secrets.example.md](./secrets.example.md) are safe placeholder-only templates.
* **Parameterized Kubernetes Manifests:** All 8 ECR `image:` lines use `${AWS_ACCOUNT_ID}` instead of hardcoded AWS account IDs.
* **Reusable GitHub Actions CI/CD:** [.github/workflows/service-ci.yml](./.github/workflows/service-ci.yml) handles all 5 services (`test` $\rightarrow$ `build-and-push` $\rightarrow$ `deploy`), including `extra_deployment` for Celery workers (`webhook-worker`, `learner-worker`) and `db/**` triggers for migrations.
* **Single Load Balancer:** Redundant `gateway-lb` is commented out in [infra/k8s/gateway.yaml](./infra/k8s/gateway.yaml); public traffic routes through the single AWS ALB in [infra/k8s/ingress.yaml](./infra/k8s/ingress.yaml).
* **EKS v1.32 & 6 ECR Repos:** Managed via [infra/terraform/main.tf](./infra/terraform/main.tf) (5 microservice repos + `evaluate` repo for RAGAS).
* **Shell:** All commands below use **Windows PowerShell** (with Git Bash / Linux notes where helpful).

> **Follow every phase in exact order.** Each step lists:
> 1. **Why it matters**
> 2. **Exact command / action**
> 3. **Replace / Save** callouts
> 4. **Expected Output**

---

## ⚡ Quick-Start Checklist (Do These First → Run Commands → Project Starts)

Use this top-level cheat sheet on every fresh deploy so you don't miss a single setting or repeat past mistakes.

### A. Do These Things First (And Exactly Where to Get Each Value)

| # | Requirement | Where You Get It / Exact Setting | Common Trap to Avoid |
|---|---|---|---|
| 1 | **AWS Profile (`github_code_reviewer`)** | AWS Console → **IAM → Users → Security credentials → Access key**, then `aws configure --profile github_code_reviewer` | Always run `$env:AWS_PROFILE = "github_code_reviewer"` in **every** new PowerShell window |
| 2 | **GitHub OIDC Role (`github-actions-ai-reviewer`)** | AWS Console → **IAM → Roles** (trust `token.actions.githubusercontent.com`) | GitHub may send the immutable `repo:<OWNER>@<OWNER_ID>/<REPO>@<REPO_ID>:*` `sub` claim (see Section 25 CloudTrail fix) |
| 3 | **3 GitHub Repo Secrets** | Repo → **Settings → Secrets and variables → Actions**: `AWS_ACCOUNT_ID` (12 digits), `AWS_ROLE_ARN`, `EKS_CLUSTER_NAME` (`ai-code-reviewer`) | Do **NOT** put OpenAI/DB/Redis/GitHub App keys in GitHub Secrets |
| 4 | **GitHub App (`ai-code-reviewer-project`)** | **Settings → Developer settings → GitHub Apps**: save numeric `GITHUB_APP_ID`, full `.pem` key, and `GITHUB_WEBHOOK_SECRET` | **Permissions & events** is a **separate sidebar page** with its own **Save changes** button — check **`Pull request`** under **Subscribe to events** (NOT just `Pull request review`), and confirm your test repo is added under **Install App** |
| 5 | **LLM Key + Optional Base URL** | Standard OpenAI (`sk-proj-...`) **OR** custom OpenAI-compatible provider (e.g., `sk-live-...` + `OPENAI_BASE_URL` in [infra/k8s/configmap.yaml](./infra/k8s/configmap.yaml#L7)) | If you set `OPENAI_BASE_URL`, **commit & push** `configmap.yaml` and `evaluate-job.yaml` to `main` so RAGAS `evaluate` gets it too |
| 6 | **Langfuse Keys & Region** | Langfuse Cloud → `ai-code-reviewer` → **Settings → API Keys** (`pk-lf-...`, `sk-lf-...`) | Match `LANGFUSE_HOST` in [infra/k8s/configmap.yaml](./infra/k8s/configmap.yaml#L6) (`https://us.cloud.langfuse.com` for US, `https://cloud.langfuse.com` for EU) |
| 7 | **DB Password (`YourStrongPassword123!`)** | You choose it when running `terraform apply -var="db_password=..."` | Avoid `@`, `/`, `:` so `DATABASE_URL` parses without URL-encoding; save the exact value for `DATABASE_URL` and `terraform destroy` |
| 8 | **All Local Changes Pushed to `main`** | `git status` → confirm `services/**`, `scripts/Dockerfile`, `.github/workflows/evaluate.yml`, `infra/k8s/configmap.yaml`, `infra/k8s/evaluate-job.yaml` are pushed | GitHub Actions **Re-run** always replays the **old** commit — use **Run workflow** after pushing workflow fixes |

### B. Run All These Commands in Order & the Project Starts

```powershell
# 1. Activate AWS profile & verify 12-digit Account ID
$env:AWS_PROFILE = "github_code_reviewer"
$AWS_ACCOUNT_ID = aws sts get-caller-identity --query Account --output text
echo $AWS_ACCOUNT_ID

# 2. Provision AWS infra (takes 15-25 min) & print RDS/Redis endpoints
cd infra/terraform
terraform init
terraform apply -var="cluster_name=ai-code-reviewer" -var="db_password=YourStrongPassword123!" -var="environment=production"
terraform output rds_endpoint
terraform output redis_endpoint
cd ../..

# 3. Connect kubectl to EKS (verify 3 t3.small nodes are Ready)
aws eks update-kubeconfig --name ai-code-reviewer --region us-east-1
kubectl get nodes

# 4. Push 8 runtime secrets from Infisical -> EKS (UTF-8 without BOM for PowerShell 5.1!)
#    (Add all 8 keys in Infisical `prod` first — see Phase 12 for exact DATABASE_URL & REDIS_URL)
infisical login
infisical init
$envContent = (infisical export --env=prod --format=dotenv) -join "`n"
[System.IO.File]::WriteAllText("$PWD\.env", $envContent, (New-Object System.Text.UTF8Encoding($false)))
kubectl create secret generic app-secrets --from-env-file=.env --dry-run=client -o yaml | kubectl apply -f -
kubectl get secret app-secrets   # Expected: DATA = 8

# 5. Apply ConfigMap + run DB migration Job
kubectl apply -f infra/k8s/configmap.yaml
(Get-Content infra/k8s/migration-job.yaml) -replace '\$\{AWS_ACCOUNT_ID\}', $AWS_ACCOUNT_ID | kubectl apply -f -
kubectl wait --for=condition=complete job/db-migrate --timeout=120s
kubectl delete job db-migrate --ignore-not-found

# 6. Deploy all 5 API services, 2 Celery workers & HPA
"gateway.yaml","webhook.yaml","webhook-worker.yaml","orchestrator.yaml","reviewer.yaml","learner.yaml","learner-worker.yaml" | ForEach-Object {
  (Get-Content "infra/k8s/$_") -replace '\$\{AWS_ACCOUNT_ID\}', $AWS_ACCOUNT_ID | kubectl apply -f -
}
kubectl apply -f infra/k8s/hpa.yaml

# 7. (If using 3x t3.small — 11 pods/node = 33 max — leave room for Grafana & evaluate!)
kubectl patch hpa orchestrator-hpa --type=merge -p '{"spec":{"minReplicas":1}}'
kubectl scale deployment gateway webhook webhook-worker orchestrator reviewer learner --replicas=1

# 8. Install AWS Load Balancer Controller & create single public ALB Ingress
$VPC_ID = aws eks describe-cluster --name ai-code-reviewer --region us-east-1 --query "cluster.resourcesVpcConfig.vpcId" --output text
helm repo add eks https://aws.github.io/eks-charts
helm repo update
helm install aws-load-balancer-controller eks/aws-load-balancer-controller `
  -n kube-system --set clusterName=ai-code-reviewer --set serviceAccount.create=true `
  --set region=us-east-1 --set vpcId=$VPC_ID
kubectl rollout status deployment/aws-load-balancer-controller -n kube-system --timeout=120s
kubectl apply -f infra/k8s/ingress.yaml

# 9. Print your REAL public ALB address (do NOT copy literal "<ALB_ADDRESS>"!) & test /health
$ALB = kubectl get ingress gateway-ingress -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
echo "Webhook URL: http://$ALB/webhook/github"
Invoke-RestMethod -Uri "http://$ALB/health"   # Expected: status : ok
```

**Final 2 clicks in GitHub to go live:**
1. **GitHub App → General → Webhook URL:** paste the printed **`http://<ALB>/webhook/github`** *(MUST be `http://`, **NOT** `https://`!)* → **Save changes**.
2. **GitHub App → Permissions & events → Subscribe to events:** confirm **`Pull request`** is checked → **Save changes**.
3. Open a fresh PR in a repo where the app is installed → inline comments appear in 30–60s!

*(Tip: if you updated `app-secrets` **after** pods were already running, run `kubectl rollout restart deployment` so running pods reload the new values.)*

---

## Progress Tracker

| Phase | Description | Status |
|---|---|---|
| Phase 1 | Accounts You Need | `[ ]` |
| Phase 2 | Install CLI Tools (Windows) | `[ ]` |
| Phase 3 | AWS Account Setup (Profile + GitHub OIDC Role) | `[ ]` |
| Phase 4 | GitHub Repository & Push Verification | `[ ]` |
| Phase 5 | Create GitHub App & Collect Keys | `[ ]` |
| Phase 6 | Langfuse Setup | `[ ]` |
| Phase 7 | OpenAI API Key | `[ ]` |
| Phase 8 | Provision AWS Infrastructure with Terraform | `[ ]` |
| Phase 9 | Configure GitHub Repository Secrets (3 Secrets) | `[ ]` |
| Phase 10 | First Build via GitHub Actions (Images to ECR) | `[ ]` |
| Phase 11 | Connect `kubectl` to EKS | `[ ]` |
| Phase 12 | Store Secrets in Infisical & Push to EKS (`app-secrets`) | `[ ]` |
| Phase 13 | Apply Kubernetes Manifests & AWS ALB Controller | `[ ]` |
| Phase 14 | Re-run CI/CD `deploy` Jobs (Sync exact `$GITHUB_SHA`) | `[ ]` |
| Phase 15 | Set Up Prometheus & Grafana Monitoring | `[ ]` |
| Phase 16 | Verify Langfuse Tracing | `[ ]` |
| Phase 17 | Update GitHub App Webhook URL | `[ ]` |
| Phase 18 | End-to-End Pull Request Test | `[ ]` |
| Phase 19 | Weekly RAGAS Evaluation & Health Checks | `[ ]` |
| Phase 20 | Teardown & Clean Shutdown (Zero Leftover Bills) | `[ ]` |

---

## Table of Contents

1. [What This System Does](#1-what-this-system-does)
2. [Architecture Overview](#2-architecture-overview)
3. [What Changed From `CODE/README.md`](#3-what-changed-from-codereadme)
4. [Your Machine Requirements](#4-your-machine-requirements)
5. [Phase 1 — Accounts You Need](#5-phase-1--accounts-you-need)
6. [Phase 2 — Install CLI Tools on Windows](#6-phase-2--install-cli-tools-on-windows)
7. [Phase 3 — AWS Account Setup](#7-phase-3--aws-account-setup)
8. [Phase 4 — GitHub Repository Setup](#8-phase-4--github-repository-setup)
9. [Phase 5 — Create GitHub App](#9-phase-5--create-github-app)
10. [Phase 6 — Langfuse Setup](#10-phase-6--langfuse-setup)
11. [Phase 7 — OpenAI API Key](#11-phase-7--openai-api-key)
12. [Phase 8 — Provision AWS Infrastructure with Terraform](#12-phase-8--provision-aws-infrastructure-with-terraform)
13. [Phase 9 — Configure GitHub Repository Secrets](#13-phase-9--configure-github-repository-secrets)
14. [Phase 10 — First Build via GitHub Actions](#14-phase-10--first-build-via-github-actions)
15. [Phase 11 — Connect `kubectl` to EKS](#15-phase-11--connect-kubectl-to-eks)
16. [Phase 12 — Set Up Infisical & Push `app-secrets` to EKS](#16-phase-12--set-up-infisical--push-app-secrets-to-eks)
17. [Phase 13 — Apply Kubernetes Manifests & ALB Controller](#17-phase-13--apply-kubernetes-manifests--alb-controller)
18. [Phase 14 — Re-run CI/CD `deploy` Jobs](#18-phase-14--re-run-cicd-deploy-jobs)
19. [Phase 15 — Set Up Prometheus & Grafana](#19-phase-15--set-up-prometheus--grafana)
20. [Phase 16 — Verify Langfuse Tracing](#20-phase-16--verify-langfuse-tracing)
21. [Phase 17 — Update GitHub App Webhook URL](#21-phase-17--update-github-app-webhook-url)
22. [Phase 18 — End-to-End Pull Request Test](#22-phase-18--end-to-end-pull-request-test)
23. [Phase 19 — Accessing Dashboards, Logs & Weekly RAGAS Evaluation](#23-phase-19--accessing-dashboards-logs--weekly-ragas-evaluation)
24. [How to Check If Everything Is Healthy](#24-how-to-check-if-everything-is-healthy)
25. [Troubleshooting](#25-troubleshooting)
26. [Cost Estimate](#26-cost-estimate)
27. [Quick Reference Card](#27-quick-reference-card)
28. [Phase 20 — Teardown & Complete Cleanup (Correct Order)](#28-phase-20--teardown--complete-cleanup-correct-order)

---

## 1. What This System Does

When a developer opens or updates a Pull Request on any GitHub repository where your GitHub App is installed:

1. GitHub sends a signed webhook (`POST /webhook/github`) to your public AWS Application Load Balancer (ALB).
2. **`gateway`** (`:8000`) verifies GitHub's HMAC-SHA256 signature on the raw request bytes and forwards valid requests to `webhook`.
3. **`webhook`** (`:8001`) filters PR events, checks PostgreSQL to prevent duplicate reviews of the same `head_sha`, saves a `pending` row, queues a lightweight job in Redis (`webhook` queue), and replies `202 Accepted` immediately (`gateway` replies `200 OK` to GitHub).
4. **`webhook-worker`** pops the job from Redis via `BRPOP` and calls `orchestrator:8002/analyze`.
5. **`orchestrator`** (`:8002`) authenticates as your GitHub App, downloads the real git diff, queries the top 10 learned team patterns from PostgreSQL, and runs **4 parallel LangGraph AI agents** on `gpt-4o-mini`:
   * **`static_analysis`** — complexity, unused variables, naming
   * **`security`** — OWASP Top 10, hardcoded secrets, SQL injection
   * **`style`** — formatting, readability, **plus learned repo patterns**
   * **`architecture`** — separation of concerns, error handling, dependency usage
6. `orchestrator` merges/deduplicates findings, saves them in PostgreSQL (`findings`), and forwards them to **`reviewer`** (`:8003/post-review`).
7. **`reviewer`** posts summary + inline comments (`side: "RIGHT"`) on GitHub (falling back to summary-only if GitHub returns `422`) and marks the PR `reviewed`.
8. When the PR is **merged**, `webhook` sends a job to the separate **`learning`** Redis queue $\rightarrow$ **`learner-worker`** $\rightarrow$ **`learner`** (`:8004/learn`) upserts `warning`/`error` findings into `patterns` so future Style reviews improve automatically.

---

## 2. Architecture Overview

```text
GitHub Webhook (metadata only)
    │
    ▼
AWS Application Load Balancer (ALB, port 80 -> target-type: ip)
    │
    ▼
gateway (:8000, 2 replicas)          <- verifies HMAC-SHA256 signature (no DB/Redis creds)
    │  POST /events
    ▼
webhook (:8001, 2 replicas)          <- filters events, deduplicates head_sha, writes RDS, replies 202
    │  LPUSH "webhook" (~500B IDs)
    ▼
ElastiCache Redis 7.0 (:6379)        <- fast RAM queues: "webhook" & "learning"
    │  BRPOP -Q webhook
    ▼
webhook-worker (2 replicas)          <- Celery worker calling orchestrator:8002/analyze
    │
    ▼
orchestrator (:8002, HPA 2-6 pods)   <- fetches diff, reads top 10 patterns, runs 4 parallel agents:
    ├── static_analysis  ─┐
    ├── security          ├── parallel LangGraph fan-out (gpt-4o-mini + Langfuse)
    ├── style             │
    └── architecture     ─┘
    │  merge_node -> save `findings` -> POST /post-review
    ▼
reviewer (:8003, 2 replicas)         <- posts PR review comments (422 summary fallback), marks `reviewed`

[On PR Merge: action == "closed" && merged == true]
webhook ──(LPUSH "learning")──▶ learner-worker (1 replica) ──▶ learner (:8004, 2 replicas) ──▶ `patterns` upsert

Supporting Infrastructure:
- AWS EKS v1.32          : 3x t3.small nodes (Free Plan eligible; 13 always-running app/worker Pods)
- AWS RDS PostgreSQL 15  : db.t3.micro, 20 GB SSD (`pull_requests`, `findings`, `patterns`)
- AWS ElastiCache Redis  : cache.t3.micro (0.5 GB RAM)
- AWS ECR (6 repos)      : gateway, webhook, orchestrator, reviewer, learner, evaluate
- AWS S3                 : ai-code-reviewer-reports-<AWS_ACCOUNT_ID> bucket
- Infisical              : central vault for all 8 runtime secrets (pushed to EKS `app-secrets`)
- GitHub Actions (OIDC)  : reusable CI/CD (`service-ci.yml`) + weekly RAGAS eval (`evaluate.yml`)
- Langfuse + Prometheus + Grafana : LLM tracing & HTTP metrics dashboards
```

---

## 3. What Changed From `CODE/README.md`

| Area | Old `CODE/README.md` | Current Repo (`deploy the project.md`) |
|---|---|---|
| **GitHub Repo Name** | `YOUR_USERNAME/ai-code-reviewer` / `data-guru0/...` | **`Shivanshvyas1729/GitHub-PR-Code-Reviewer`** |
| **Secrets & `REDIS_URL`** | Real secrets in `secret.yaml` + `REDIS_URL` inside `configmap.yaml` | All **8 runtime secrets (incl. `REDIS_URL`)** live in **Infisical (`prod`)** $\rightarrow$ pushed via CLI to EKS `app-secrets`; `secret.yaml` & `secrets.example.md` are safe templates |
| **ECR Account ID in K8s** | Hardcoded 12-digit ID in 8 YAML files | Parameterized as **`${AWS_ACCOUNT_ID}`** in all 8 YAML files (substituted at apply time) |
| **Dockerfiles & Linux CI** | Lowercase `dockerfile`, `--user` in `gateway` | Capital **`Dockerfile`** everywhere; `--user` removed from `gateway/Dockerfile` so `uvicorn` is on `$PATH` |
| **CI/CD Pipelines** | Fake `deploy.txt` pushes to re-trigger deploys | Reusable [service-ci.yml](./.github/workflows/service-ci.yml) + **`extra_deployment`** (`webhook-worker`, `learner-worker`) + `db/**` trigger on `webhook.yml`; just click **Re-run failed jobs** after K8s setup |
| **Load Balancers** | Mentioned `gateway-lb` testing Service | `gateway-lb` commented out in [gateway.yaml](./infra/k8s/gateway.yaml) (prevents double AWS LB bills) |
| **App Pod Count** | Listed `12` Pods (missed 1 `webhook-worker`) | **`13` running Pods** (`webhook-worker` has `replicas: 2`) |
| **EKS Version & ECR** | `v1.29.x`, listed 5 ECR repos | **EKS `1.32`**, **6 ECR repos** (5 services + `evaluate`) |
| **Shell Commands** | Mixed CMD `^` / Bash `\` & `D:\MAJOR PROJECT...` paths | Clean **Windows PowerShell** commands from repo root |
| **`DATABASE_URL` Note** | Contradictory note saying GitHub Secrets held a different `DATABASE_URL` | One `DATABASE_URL` (`postgresql+asyncpg://...`) in Infisical; [scripts/evaluate.py](./scripts/evaluate.py) strips `+asyncpg` automatically for `psycopg2` |
| **Teardown** | Duplicated across Phases 25 & 26 | Unified single teardown section in the exact safe order |

---

## 4. Your Machine Requirements

You run CLI commands from your Windows machine; **all application containers, PostgreSQL, and Redis run on AWS** (and **GitHub Actions builds all Docker images** on Ubuntu runners).

* Windows 10 or 11
* 4 GB RAM minimum (8 GB recommended)
* 5 GB free disk space
* Stable internet connection

---

## 5. Phase 1 — Accounts You Need

Create these accounts before starting:

### 5.1 AWS Account
1. Go to https://aws.amazon.com $\rightarrow$ **Create an AWS Account**.
2. Complete email, payment method, and phone verification.
3. Pick **Basic support** (free) and log in at https://console.aws.amazon.com.

### 5.2 GitHub Account
1. Go to https://github.com and sign in/up as `Shivanshvyas1729` (or your fork owner).

### 5.3 OpenAI Account
1. Go to https://platform.openai.com.
2. Under **Billing**, add a payment method and load at least **\$10** credits (used for `gpt-4o-mini` reviews and RAGAS evals).
3. Under **Billing $\rightarrow$ Usage limits**, set a monthly cap (e.g., **\$20**) to avoid surprises.

### 5.4 Langfuse Account (Free Tier)
1. Go to https://langfuse.com $\rightarrow$ **Get Started Free**.
2. Create a project named `ai-code-reviewer`.
3. **Save your region** from your browser URL bar after logging in:
   * `us.cloud.langfuse.com` $\rightarrow$ **US region** (`https://us.cloud.langfuse.com`)
   * `cloud.langfuse.com` $\rightarrow$ **EU region** (`https://cloud.langfuse.com`)

### 5.5 Infisical Account (Free Tier — Replaces `secret.yaml`!)
1. Go to https://app.infisical.com and sign up (free).
2. Create a new project named **`ai-code-reviewer`**.
3. Open its **`prod`** environment (you will paste all 8 runtime secrets there in Phase 12).

---

## 6. Phase 2 — Install CLI Tools on Windows

Install these **6 CLI tools** (open PowerShell as Administrator when installing/moving binaries to `PATH` or use `winget`):

| Tool | Download / Install | Why Needed |
|---|---|---|
| **AWS CLI v2** | https://docs.aws.amazon.com/cli/latest/userguide/install-cliv2-windows.html | Connects `kubectl` to EKS & checks AWS resources |
| **Terraform** | https://developer.hashicorp.com/terraform/install (Windows AMD64) | Provisions VPC, EKS, RDS, Redis, ECR, S3, IAM |
| **kubectl** | https://kubernetes.io/docs/tasks/tools/install-kubectl-windows/ | Applies manifests, checks Pods/logs, pushes `app-secrets` |
| **Git** | https://git-scm.com/download/win | Commits/pushes code to trigger GitHub Actions |
| **Helm** | https://helm.sh/docs/intro/install/ (windows-amd64) | Installs AWS Load Balancer Controller, Prometheus & Grafana |
| **Infisical CLI** | https://infisical.com/docs/cli/overview (`winget install infisical.infisical` or Scoop/binary) | Downloads secrets from Infisical cleanly into `.env` |

### Verify All 6 Tools in a Fresh PowerShell Window
```powershell
aws --version
terraform --version
kubectl version --client
git --version
helm version
infisical --version
```
* **Expected Output:** Every command prints a version string without errors:
  ```text
  aws-cli/2.x.x Python/3.x.x Windows/...
  Terraform v1.x.x
  Client Version: v1.x.x
  git version 2.x.x.windows.x
  version.BuildInfo{Version:"v3.x.x", ...}
  infisical version 0.x.x
  ```
* **Replace / Save:** Nothing to save. Reopen PowerShell or check Windows `PATH` if any command fails.

---

## 7. Phase 3 — AWS Account Setup

### 7.1 Create an IAM User for Local CLI Access
1. AWS Console $\rightarrow$ **IAM** $\rightarrow$ **Users** $\rightarrow$ **Create user**.
2. Username: `github_code_reviewer` (or `ai-reviewer-deployer`) $\rightarrow$ **Next**.
3. Select **Attach policies directly** $\rightarrow$ check **`AdministratorAccess`** $\rightarrow$ **Next** $\rightarrow$ **Create user**.
4. Click the user $\rightarrow$ **Security credentials** tab $\rightarrow$ **Create access key** $\rightarrow$ **Command Line Interface (CLI)** $\rightarrow$ confirm $\rightarrow$ **Create access key**.
5. **Save immediately:** Copy the **Access Key ID** (`AKIA...`, 20 chars) and **Secret Access Key** (40 chars) — AWS never shows the Secret Key again.

### 7.2 Configure a Named AWS CLI Profile
*(See [docs_personal/aws_profiling.md](./docs_personal/aws_profiling.md) for the full profile cheat sheet.)*

```powershell
aws configure --profile github_code_reviewer
```
Answer the 4 prompts:
```text
AWS Access Key ID [None]: <PASTE_YOUR_AKIA_ACCESS_KEY_ID>
AWS Secret Access Key [None]: <PASTE_YOUR_40_CHAR_SECRET_ACCESS_KEY>
Default region name [None]: us-east-1
Default output format [None]: json
```
Activate the profile in this PowerShell window and verify:
```powershell
$env:AWS_PROFILE = "github_code_reviewer"
aws sts get-caller-identity
```
* **Replace:** Change `"github_code_reviewer"` if you pick a different profile name. *(Remember: set `$env:AWS_PROFILE = "github_code_reviewer"` in every new PowerShell session before running `aws`, `terraform`, or `kubectl`.)*
* **Save:** Copy the **exact 12-digit `"Account"`** number $\rightarrow$ save as **`<AWS_ACCOUNT_ID>`** (always 12 digits!).
* **Expected Output:**
  ```json
  {
      "UserId": "AIDA...",
      "Account": "123456789012",
      "Arn": "arn:aws:iam::123456789012:user/github_code_reviewer"
  }
  ```

### 7.3 Create GitHub OIDC Identity Provider (One-Time per AWS Account)
Allows GitHub Actions to deploy to ECR & EKS **without storing permanent AWS keys in GitHub**.
1. AWS Console $\rightarrow$ **IAM** $\rightarrow$ **Identity providers** $\rightarrow$ **Add provider**. *(Skip if `token.actions.githubusercontent.com` is already listed.)*
2. Provider type: **OpenID Connect**
3. Provider URL: `https://token.actions.githubusercontent.com` $\rightarrow$ click **Get thumbprint**.
4. Audience: `sts.amazonaws.com` $\rightarrow$ click **Add provider**.
* **Expected Result:** `token.actions.githubusercontent.com` appears in the Identity providers list.

### 7.4 Create IAM Role for GitHub Actions (`github-actions-ai-reviewer`)
1. AWS Console $\rightarrow$ **IAM** $\rightarrow$ **Roles** $\rightarrow$ **Create role**.
2. Trusted entity type: **Web identity**
3. Identity provider: `token.actions.githubusercontent.com`
4. Audience: `sts.amazonaws.com`
5. Click **Next** / **Add condition** *(check Trust Policy condition after creation if the wizard skips it)*:
   * Operator: **`StringLike`**
   * Key: **`token.actions.githubusercontent.com:sub`**
   * Value: **`repo:Shivanshvyas1729/GitHub-PR-Code-Reviewer:*`** *(CRITICAL: must match your exact `git remote -v` repo name — and if GitHub sends its newer immutable ID format `repo:<OWNER>@<OWNER_ID>/<REPO>@<REPO_ID>:ref:refs/heads/main`, include that too; see the exact CloudTrail check & fix in [Troubleshooting](#25-troubleshooting)!)*
6. Permissions: attach **`AdministratorAccess`**.
7. Role name (**MUST match [infra/terraform/main.tf L93](./infra/terraform/main.tf#L93) exactly**): **`github-actions-ai-reviewer`**
8. Click **Create role**, then open it and copy the **ARN**.
* **Save:** Copy the ARN $\rightarrow$ save as **`<AWS_ROLE_ARN>`**:
  `arn:aws:iam::<AWS_ACCOUNT_ID>:role/github-actions-ai-reviewer`
* **Expected Result:** Role exists with **Trust relationships** showing `token.actions.githubusercontent.com` and condition matching your repo (`aud = sts.amazonaws.com`).
* **Cost & Teardown Note:** This role and the OIDC provider are created **outside Terraform**, cost **\$0/month**, and are **not deleted** by `terraform destroy` — so you only set them up once per AWS account.

---

## 8. Phase 4 — GitHub Repository Setup

Verify your repository remote matches `Shivanshvyas1729/GitHub-PR-Code-Reviewer`:
```powershell
git remote -v
```
* **Expected Output:**
  ```text
  origin  https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer.git (fetch)
  origin  https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer.git (push)
  ```
* **Note on Git Authentication:** If Git asks for a password on `git push`, create a Classic Personal Access Token (**GitHub $\rightarrow$ Settings $\rightarrow$ Developer settings $\rightarrow$ Tokens (classic)**, scopes: **`repo`** + **`workflow`**, starts with `ghp_...`, 40 chars total) and use it instead of your account password. **Do NOT put `ghp_...` into GitHub Secrets or Infisical.**
* **Note on Public-Safe Files:** [.gitignore](./.gitignore) keeps `.env`, `.env.*`, `*.pem`, `*.key`, `.terraform/`, `*.tfstate`, `*.tfstate.*`, and `*.tfvars` protected. [infra/k8s/secret.yaml](./infra/k8s/secret.yaml), [infra/k8s/configmap.yaml](./infra/k8s/configmap.yaml), and [secrets.example.md](./secrets.example.md) hold **placeholders only** and are safe to commit.

*(Do not push yet if you want to add GitHub Secrets in Phase 9 first so Phase 10 succeeds cleanly on the very first push!)*

---

## 9. Phase 5 — Create GitHub App

Your GitHub App lets `orchestrator` download PR diffs and lets `reviewer` post inline review comments using short-lived 1-hour installation tokens.

1. GitHub $\rightarrow$ Profile picture $\rightarrow$ **Settings** $\rightarrow$ **Developer settings** $\rightarrow$ **GitHub Apps** $\rightarrow$ **New GitHub App**.
2. Fill in:
   * **GitHub App name:** Globally unique name (e.g., `ai-code-reviewer-bot-1729`).
   * **Homepage URL:** `https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer`
   * **Webhook Active:** **Checked**
   * **Webhook URL:** `https://placeholder.com` *(you will replace this with your live ALB URL in Phase 17)*
   * **Webhook secret:** Invent a long random string $\rightarrow$ **Save as `<GITHUB_WEBHOOK_SECRET>`**.
3. **Repository permissions:**
   * **Contents:** `Read-only`
   * **Pull requests:** `Read and write`
   * Leave all others as `No access`.
4. **Subscribe to events (`Permissions & events` page — separate Save button!):**
   * Click **`Permissions & events`** in the left sidebar *(saving `General` does **NOT** save events!)*.
   * Check **`Pull request`** *(do NOT confuse with `Pull request review` or `Pull request review comment`)*.
   * Click the green **`Save changes`** button at the bottom of that page.
5. **Where can this GitHub App be installed?** Select **Any account** (or **Only on this account**).
6. Click **Create GitHub App**.
7. **Save `GITHUB_APP_ID`:** Copy the numeric **App ID** near the top (6–7 digits).
8. **Save `GITHUB_APP_PRIVATE_KEY`:** Scroll to **Private keys** $\rightarrow$ **Generate a private key** $\rightarrow$ a `.pem` file downloads. Open it in Notepad and keep the **entire file verbatim**, including **`-----BEGIN RSA PRIVATE KEY-----`**, all ~27 middle lines, and **`-----END RSA PRIVATE KEY-----`**.
9. **Install App:** Left sidebar $\rightarrow$ **Install App** $\rightarrow$ **Install** on your account $\rightarrow$ **Only select repositories** $\rightarrow$ pick the test repository you want reviewed (you can add more repos later).
   * *(Later check `https://github.com/settings/installations/<INSTALLATION_ID>` anytime to verify your repo is listed and no yellow "Accept new permissions" banner is pending.)*

---

## 10. Phase 6 — Langfuse Setup

Langfuse is already wired into [services/orchestrator/graph.py](./services/orchestrator/graph.py#L5-L8) via `from langfuse.openai import OpenAI`.

1. Open your Langfuse project `ai-code-reviewer` $\rightarrow$ **Settings** $\rightarrow$ **API Keys** $\rightarrow$ **Create new API key**.
2. **Save both keys:**
   * **`LANGFUSE_PUBLIC_KEY`:** starts with `pk-lf-...`
   * **`LANGFUSE_SECRET_KEY`:** starts with `sk-lf-...`
   * **`LANGFUSE_HOST`:** `https://us.cloud.langfuse.com` (US) or `https://cloud.langfuse.com` (EU)
   *(Note: This repo reads **`LANGFUSE_HOST`**, not `LANGFUSE_BASE_URL`.)*

---

## 11. Phase 7 — OpenAI API Key

1. Open https://platform.openai.com $\rightarrow$ Profile icon $\rightarrow$ **API keys** $\rightarrow$ **Create new secret key**.
2. Name: `ai-code-reviewer` $\rightarrow$ **Create secret key**.
3. **Save:** Copy the key starting with `sk-proj-...` $\rightarrow$ **`<OPENAI_API_KEY>`**.

---

## 12. Phase 8 — Provision AWS Infrastructure with Terraform

*(Make sure `$env:AWS_PROFILE = "github_code_reviewer"` is active in this PowerShell window.)*

### 8.1 Navigate to `infra/terraform` and Initialize
```powershell
cd infra/terraform
terraform init
```
* **Expected Output:** `Terraform has been successfully initialized!`

### 8.2 Preview Changes (`terraform plan`)
```powershell
terraform plan -var="cluster_name=ai-code-reviewer" -var="db_password=YourStrongPassword123!" -var="environment=production"
```
* **Replace:** Swap `YourStrongPassword123!` with **your own private strong password** (avoid `@`, `/`, `:` so `DATABASE_URL` parses cleanly without URL encoding).
* **Save:** Save that exact **`<YOUR_DB_PASSWORD>`** — needed for `DATABASE_URL` (Phase 12) and `terraform destroy` (Phase 20).
* **Expected Output:** Lists planned VPC (2 AZs), EKS v1.32 cluster (`3x t3.small` nodes, `min=2 / desired=3 / max=5`), RDS PostgreSQL 15 (`db.t3.micro`), ElastiCache Redis 7.0 (`cache.t3.micro`), S3 bucket (`ai-code-reviewer-reports-<AWS_ACCOUNT_ID>`), **6 ECR repos** (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`, `evaluate`), Security Groups, and LBC IAM policy. Ends with `Plan: <N> to add, 0 to change, 0 to destroy.`
* **AWS Free Plan & S3 Naming Notes (Already Applied in [infra/terraform/main.tf](./infra/terraform/main.tf)):**
  * **EKS nodes (`3x t3.small`):** New AWS Free Plan accounts reject `t3.medium` with `The specified instance type is not eligible for Free Tier`. Three `t3.small` nodes (2 vCPU / 2 GiB RAM each, ~1.37 GiB allocatable, max 11 pods/node) fit all 13 app pods + `coredns` + `aws-load-balancer-controller` at ~\$46/mo. RAM headroom is tight — if you later add Prometheus/Grafana or see `Pending`/`OOMKilled` pods, bump `desired_size = 4` (or switch to `2x m7i-flex.large`, which is also Free Tier eligible at 8 GiB RAM each).
  * **S3 bucket (`ai-code-reviewer-reports-<AWS_ACCOUNT_ID>`):** S3 bucket names are globally unique across all AWS accounts. Appending `data.aws_caller_identity.current.account_id` prevents `409 BucketAlreadyExists`.

### 8.3 Create All AWS Resources (`terraform apply`) — Takes 15–25 Minutes
```powershell
terraform apply -var="cluster_name=ai-code-reviewer" -var="db_password=YourStrongPassword123!" -var="environment=production"
```
* **Prompt:** Type `yes` and press Enter.
* **Expected Output:** `Apply complete! Resources: <N> added, 0 changed, 0 destroyed.`

### 8.4 Print & Save Terraform Outputs
```powershell
terraform output
cd ../..
```
* **Expected Output (example format):**
  ```text
  ecr_gateway_url      = "123456789012.dkr.ecr.us-east-1.amazonaws.com/gateway"
  ecr_learner_url      = "123456789012.dkr.ecr.us-east-1.amazonaws.com/learner"
  ecr_orchestrator_url = "123456789012.dkr.ecr.us-east-1.amazonaws.com/orchestrator"
  ecr_reviewer_url     = "123456789012.dkr.ecr.us-east-1.amazonaws.com/reviewer"
  ecr_webhook_url      = "123456789012.dkr.ecr.us-east-1.amazonaws.com/webhook"
  eks_cluster_endpoint = "https://XXXXX.gr7.us-east-1.eks.amazonaws.com"
  rds_endpoint         = "ai-code-reviewer-postgres.XXXX.us-east-1.rds.amazonaws.com:5432"
  redis_endpoint       = "ai-code-reviewer-redis.XXXX.cache.amazonaws.com:6379"
  ```
* **Save:** Copy **`rds_endpoint`** (with `:5432`) and **`redis_endpoint`** (with `:6379`) for Phase 12. *(Note: the 6th ECR repo `evaluate` is used automatically by [evaluate.yml](./.github/workflows/evaluate.yml).)*

---

## 13. Phase 9 — Configure GitHub Repository Secrets

Go to: **https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer $\rightarrow$ Settings $\rightarrow$ Secrets and variables $\rightarrow$ Actions $\rightarrow$ New repository secret**

Add **exactly these 3 secrets** (verified directly against [.github/workflows/service-ci.yml](./.github/workflows/service-ci.yml) and [.github/workflows/evaluate.yml](./.github/workflows/evaluate.yml)):

| Secret Name (Exact) | Value to Paste |
|---|---|
| `AWS_ACCOUNT_ID` | Your **12-digit** `<AWS_ACCOUNT_ID>` from Phase 3.2 |
| `AWS_ROLE_ARN` | `<AWS_ROLE_ARN>` from Phase 3.4 (`arn:aws:iam::<ID>:role/github-actions-ai-reviewer`) |
| `EKS_CLUSTER_NAME` | `ai-code-reviewer` |

* **Expected Result:** Under **Repository secrets**, you see `AWS_ACCOUNT_ID`, `AWS_ROLE_ARN`, and `EKS_CLUSTER_NAME`.
* **What does NOT go here:** `OPENAI_API_KEY`, `DATABASE_URL`, `REDIS_URL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, and `GITHUB_WEBHOOK_SECRET` all go **only into Infisical** (Phase 12). *(GitHub even blocks custom secret names starting with `GITHUB_`.)*

---

## 14. Phase 10 — First Build via GitHub Actions

### How Your CI/CD Pipelines Work
All 5 thin callers invoke reusable [.github/workflows/service-ci.yml](./.github/workflows/service-ci.yml) with `secrets: inherit`:

| Caller File | Path Trigger(s) | `extra_deployment` |
|---|---|---|
| [gateway.yml](./.github/workflows/gateway.yml) | `services/gateway/**` | *(none)* |
| [webhook.yml](./.github/workflows/webhook.yml) | `services/webhook/**`, **`db/**`** | **`webhook-worker`** |
| [orchestrator.yml](./.github/workflows/orchestrator.yml) | `services/orchestrator/**` | *(none)* |
| [reviewer.yml](./.github/workflows/reviewer.yml) | `services/reviewer/**` | *(none)* |
| [learner.yml](./.github/workflows/learner.yml) | `services/learner/**` | **`learner-worker`** |

Each workflow runs 3 sequential jobs on fresh Ubuntu runners: **`test`** $\rightarrow$ **`build-and-push`** (`main` only, OIDC + `amazon-ecr-login@v2` + build from root `.` + push `:$GITHUB_SHA` & `:latest`) $\rightarrow$ **`deploy`** (`main` only, `kubectl set image` on service + worker).

### Push Your Code to `main`
```powershell
git status
git add .
git status
git commit -m "chore: updated CI/CD, infisical config, and parameterized k8s manifests"
git push -u origin main
```
* **Check before committing:** Confirm `.env`, `*.pem`, `*.tfstate`, and `*.tfvars` do **NOT** appear in `git status`.
* **Expected Output (`git push`):** `To https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer.git ... main -> main`
* **Expected Result in GitHub $\rightarrow$ Actions Tab (~3–5 mins):**
  * **All 5 workflows start automatically.**
  * **Job 1 — `test` (~1–2 mins):** Sets up Python 3.11, installs `requirements.txt` for that service, runs `pytest` if `tests/` exists $\rightarrow$ **Green checkmark**
  * **Job 2 — `build-and-push` (~3–5 mins):** Authenticates via OIDC + ECR login, builds Docker image from repo root `.`, pushes `:$GITHUB_SHA` and `:latest` $\rightarrow$ **Green checkmark**
  * **Job 3 — `deploy` (~1 min):** Updates kubeconfig and runs `kubectl set image` $\rightarrow$ **Expected RED X on this first run** (`Error from server (NotFound): deployments.apps "..." not found`) because the Kubernetes Deployments haven't been applied to EKS yet. We fix that cleanly in Phase 13 and re-run `deploy` in Phase 14!

### *(Optional)* Force-Trigger All 5 Pipelines (`deploy.txt`)
Your 5 caller workflows do not have `workflow_dispatch:`, so they only run when matching paths change on `main`. If any service did **not** trigger above (or you want to force-run all 5 pipelines without changing real code), create/increment a dummy `deploy.txt` file in each service:

```powershell
"gateway","webhook","orchestrator","reviewer","learner" | ForEach-Object { Set-Content "services\$_\deploy.txt" "1" }
git add services/
git commit -m "deploy: trigger initial deployment for all services"
git push origin main
```
* *(Change `"1"` to `"2"`, `"3"`, etc. each time you want a fresh trigger later.)*
* *(CMD equivalent: `for %s in (gateway webhook orchestrator reviewer learner) do echo 1 > services\%s\deploy.txt`)*

### *(Optional Checkpoint)* Confirm Phase 10 Worked Before Moving On
Verify all 5 Docker images actually landed in AWS ECR (if any repo prints empty/error, that service's `build-and-push` broke — inspect its failed step in GitHub Actions before continuing):
```powershell
"gateway","webhook","orchestrator","reviewer","learner" | ForEach-Object {
  Write-Host "--- $_ ---"
  aws ecr list-images --repository-name $_ --query "imageIds[].imageTag" --output text
}
```
* **Expected Output:** Each service prints **`latest`** and a 40-character commit SHA.

---

## 15. Phase 11 — Connect `kubectl` to EKS

```powershell
aws eks update-kubeconfig --name ai-code-reviewer --region us-east-1
kubectl get nodes
```
* **Expected Output:**
  * `Updated context arn:aws:eks:us-east-1:<AWS_ACCOUNT_ID>:cluster/ai-code-reviewer in C:\Users\<You>\.kube\config`
  * Three `t3.small` nodes with **`STATUS = Ready`** (`v1.32.x`):
    ```text
    NAME                          STATUS   ROLES    AGE   VERSION
    ip-10-0-1-xxx.ec2.internal    Ready    <none>   5m    v1.32.x
    ip-10-0-2-xxx.ec2.internal    Ready    <none>   5m    v1.32.x
    ip-10-0-1-yyy.ec2.internal    Ready    <none>   5m    v1.32.x
    ```
* If `NotReady`, wait 2–3 minutes and run `kubectl get nodes` again.
* If you see `no server found` or `connection refused`, check `$env:AWS_PROFILE = "github_code_reviewer"` and run `aws sts get-caller-identity` before continuing.

---

## 16. Phase 12 — Set Up Infisical & Push `app-secrets` to EKS

This replaces editing `infra/k8s/secret.yaml` manually — **no Helm or Operator install required** (your shortest, cleanest approach!).

### 16.1 Add All 8 Keys in Infisical Dashboard (`prod` environment)
Open your `ai-code-reviewer` project in Infisical $\rightarrow$ **`prod`** environment $\rightarrow$ add these **exact 8 keys**:

| Key Name (Exact) | Value to Enter | Where It Comes From |
|---|---|---|
| `GITHUB_WEBHOOK_SECRET` | `<GITHUB_WEBHOOK_SECRET>` | Random secret you invented in Phase 5 |
| `GITHUB_APP_ID` | Numeric App ID | GitHub App settings page (Phase 5) |
| `GITHUB_APP_PRIVATE_KEY` | Full `.pem` file contents (`-----BEGIN RSA PRIVATE KEY-----` ... `-----END RSA PRIVATE KEY-----`) | Downloaded `.pem` key in Phase 5 |
| `OPENAI_API_KEY` | `sk-proj-...` | OpenAI Platform API keys (Phase 7) |
| `LANGFUSE_PUBLIC_KEY` | `pk-lf-...` | Langfuse project settings (Phase 6) |
| `LANGFUSE_SECRET_KEY` | `sk-lf-...` | Langfuse project settings (Phase 6) |
| `DATABASE_URL` | `postgresql+asyncpg://dbadmin:<YOUR_DB_PASSWORD>@<rds_endpoint>/codereviewer` | Built from your `terraform apply` `db_password` + `terraform output rds_endpoint` (Phase 8.3–8.4) |
| `REDIS_URL` | `redis://<redis_endpoint>/0` | Built from `terraform output redis_endpoint` (Phase 8.4) |

#### Where `DATABASE_URL` and `REDIS_URL` Come From (Exact Steps)

Both endpoints are generated by AWS **after** `terraform apply` finishes (Phase 8.3). Re-print them anytime from `infra/terraform`:

```powershell
cd infra/terraform
terraform output rds_endpoint
terraform output redis_endpoint
cd ../..
```
* **Expected Output (example format):**
  ```text
  "ai-code-reviewer-postgres.abc123.us-east-1.rds.amazonaws.com:5432"
  "ai-code-reviewer-redis.abc123.0001.use1.cache.amazonaws.com:6379"
  ```
* *(Backup — AWS Console:)*
  * **RDS endpoint:** AWS Console $\rightarrow$ **RDS** $\rightarrow$ **Databases** $\rightarrow$ `ai-code-reviewer-postgres` $\rightarrow$ **Connectivity & security** $\rightarrow$ copy **Endpoint** + `:5432`.
  * **Redis endpoint:** AWS Console $\rightarrow$ **ElastiCache** $\rightarrow$ **Redis caches** $\rightarrow$ `ai-code-reviewer-redis` $\rightarrow$ copy **Primary endpoint** + `:6379`.

#### How to Build `DATABASE_URL`
Look at the `terraform apply` command you ran in Phase 8.3:
```powershell
terraform apply -var="cluster_name=ai-code-reviewer" -var="db_password=YourStrongPassword123!" -var="environment=production"
```
Every part of `DATABASE_URL` maps directly to [infra/terraform/main.tf](./infra/terraform/main.tf#L229-L231) and your Terraform output:

| Part | Value | Source |
|---|---|---|
| Driver prefix | `postgresql+asyncpg://` | Required by FastAPI async SQLAlchemy ([scripts/evaluate.py](./scripts/evaluate.py#L22) strips `+asyncpg` automatically for `psycopg2`) |
| Username | `dbadmin` | Hardcoded in [infra/terraform/main.tf](./infra/terraform/main.tf#L230) |
| Password | `YourStrongPassword123!` *(e.g.)* | The exact value you passed to `-var="db_password=..."` in `terraform apply` |
| Host & port | `<rds_endpoint>` *(keeps `:5432`)* | `terraform output rds_endpoint` (Phase 8.4) |
| Database name | `/codereviewer` | Hardcoded in [infra/terraform/main.tf](./infra/terraform/main.tf#L229) |

* **Example `DATABASE_URL` (using the `terraform apply` example password above):**
  ```text
  postgresql+asyncpg://dbadmin:YourStrongPassword123!@ai-code-reviewer-postgres.abc123.us-east-1.rds.amazonaws.com:5432/codereviewer
  ```
  > Avoid `@`, `/`, or `:` inside `db_password`, or URL-encode them (e.g. `@` $\rightarrow$ `%40`) so the connection string parses properly.

#### How to Build `REDIS_URL`
This Terraform setup creates an internal VPC-only ElastiCache Redis 7.0 cluster with **no password/AUTH token**, so you only need the prefix, endpoint (with `:6379`), and database index `/0`:

| Part | Value | Source |
|---|---|---|
| Prefix | `redis://` | Standard unencrypted in-VPC Redis protocol |
| Host & port | `<redis_endpoint>` *(keeps `:6379`)* | `terraform output redis_endpoint` (Phase 8.4) |
| DB index | `/0` | Default Redis database index used by Celery queues (`webhook`, `learning`) |

* **Example `REDIS_URL`:**
  ```text
  redis://ai-code-reviewer-redis.abc123.0001.use1.cache.amazonaws.com:6379/0
  ```

### 16.2 Option A (Recommended) — Infisical CLI $\rightarrow$ Push `app-secrets` to EKS
```powershell
infisical login
infisical init

# Write UTF-8 without BOM (avoids Windows PowerShell 5.1 `>` UTF-16 encoding issues)
$envContent = (infisical export --env=prod --format=dotenv) -join "`n"
[System.IO.File]::WriteAllText("$PWD\.env", $envContent, (New-Object System.Text.UTF8Encoding($false)))

kubectl create secret generic app-secrets --from-env-file=.env --dry-run=client -o yaml | kubectl apply -f -
kubectl get secret app-secrets
```
* **Interactive step:** `infisical init` asks you to select your Infisical project from a menu.
* **Expected Output:**
  * `secret/app-secrets created` (or `configured`)
  * `kubectl get secret app-secrets` shows **`DATA = 8`**:
    ```text
    NAME          TYPE     DATA   AGE
    app-secrets   Opaque   8      5s
    ```
* **Optional cleanup:** `.env` is already gitignored, or delete it anytime with `Remove-Item .env` (EKS keeps its own copy in `etcd`).
* **Whenever you rotate a secret later:** Update it in Infisical $\rightarrow$ re-run the export + `kubectl create secret ... | kubectl apply -f -` commands above $\rightarrow$ run `kubectl rollout restart deployment`.

### 16.3 Option B (Quick Verification Only) — Skip Infisical & Push Manually via `kubectl`
Use this if you want to verify your EKS deployment right away without setting up Infisical yet. **Do NOT edit `infra/k8s/secret.yaml`** (it is tracked in Git) — create `app-secrets` directly from PowerShell using `--from-literal` + `--from-file` for the multi-line `.pem` key:

```powershell
kubectl create secret generic app-secrets `
  --from-literal=GITHUB_WEBHOOK_SECRET="<GITHUB_WEBHOOK_SECRET>" `
  --from-literal=GITHUB_APP_ID="<GITHUB_APP_ID>" `
  --from-file=GITHUB_APP_PRIVATE_KEY="C:\path\to\your-github-app.pem" `
  --from-literal=OPENAI_API_KEY="sk-proj-<YOUR_OPENAI_KEY>" `
  --from-literal=LANGFUSE_PUBLIC_KEY="pk-lf-<YOUR_LANGFUSE_PUBLIC_KEY>" `
  --from-literal=LANGFUSE_SECRET_KEY="sk-lf-<YOUR_LANGFUSE_SECRET_KEY>" `
  --from-literal=DATABASE_URL="postgresql+asyncpg://dbadmin:YourStrongPassword123!@<rds_endpoint>/codereviewer" `
  --from-literal=REDIS_URL="redis://<redis_endpoint>/0" `
  --dry-run=client -o yaml | kubectl apply -f -

kubectl get secret app-secrets
```
* **Alternative (file-based, still Git-safe):** Put the 8 `KEY=VALUE` pairs in `.env.local` (already gitignored by `.env.*` in [.gitignore](./.gitignore#L3)), run:
  ```powershell
  kubectl create secret generic app-secrets --from-env-file=.env.local --dry-run=client -o yaml | kubectl apply -f -
  Remove-Item .env.local
  ```
* **Verify all 8 key names exist (without printing secret values):**
  ```powershell
  (kubectl get secret app-secrets -o json | ConvertFrom-Json).data.PSObject.Properties.Name | Sort-Object
  ```
* **Expected Output:**
  ```text
  DATABASE_URL
  GITHUB_APP_ID
  GITHUB_APP_PRIVATE_KEY
  GITHUB_WEBHOOK_SECRET
  LANGFUSE_PUBLIC_KEY
  LANGFUSE_SECRET_KEY
  OPENAI_API_KEY
  REDIS_URL
  ```
* **Tradeoff:** Fast for one-off verification, but no central secret vault, audit history, or rotation workflow. Switch to **Option A** (or the Helm Operator below) once verified — re-running Option A with `| kubectl apply -f -` safely overwrites `app-secrets` in place.

> *(Optional Advanced Upgrade — In-Cluster Auto-Sync via Helm Operator: If you ever want EKS to pull secret rotations automatically every 60s without running CLI commands, see [infra/k8s/infisical-secret.yaml](./infra/k8s/infisical-secret.yaml) for the Infisical Kubernetes Operator CRD manifest.)*

---

## 17. Phase 13 — Apply Kubernetes Manifests & ALB Controller

### 17.1 Verify `LANGFUSE_HOST` & `OPENAI_BASE_URL`, Then Apply `configmap.yaml`
Open [infra/k8s/configmap.yaml](./infra/k8s/configmap.yaml) and confirm:
* `LANGFUSE_HOST` (line 6) matches your Langfuse region from Phase 1.4:
  * US: `LANGFUSE_HOST: "https://us.cloud.langfuse.com"`
  * EU: `LANGFUSE_HOST: "https://cloud.langfuse.com"`
* `OPENAI_BASE_URL` (line 7): if you use a custom OpenAI-compatible provider (e.g., `https://aicredits.in/v1` with an `sk-live-...` key), keep it here **AND commit/push both `infra/k8s/configmap.yaml` and `infra/k8s/evaluate-job.yaml` to `main`** so GitHub Actions `evaluate` hits your custom provider instead of `api.openai.com`! *(If you use standard OpenAI `sk-proj-...`, remove `OPENAI_BASE_URL` from both files.)*

Apply it:
```powershell
kubectl apply -f infra/k8s/configmap.yaml
```
* **Expected Output:** `configmap/app-config created` (or `unchanged`)

### 17.2 Store `$AWS_ACCOUNT_ID` in PowerShell & Run DB Migration (`db-migrate`)
```powershell
$AWS_ACCOUNT_ID = aws sts get-caller-identity --query Account --output text
echo $AWS_ACCOUNT_ID
(Get-Content infra/k8s/migration-job.yaml) -replace '\$\{AWS_ACCOUNT_ID\}', $AWS_ACCOUNT_ID | kubectl apply -f -
kubectl wait --for=condition=complete job/db-migrate --timeout=120s
```
* **Why substitute `${AWS_ACCOUNT_ID}`?** Plain `kubectl apply` does not expand shell variables; this injects your 12-digit ID cleanly without hardcoding it in Git. *(Git Bash equivalent: `export AWS_ACCOUNT_ID=...; envsubst < infra/k8s/migration-job.yaml | kubectl apply -f -`.)*
* **Expected Output:**
  * Prints your 12-digit `<AWS_ACCOUNT_ID>`
  * `job.batch/db-migrate created`
  * `job.batch/db-migrate condition met`
* *(If it times out, inspect with `kubectl logs job/db-migrate`.)*

### 17.3 Deploy All 5 Services, 2 Celery Workers & HPA
```powershell
$files = @(
  "gateway.yaml",
  "webhook.yaml",
  "webhook-worker.yaml",
  "orchestrator.yaml",
  "reviewer.yaml",
  "learner.yaml",
  "learner-worker.yaml"
)
foreach ($f in $files) {
  (Get-Content "infra/k8s/$f") -replace '\$\{AWS_ACCOUNT_ID\}', $AWS_ACCOUNT_ID | kubectl apply -f -
}
kubectl apply -f infra/k8s/hpa.yaml
```
* **Do NOT apply** `secret.yaml` (placeholder only — Infisical already pushed `app-secrets`), `infisical-secret.yaml` (only for optional Operator), or raw `evaluate-job.yaml` (`evaluate.yml` runs it with `sed`).
* **Expected Output:** Prints `deployment.apps/<name> created` for all 7 deployments, `service/<name> created` for all 5 API services, and `horizontalpodautoscaler.autoscaling/orchestrator-hpa created`.

### 17.4 Install AWS Load Balancer Controller & Apply Ingress
```powershell
$VPC_ID = aws eks describe-cluster --name ai-code-reviewer --region us-east-1 --query "cluster.resourcesVpcConfig.vpcId" --output text
helm repo add eks https://aws.github.io/eks-charts
helm repo update
helm install aws-load-balancer-controller eks/aws-load-balancer-controller `
  -n kube-system `
  --set clusterName=ai-code-reviewer `
  --set serviceAccount.create=true `
  --set region=us-east-1 `
  --set vpcId=$VPC_ID
kubectl rollout status deployment/aws-load-balancer-controller -n kube-system --timeout=120s
kubectl apply -f infra/k8s/ingress.yaml
```
* **Expected Output:**
  * `helm install`: `STATUS: deployed`
  * `kubectl rollout status`: `deployment "aws-load-balancer-controller" successfully rolled out`
  * `kubectl apply -f infra/k8s/ingress.yaml`: `ingress.networking.k8s.io/gateway-ingress created`

> **Important `t3.small` Pod Limit Warning (`MAX_PODS = 11` per node):**
> On **`3x t3.small`** nodes, your cluster has **`33` total pod slots** (including `kube-system` DaemonSets!). If you plan to install **Prometheus + Grafana + run `evaluate`**, free pod slots right now (costs \$0 extra and also lets `orchestrator-hpa` visibly scale from `1 → 2+` in demos):
> ```powershell
> kubectl delete job db-migrate --ignore-not-found
> kubectl patch hpa orchestrator-hpa --type=merge -p '{"spec":{"minReplicas":1}}'
> kubectl scale deployment gateway webhook webhook-worker orchestrator reviewer learner --replicas=1
> ```
> Check slot usage anytime:
> ```powershell
> kubectl get nodes -o custom-columns="NAME:.metadata.name,TYPE:.metadata.labels.node\.kubernetes\.io/instance-type,MAX_PODS:.status.allocatable.pods"
> kubectl get pods -A --field-selector=status.phase=Pending
> ```

### 17.5 Verify All 13 App/Worker Pods & Get Your Public ALB URL
```powershell
kubectl get pods
kubectl get ingress gateway-ingress
```
* **Expected Output (`kubectl get pods`, after ~2–3 mins):** **13 `Running` Pods** (`1/1`):
  ```text
  NAME                              READY   STATUS    RESTARTS   AGE
  gateway-xxx (x2)                  1/1     Running   0          2m
  webhook-xxx (x2)                  1/1     Running   0          2m
  webhook-worker-xxx (x2)           1/1     Running   0          2m
  orchestrator-xxx (x2)             1/1     Running   0          2m
  reviewer-xxx (x2)                 1/1     Running   0          2m
  learner-xxx (x2)                  1/1     Running   0          2m
  learner-worker-xxx (x1)           1/1     Running   0          2m
  ```
* **Expected Output (`kubectl get ingress`, wait 2–4 mins if `ADDRESS` is empty):**
  ```text
  NAME              CLASS   HOSTS   ADDRESS                                                  PORTS
  gateway-ingress   alb     *       k8s-default-gatewayi-xxxx.us-east-1.elb.amazonaws.com    80
  ```
* **Save:** Copy the `ADDRESS` value $\rightarrow$ **`<ALB_ADDRESS>`**.

### *(Optional Checkpoint)* Confirm Phase 13 Worked Before Moving On
Run these checks before Phase 14 — if anything fails here, fix it now so you know the break is in Kubernetes/Secrets (not CI/CD):
```powershell
# 1. Secret has all 8 keys (if you created/updated app-secrets AFTER pods started, restart pods!)
kubectl get secret app-secrets

# 2. All 5 internal ClusterIP Services exist
kubectl get svc

# 3. Capture REAL ALB hostname (never run literal "<ALB_ADDRESS>"!) & test /health
$ALB = kubectl get ingress gateway-ingress -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
echo "ALB: $ALB"
Invoke-RestMethod -Uri "http://$ALB/health"
```
* **Expected Output:** `DATA = 8`, all 5 services (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`) listed, and `status : ok`. *(If `Invoke-RestMethod` fails with `Invalid URI`, check that `$ALB` isn't empty; if it times out, wait 2 minutes for ALB target health checks to turn healthy, or inspect `kubectl describe ingress gateway-ingress`.)*

---

## 18. Phase 14 — Re-run CI/CD `deploy` Jobs

Now that all 7 Kubernetes Deployments exist inside EKS:
1. Open GitHub $\rightarrow$ **`Actions`** tab.
2. Open each of the 5 Phase 10 runs (`Gateway CI/CD`, `Webhook CI/CD`, `Orchestrator CI/CD`, `Reviewer CI/CD`, `Learner CI/CD`).
3. Click **`Re-run failed jobs`** on each one.
* **Expected Result:** All 5 workflows show **green checkmarks on all 3 jobs** (`test`, `build-and-push`, `deploy`), rolling every Deployment (plus `webhook-worker` & `learner-worker` via `extra_deployment`) to the exact `:$GITHUB_SHA` image tag!

### *(Optional)* Alternative: Trigger All 5 Pipelines via `deploy.txt`
If `Re-run failed jobs` isn't available (or you want fresh builds from a new commit), increment `deploy.txt` in all 5 service folders:
```powershell
"gateway","webhook","orchestrator","reviewer","learner" | ForEach-Object { Set-Content "services\$_\deploy.txt" "2" }
git add services/
git commit -m "deploy: trigger all 5 pipelines after k8s setup"
git push origin main
```

### *(Optional Checkpoint)* Confirm Phase 14 Rolled Out Exact Commit SHAs
```powershell
kubectl get deployments -o custom-columns=NAME:.metadata.name,IMAGE:.spec.template.spec.containers[0].image
```
* **Expected Output:** All 7 Deployments (`gateway`, `webhook`, `webhook-worker`, `orchestrator`, `reviewer`, `learner`, `learner-worker`) end with a **40-character commit SHA** (not `:latest`). If any Deployment still shows `:latest`, that service's `deploy` job didn't succeed.

### Redeploying a Single Service Later
When you edit only one service, only that service's workflow runs automatically. For example, editing `services/orchestrator/graph.py`:
```powershell
git add services/orchestrator/graph.py
git commit -m "fix: improve security agent prompt"
git push origin main
```
* Only **Orchestrator CI/CD** runs; the other 4 services are untouched. Editing `db/**` triggers **Webhook CI/CD** (updating both `webhook` and `webhook-worker`).

---

## 19. Phase 15 — Set Up Prometheus & Grafana (Optional Monitoring)

### 19.1 Add Helm Repos
```powershell
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add grafana https://grafana.github.io/helm-charts
helm repo update
```
* **Expected Output:** `Update Complete. ⎈Happy Helming!⎈`

### 19.2 Install EBS CSI Driver (Required for Prometheus/Grafana Storage)
```powershell
$NG_NAME = aws eks list-nodegroups --cluster-name ai-code-reviewer --region us-east-1 --query "nodegroups[0]" --output text
$ROLE_ARN = aws eks describe-nodegroup --cluster-name ai-code-reviewer --nodegroup-name $NG_NAME --region us-east-1 --query "nodegroup.nodeRole" --output text
$ROLE_NAME = $ROLE_ARN.Split("/")[-1]
echo "Node Role: $ROLE_NAME"

aws iam attach-role-policy --role-name $ROLE_NAME --policy-arn arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy
aws eks create-addon --cluster-name ai-code-reviewer --addon-name aws-ebs-csi-driver --region us-east-1
aws eks describe-addon --cluster-name ai-code-reviewer --addon-name aws-ebs-csi-driver --region us-east-1 --query addon.status --output text
```
* **Expected Output:** Final command prints **`ACTIVE`** (wait 1–2 mins and re-run if it shows `CREATING`).

### 19.3 Install Prometheus (Auto-Scrapes `/metrics` via Pod Annotations)
On `t3.small` nodes, **disable unused Alertmanager and Pushgateway** to save 2–3 critical pod slots! *(You do **NOT** need to create a separate `prometheus-config` ConfigMap — the Helm chart ignores it and automatically scrapes all 5 services via their `prometheus.io/scrape: "true"` annotations.)*
```powershell
helm install prometheus prometheus-community/prometheus `
  --namespace monitoring --create-namespace `
  --set server.persistentVolume.size=8Gi `
  --set server.persistentVolume.storageClass=gp2 `
  --set alertmanager.enabled=false `
  --set prometheus-pushgateway.enabled=false

kubectl get pods -n monitoring
```
* **Expected Output:** Prometheus server, `kube-state-metrics`, and `node-exporter` pods show `Running` in namespace `monitoring` (wait 1–2 mins if PVCs are `Pending` while `aws-ebs-csi-driver` finishes becoming `ACTIVE`).

### 19.4 Install Grafana & Open Dashboard (Free Local Port-Forward!)
> **AWS Account Gotcha (`OperationNotPermitted`):** Some new AWS accounts allow only **1** Load Balancer (already used by `gateway-ingress`). Creating a second NLB for Grafana can fail with `This AWS account currently does not support creating load balancers`. Using **`ClusterIP` + `kubectl port-forward`** avoids that error completely **and saves ~\$18/mo**!

```powershell
helm install grafana grafana/grafana `
  --namespace monitoring `
  --set persistence.enabled=true `
  --set persistence.size=5Gi `
  --set persistence.storageClassName=gp2 `
  --set service.type=ClusterIP

# Decode Grafana admin password in PowerShell:
$b64 = kubectl get secret --namespace monitoring grafana -o jsonpath="{.data.admin-password}"
[System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($b64))

# Confirm Grafana pod is 1/1 Running (not Pending!):
kubectl get pods -n monitoring -l app.kubernetes.io/name=grafana

# Forward port 3001 (use 3001 if port 3000 is already busy on Windows!)
kubectl port-forward -n monitoring svc/grafana 3001:80
```
* **Open in browser:** **`http://localhost:3001`** *(match the exact local port you forwarded — NOT `localhost:3000` if you forwarded `3001`! Keep the PowerShell window open.)*
* **Log in:** Username **`admin`** + the password printed above.
* **Dashboards starts empty — do these 2 one-time clicks:**
  1. Left sidebar $\rightarrow$ **Connections** $\rightarrow$ **Data sources** $\rightarrow$ **Add data source** $\rightarrow$ **Prometheus** $\rightarrow$ URL: **`http://prometheus-server.monitoring.svc.cluster.local`** $\rightarrow$ **Save & test** *(expected: green `Successfully queried the Prometheus API.`)*.
  2. Left sidebar $\rightarrow$ **Dashboards** $\rightarrow$ **New ▾** $\rightarrow$ **Import** $\rightarrow$ **Upload dashboard JSON file** $\rightarrow$ select [monitoring/grafana-dashboard.json](./monitoring/grafana-dashboard.json) $\rightarrow$ pick your Prometheus data source (`DS_PROMETHEUS`) $\rightarrow$ **Import**.
* *(If you already installed Grafana with `service.type=LoadBalancer` and hit `FailedDeployModel`, switch it without reinstalling: `kubectl patch svc grafana -n monitoring -p '{"spec":{"type":"ClusterIP"}}'`.)*

---

## 20. Phase 16 — Verify Langfuse Tracing

After triggering a PR review in Phase 18, check `orchestrator` logs for Langfuse auth errors:
```powershell
kubectl logs -l app=orchestrator --tail=50 | Select-String -Pattern "langfuse|401|export" -CaseSensitive:$false
```
* **Expected Output:** No `401` or `Failed to export` errors. Open your Langfuse dashboard $\rightarrow$ `ai-code-reviewer` $\rightarrow$ **Traces** to see 4 parallel spans (`static_analysis`, `security`, `style`, `architecture`) with tokens, latency, and cost.

---

## 21. Phase 17 — Update GitHub App Webhook URL

1. Print your exact live ALB URL:
   ```powershell
   $ALB = kubectl get ingress gateway-ingress -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
   echo "http://$ALB/webhook/github"
   ```
2. GitHub $\rightarrow$ Profile $\rightarrow$ **Settings** $\rightarrow$ **Developer settings** $\rightarrow$ **GitHub Apps** $\rightarrow$ **Edit** your app (`ai-code-reviewer-project`).
3. On **General**, replace `https://placeholder.com` with **`http://<ALB>/webhook/github`** *(**MUST be `http://`, NOT `https://`!** [infra/k8s/ingress.yaml](./infra/k8s/ingress.yaml#L42) only listens on HTTP port `80` — `https://` causes `failed to connect to host`! For HTTPS port `443` later, add an ACM cert + `ssl-redirect: '443'` annotations.)*
4. Confirm **Webhook secret** matches `GITHUB_WEBHOOK_SECRET` stored in Infisical $\rightarrow$ **Save changes**.
5. **Do NOT forget:** click **`Permissions & events`** in the left sidebar $\rightarrow$ confirm **`Pull request`** is checked under **Subscribe to events** $\rightarrow$ click **`Save changes`** on that page too!
6. **Checking deliveries:** Old failed deliveries (e.g., `failed to connect to host` with `"events": []`) **stay frozen forever** in history. Always inspect the **newest timestamp** at the top of **Advanced $\rightarrow$ Recent Deliveries** (a redelivery shows `Response 200` in `< 0.2s` if URL + secret are right!).

---

## 22. Phase 18 — End-to-End Pull Request Test

1. Make sure your GitHub App is installed on a test repository you own (**Install App** tab).
2. Create a **fresh branch** from `main` (e.g., `test-ai-review` — avoid piling new files onto an old failing PR!).
3. Add a **single file** `test4.py` (~17 lines with clear issues in the middle lines) and open a **Pull Request**:
   ```python
   import os
   import sqlite3


   def get_user_data(user_id, unused_flag):
       db_password = "SuperSecretPassword123!"
       conn = sqlite3.connect("users.db")
       cursor = conn.cursor()

       query = "SELECT * FROM users WHERE id = " + str(user_id)
       cursor.execute(query)

       raw_input = "1 + 1"
       calculated = eval(raw_input)

       x = calculated
       return x
   ```
4. Wait **30–60 seconds**.
* **Expected Result:**
  * PR **Files changed** tab shows inline comments directly on the offending lines (and summary is deduplicated — [services/orchestrator/graph.py](./services/orchestrator/graph.py) annotates `[L<num>]` line numbers and [services/reviewer/main.py](./services/reviewer/main.py) validates every line against the real PR diff so 1 bad line never wipes out the rest!).
  * **Merge the PR** to trigger `learner-worker` $\rightarrow$ `learner` to upsert lowercase `warning`/`error` findings into PostgreSQL `patterns` *(note: findings labeled `"high"` or `"info"` are skipped by [services/learner/main.py](./services/learner/main.py#L29))*.
  * **Verify what `learner` learned (via stdin — avoids PowerShell quote bugs!):**
    ```powershell
    @'
    import asyncio, os
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    async def main():
        e = create_async_engine(os.environ['DATABASE_URL'])
        async with e.connect() as c:
            sql = "SELECT repo_full_name, agent, frequency, pattern_text FROM patterns ORDER BY frequency DESC, updated_at DESC LIMIT 20"
            rows = (await c.execute(text(sql))).fetchall()
            print(f"Total shown: {len(rows)}")
            for r in rows:
                print(f"[{r.repo_full_name}] ({r.agent}, freq={r.frequency}) {r.pattern_text}")
        await e.dispose()
    asyncio.run(main())
    '@ | kubectl exec -i deployment/learner -- python -
    ```
  * **Check logs if nothing appears:**
    ```powershell
    kubectl logs -l app=gateway --tail=30
    kubectl logs -l app=webhook-worker --tail=30
    kubectl logs -l app=orchestrator --tail=50
    kubectl logs -l app=reviewer --tail=30
    kubectl logs -l app=learner-worker --tail=20
    kubectl logs -l app=learner --tail=20
    ```
    *(Watch out for silent traps: `webhook-worker` doesn't call `raise_for_status()` on `orchestrator`, and `orchestrator` catches errors when calling `reviewer` — always inspect downstream logs too!)*

---

## 23. Phase 19 — Accessing Dashboards, Logs & Weekly RAGAS Evaluation

### Weekly / On-Demand RAGAS Evaluation ([.github/workflows/evaluate.yml](./.github/workflows/evaluate.yml))
* Runs automatically **every Monday at 09:00 UTC** (`cron: "0 9 * * 1"`), or manually via **GitHub $\rightarrow$ Actions $\rightarrow$ Evaluate $\rightarrow$ `Run workflow`** on `main`.
  > **Important:** After pushing any fix to `evaluate.yml` or `scripts/Dockerfile`, **NEVER click `Re-run jobs`** on an old run — GitHub replays the old commit snapshot! Always trigger a **new** run with **`Run workflow`**.
* Uses pinned `"datasets<3.0.0" "pyarrow<18.0.0"` in [scripts/Dockerfile](./scripts/Dockerfile#L3) (compatible with `ragas==0.1.21` / `numpy 1.26.4`) and a 5s polling loop in [evaluate.yml](./.github/workflows/evaluate.yml#L57-L72) (exits immediately on `succeeded` or `failed`).
* If you use a **custom `OPENAI_BASE_URL`** (e.g., `sk-live-...`), confirm `infra/k8s/evaluate-job.yaml` and `infra/k8s/configmap.yaml` are **pushed to `main`** and `app-config` inside EKS has `OPENAI_BASE_URL` — otherwise `evaluate` sends your key to `api.openai.com` and gets `401 invalid_api_key`! *(Also note: `answer_relevancy` calls `/embeddings`; `faithfulness` only needs chat completions.)*
* Grades the latest 50 findings (`faithfulness` + `answer_relevancy`) and exits `1` if `faithfulness < 0.7`. *(Note: if all calls fail and return `nan`, Python's `nan < 0.7` evaluates to `False`, so always check the actual printed score!)*
* **Expected Output (in `Print logs` step):** `Mean Faithfulness: 0.xx` (or `[INFO] No findings found, skipping evaluation.` on a brand-new DB).

### Dashboards & Live Logs
* **Grafana (port-forward):** `kubectl port-forward -n monitoring svc/grafana 3001:80` $\rightarrow$ open **`http://localhost:3001`** (`admin` / decoded password).
* **Prometheus (port-forward):** `kubectl port-forward -n monitoring svc/prometheus-server 9090:80` $\rightarrow$ open `http://localhost:9090` (try query `up` or `http_requests_total`).
* **Langfuse (Cloud dashboard, NOT on EKS):** https://us.cloud.langfuse.com (US) or https://cloud.langfuse.com (EU).
* **Live Pod Logs:** `kubectl logs -l app=gateway -f` (swap `gateway` for `webhook`, `webhook-worker`, `orchestrator`, `reviewer`, `learner`, `learner-worker`).

---

## 24. How to Check If Everything Is Healthy

```powershell
# 1. All app Pods Running (1/1) & zero Pending across ALL namespaces
kubectl get pods
kubectl get pods -A --field-selector=status.phase=Pending

# 2. All 5 internal ClusterIP Services exist
kubectl get svc

# 3. Public ALB health check (prints real URL — never pass literal "<ALB_ADDRESS>")
$ALB = kubectl get ingress gateway-ingress -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
Invoke-RestMethod -Uri "http://$ALB/health"

# 4. Verify RDS connection from webhook pod (stdin avoids PowerShell quote errors!)
@'
import asyncio, os
from sqlalchemy.ext.asyncio import create_async_engine
async def main():
    e = create_async_engine(os.environ['DATABASE_URL'])
    async with e.connect():
        print('DB OK')
    await e.dispose()
asyncio.run(main())
'@ | kubectl exec -i deployment/webhook -- python -
```
* **Expected Output:** All pods `1/1 Running`, `0` Pending, `status : ok`, and `DB OK`.

---

## 25. Troubleshooting & Mistakes We Actually Hit (Never Repeat These)

### Exact Mistakes & Root-Cause Breakdown

| # | Mistake / Error Seen | Why It Happened | Exact Fix (And How to Check) |
|---|---|---|---|
| **1** | **GitHub delivery `failed to connect to host`** | Wrong Webhook URL (`placeholder.com`, old deleted ALB, or **`https://`** instead of **`http://`** — `ingress.yaml` only listens on HTTP port `80`). | Run `$ALB = kubectl get ingress gateway-ingress -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"` and set **`http://$ALB/webhook/github`**. |
| **2** | **`Invoke-RestMethod : Invalid URI: The hostname could not be parsed`** | Ran `"http://<ALB_ADDRESS>/health"` literally instead of substituting the real hostname. | Store `$ALB` first and call `Invoke-RestMethod -Uri "http://$ALB/health"`. |
| **3** | **Old delivery still showed failure / `"events": []`** | Old GitHub deliveries are **frozen historical snapshots**; fixing settings doesn't rewrite them. | Check the **newest timestamp** at the top of **Recent Deliveries** after triggering a new PR event or clicking **Redeliver**. |
| **4** | **Redelivery returned `200`, but new PRs never appeared in Deliveries** | Payload had **`"events": []`** — `Permissions & events` is a **separate sidebar page with its own Save button**. | Go to **Permissions & events → Subscribe to events → check `Pull request` → Save changes** (and check `settings/installations/<ID>` for pending approval banners). |
| **5** | **Updated `app-secrets` didn't take effect** | Running pods don't reload Kubernetes Secrets automatically (e.g., `gateway` was 19m old while `app-secrets` was 1s old). | Run `kubectl rollout restart deployment` after any secret update/creation. |
| **6** | **PowerShell `>` broke `kubectl create secret --from-env-file=.env`** | Windows PowerShell 5.1 `>` writes **UTF-16 LE with BOM**, not UTF-8. | Use `[System.IO.File]::WriteAllText("$PWD\.env", $envContent, (New-Object System.Text.UTF8Encoding($false)))`. |
| **7** | **PR posted summary only — no inline comments** | GitHub `/pulls/{n}/reviews` is **all-or-nothing `422`**: 1 miscounted line (e.g., `eval()` on line `4` instead of `3`) caused `reviewer` to drop *all* inline comments. | Already fixed in [graph.py](./services/orchestrator/graph.py) (`[L<num>]` diff annotation + dedup fix) & [reviewer/main.py](./services/reviewer/main.py) (per-line validation against real PR diff). Always push fixes and test in a **fresh branch**. |
| **8** | **PowerShell `python -c $py` threw `SyntaxError: unterminated string literal`** | Windows PowerShell 5.1 mangles triple quotes `"""` inside native CLI arguments. | Pipe Python scripts via **stdin**: `@' ... '@ \| kubectl exec -i deployment/<svc> -- python -`. |
| **9** | **`evaluate`, `grafana`, `alertmanager` stuck `Pending` (`3 Too many pods`)** | **`t3.small` allows only `11` pods/node** (`3 × 11 = 33` max), including DaemonSets! | Run `--set alertmanager.enabled=false --set prometheus-pushgateway.enabled=false`, lower `orchestrator-hpa` `minReplicas` to `1`, and scale demo deployments to `1` (or enable VPC CNI Prefix Delegation for 110 pods/node on new nodes). |
| **10** | **Grafana NLB stayed empty (`OperationNotPermitted`)** | AWS account blocked creating a **2nd** Load Balancer (ALB already used by `gateway-ingress`). | Patch/install Grafana as **`ClusterIP`** and use `kubectl port-forward -n monitoring svc/grafana 3001:80`. |
| **11** | **Grafana `port-forward 3000:80` failed / browser refused `localhost:3000`** | Local port `3000` was already occupied on Windows, so we forwarded **`3001`**, then opened `3000`. | Forward `3001:80` and open **`http://localhost:3001`** (matching ports!). |
| **12** | **Grafana Dashboards page was empty** | Fresh Grafana has no pre-loaded dashboards or data sources. | Add Prometheus (`http://prometheus-server.monitoring.svc.cluster.local`), then **Dashboards → New ▾ → Import** [monitoring/grafana-dashboard.json](./monitoring/grafana-dashboard.json). |
| **13** | **`evaluate` crashed: `pyarrow requires NumPy 2.0 or newer, found 1.26.4`** | `ragas==0.1.21` pins `numpy 1.26.4`; unpinned `datasets` pulled newer `pyarrow`. | Fixed in [scripts/Dockerfile](./scripts/Dockerfile#L3) (`"datasets<3.0.0" "pyarrow<18.0.0"`). |
| **14** | **`evaluate` hung 10m even after pod crashed** | Double `--for=condition=complete --for=condition=failed` in `kubectl wait` doesn't reliably OR across versions. | Fixed in [evaluate.yml](./.github/workflows/evaluate.yml#L57-L72) with a 5s polling loop on `.status.succeeded` / `.status.failed`. |
| **15** | **Fixed `evaluate.yml` still ran old `kubectl wait`** | Clicked **Re-run jobs** on an old run (which replays the **old commit snapshot**), or viewed old cancelled run `#1`. | Always trigger a **new** run via **Actions → Evaluate → `Run workflow`** on `main` and open the latest run. |
| **16** | **`evaluate` got `401 invalid_api_key` (`sk-live-...`) & printed `Mean Faithfulness: nan`** | `infra/k8s/evaluate-job.yaml` (with `OPENAI_BASE_URL`) was edited **locally** and **not pushed to `main`**, so GitHub sent `sk-live-...` to `api.openai.com`. In Python, `nan < 0.7` is `False`, so CI exited `0`! | Push `infra/k8s/configmap.yaml` and `infra/k8s/evaluate-job.yaml` to `main`, confirm `app-config` in EKS has `OPENAI_BASE_URL`, and run a fresh `Evaluate` workflow. |
| **17** | **`learner` `patterns` table had fewer items than expected** | [services/learner/main.py](./services/learner/main.py#L29) filters strictly for lowercase `["warning", "error"]` (skips `"HIGH"` / `"info"`). | Expected behavior — merge a PR containing `warning`/`error` findings (verify via `patterns` query in Phase 18). |

### General Troubleshooting Table

| Symptom | Command to Diagnose | Common Cause & Fix |
|---|---|---|
| **Pod stuck `Pending`** | `kubectl describe pod <POD_NAME>` | `Insufficient cpu/memory` (increase `desired_size = 4` in `main.tf` — or switch to `2x m7i-flex.large` — and apply) or `ImagePullBackOff` (confirm image exists in ECR / re-run `build-and-push`). |
| **`BucketAlreadyExists` (409) on S3** | Check `aws_s3_bucket.reports` in `infra/terraform/main.tf` | S3 names are globally unique — keep the `-${data.aws_caller_identity.current.account_id}` suffix and re-run `terraform apply`. |
| **`not eligible for Free Tier` on EKS node group** | `aws ec2 describe-instance-types --region us-east-1 --filters "Name=free-tier-eligible,Values=true"` | AWS Free Plan blocks `t3.medium`; use `3x t3.small` (already set in `main.tf`) or `2x m7i-flex.large` / `2x c7i-flex.large`. If the old node group is stuck in `CREATE_FAILED`, re-run with `-replace='module.eks.module.eks_managed_node_group["default"].aws_eks_node_group.this[0]'`. |
| **Pod stuck `CrashLoopBackOff`** | `kubectl logs <POD_NAME> --previous` | Bad `DATABASE_URL` (must start with `postgresql+asyncpg://`), missing key in `app-secrets` (`kubectl get secret app-secrets` should show `DATA = 8`), or wrong `REDIS_URL`. |
| **Webhook returns `401` / `404`** | GitHub App $\rightarrow$ **Advanced $\rightarrow$ Recent Deliveries** | `404`: URL must end with `/webhook/github`. `401`: `GITHUB_WEBHOOK_SECRET` in Infisical doesn't match GitHub App settings (re-push secret + `kubectl rollout restart deployment gateway`). |
| **No PR comments appear** | `kubectl logs -l app=orchestrator -f` & `reviewer` | Invalid/empty OpenAI credits, missing `Pull requests: Read & write` App permission, or broken `.pem` header/footer lines in `GITHUB_APP_PRIVATE_KEY`. |
| **Langfuse `401` errors** | `kubectl logs -l app=orchestrator --tail=50` | Wrong `LANGFUSE_HOST` region (`us.cloud.langfuse.com` vs `cloud.langfuse.com`) or mismatched keys in Infisical. |
| **GitHub Actions `AssumeRoleWithWebIdentity` fails** | Run CloudTrail check below (Step 1) | `sub` format mismatch (GitHub immutable `@<OWNER_ID>`/`@<REPO_ID>` format doesn't match `repo:<OWNER>/*`), wrong `AWS_ROLE_ARN` secret, or missing OIDC provider/thumbprint. See detailed steps right below this table. |
| **`You must be logged in to the server`** | Re-run kubeconfig refresh | Set `$env:AWS_PROFILE = "github_code_reviewer"` and re-run `aws eks update-kubeconfig --name ai-code-reviewer --region us-east-1`. |
| **`Error: VPC limit exceeded`** | AWS Console $\rightarrow$ VPC | Default limit is 5 VPCs per region — delete an unused VPC or request a quota increase. |

### Fixing `Could not assume role with OIDC: Not authorized to perform sts:AssumeRoleWithWebIdentity`

Because `github-actions-ai-reviewer` is created manually (outside Terraform), `terraform apply` does **not** manage its trust policy. If all 5 `build-and-push` jobs fail with `sts:AssumeRoleWithWebIdentity`, diagnose and fix it in 3 steps:

#### Step 1 — Check Your Active AWS Profile, Role & Exact `sub` Claim in CloudTrail
```powershell
aws configure list-profiles
$env:AWS_PROFILE = "github_code_reviewer"

# Check OIDC provider, trust policy, and attached policies
aws sts get-caller-identity
aws iam list-open-id-connect-providers
aws iam get-role --role-name github-actions-ai-reviewer --query "Role.AssumeRolePolicyDocument"
aws iam get-open-id-connect-provider --open-id-connect-provider-arn "arn:aws:iam::<AWS_ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com"
aws iam list-attached-role-policies --role-name github-actions-ai-reviewer

# Check the EXACT `sub` claim GitHub sent (CloudTrail redacts secrets/tokens)
aws cloudtrail lookup-events `
  --lookup-attributes AttributeKey=EventName,AttributeValue=AssumeRoleWithWebIdentity `
  --max-results 1 `
  --region us-east-1 `
  --query "Events[0].CloudTrailEvent" `
  --output text | ConvertFrom-Json | Select-Object errorCode, errorMessage, @{N='sub';E={$_.userIdentity.userName}} | Format-List
```
* **What to look for:** GitHub may send the **immutable numeric-ID format**:
  ```text
  repo:<OWNER>@<OWNER_ID>/<REPO>@<REPO_ID>:ref:refs/heads/main
  ```
  A trust policy containing only `repo:<OWNER>/*` or `repo:<OWNER>/<REPO>:*` **will NOT match** because `@<OWNER_ID>` sits right after the username before `/`.
* **Also verify GitHub Secrets** (**Repo $\rightarrow$ Settings $\rightarrow$ Secrets and variables $\rightarrow$ Actions**):
  * `AWS_ACCOUNT_ID` = your exact 12-digit `<AWS_ACCOUNT_ID>`
  * `AWS_ROLE_ARN` = `arn:aws:iam::<AWS_ACCOUNT_ID>:role/github-actions-ai-reviewer` *(no spaces/quotes, `:role/` not `:user/`)*
  * `EKS_CLUSTER_NAME` = `ai-code-reviewer`

#### Step 2 — Update the IAM Role Trust Policy (One-Time Fix)
Replace `<AWS_ACCOUNT_ID>`, `<OWNER_ID>`, and `<REPO_ID>` with the values from Step 1 and run:
```powershell
$policy = @'
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {
        "Federated": "arn:aws:iam::<AWS_ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com"
      },
      "Action": "sts:AssumeRoleWithWebIdentity",
      "Condition": {
        "StringEquals": {
          "token.actions.githubusercontent.com:aud": "sts.amazonaws.com"
        },
        "StringLike": {
          "token.actions.githubusercontent.com:sub": [
            "repo:Shivanshvyas1729@<OWNER_ID>/GitHub-PR-Code-Reviewer@<REPO_ID>:*",
            "repo:Shivanshvyas1729/GitHub-PR-Code-Reviewer:*"
          ]
        }
      }
    }
  ]
}
'@

$policyPath = "$env:TEMP\trust-policy.json"
[System.IO.File]::WriteAllText($policyPath, $policy, (New-Object System.Text.UTF8Encoding($false)))
aws iam update-assume-role-policy --role-name github-actions-ai-reviewer --policy-document "file://$policyPath"
Remove-Item $policyPath
```
* *(Optional if `ThumbprintList` is missing GitHub's standard root thumbprints:)*
  ```powershell
  aws iam update-open-id-connect-provider-thumbprint `
    --open-id-connect-provider-arn "arn:aws:iam::<AWS_ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com" `
    --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1 1c58a3a8518e8759bf075b76b750d4f2df264fcd
  ```

#### Step 3 — Re-run Failed Jobs (No New Commit Needed)
Open each of the 5 failed runs in **GitHub $\rightarrow$ Actions** and click **Re-run failed jobs**.
* `test` & `build-and-push` turn **Green** (images pushed to ECR).
* `deploy` stays red until `infra/k8s/*.yaml` are applied to EKS — then click **Re-run failed jobs** again.
* **Won't need to redo after `terraform destroy`:** IAM roles/OIDC providers live outside Terraform and cost **\$0/month**.

---

## 26. Cost Estimate

**Fixed AWS costs (running 24/7, staging configuration without NAT Gateways):**

| Resource | Specification | Approx. Monthly Cost |
|---|---|---|
| EKS Control Plane | Managed (`v1.32`) | ~\$72 |
| EKS Worker Nodes | `3x t3.small` (Free Plan eligible) | ~\$46 |
| RDS PostgreSQL 15 | `db.t3.micro`, 20 GB | ~\$15 |
| ElastiCache Redis 7.0 | `cache.t3.micro` | ~\$12 |
| Load Balancers (ALB + optional Grafana NLB) | `internet-facing` | ~\$18+ |
| ECR (6 repos) + S3 bucket | Light usage | ~\$2 |
| **Total AWS** | | **~\$165+/month** |

**Usage-based:** OpenAI `gpt-4o-mini` (very low per 100 PRs) + Langfuse (free up to 50k events/month).  
*(To pause charges when done, always follow Phase 20 below so zero ALBs/EBS volumes are left behind.)*

---

## 27. Quick Reference Card

```powershell
# Activate AWS profile
$env:AWS_PROFILE = "github_code_reviewer"

# Refresh kubectl connection
aws eks update-kubeconfig --name ai-code-reviewer --region us-east-1

# Push updated secrets from Infisical -> EKS (UTF-8 without BOM for PowerShell 5.1)
$envContent = (infisical export --env=prod --format=dotenv) -join "`n"
[System.IO.File]::WriteAllText("$PWD\.env", $envContent, (New-Object System.Text.UTF8Encoding($false)))
kubectl create secret generic app-secrets --from-env-file=.env --dry-run=client -o yaml | kubectl apply -f -
kubectl rollout restart deployment

# Check Pods / Live logs
kubectl get pods
kubectl logs -l app=orchestrator -f
kubectl logs -l app=reviewer -f

# Open Prometheus locally
kubectl port-forward -n monitoring svc/prometheus-server 9090:80

# Deploy code changes (triggers only affected service workflows)
git add .
git commit -m "fix: describe change"
git push origin main
```

---

## 28. Phase 20 — Teardown & Complete Cleanup (Zero-Bill Order)

**Always delete Kubernetes Ingress, PVCs, Helm releases, and manually added EKS addons BEFORE running `terraform destroy`** — otherwise AWS blocks VPC/IAM deletion with `DependencyViolation` and leaves paid **ALBs / EBS volumes** behind!

### Step 20.1: Delete Everything Created Outside Terraform
```powershell
$env:AWS_PROFILE = "github_code_reviewer"

# 1. Delete Ingress (removes public ALB + Target Group + k8s-* SGs)
kubectl delete ingress --all

# 2. Delete Grafana & Prometheus + their gp2 EBS PVCs + monitoring namespace
helm uninstall grafana -n monitoring
helm uninstall prometheus -n monitoring
kubectl delete pvc --all -n monitoring
kubectl delete namespace monitoring --ignore-not-found

# 3. Remove metrics-server & AWS Load Balancer Controller & app Services
kubectl delete -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml --ignore-not-found
helm uninstall aws-load-balancer-controller -n kube-system
kubectl delete svc --all

# 4. Remove manually added EBS CSI Driver addon & manually attached IAM policy
#    (Prevents `terraform destroy` from hanging when deleting the node group IAM role!)
$NG_NAME = aws eks list-nodegroups --cluster-name ai-code-reviewer --region us-east-1 --query "nodegroups[0]" --output text
$ROLE_ARN = aws eks describe-nodegroup --cluster-name ai-code-reviewer --nodegroup-name $NG_NAME --region us-east-1 --query "nodegroup.nodeRole" --output text
$ROLE_NAME = $ROLE_ARN.Split("/")[-1]
aws eks delete-addon --cluster-name ai-code-reviewer --addon-name aws-ebs-csi-driver --region us-east-1
aws iam detach-role-policy --role-name $ROLE_NAME --policy-arn arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy

# 5. Wait 90 seconds so AWS cleanly releases ALBs & EBS volumes
Start-Sleep -Seconds 90
```
* **Expected Output:** Resources deleted; 90-second wait lets AWS finish releasing ALBs and EBS volumes.

### Step 20.2: Empty S3 Bucket & Remove Any Leftover Manual AWS Resources
```powershell
# S3 bucket doesn't set force_destroy in main.tf — empty it if anything is inside
$AWS_ACCOUNT_ID = aws sts get-caller-identity --query Account --output text
aws s3 rm "s3://ai-code-reviewer-reports-$AWS_ACCOUNT_ID" --recursive

# Check for leftovers (anything printed costs money!)
aws elbv2 describe-load-balancers --region us-east-1 --query "LoadBalancers[*].LoadBalancerArn" --output text
aws ec2 describe-volumes --region us-east-1 --filters "Name=status,Values=available" --query "Volumes[*].[VolumeId,Size,State]" --output table
aws logs describe-log-groups --region us-east-1 --log-group-name-prefix "/aws/eks" --query "logGroups[*].logGroupName" --output text
```
* Delete any returned leftover ARN / Volume ID / Log Group:
  * `aws elbv2 delete-load-balancer --region us-east-1 --load-balancer-arn <ARN>`
  * `aws ec2 delete-volume --region us-east-1 --volume-id <VOLUME_ID>`
  * `aws logs delete-log-group --region us-east-1 --log-group-name <LOG_GROUP>`
* If `terraform destroy` later reports a leftover `k8s-*` Security Group blocking the VPC:
  ```powershell
  aws ec2 describe-security-groups --filters "Name=vpc-id,Values=<YOUR_VPC_ID>" --query "SecurityGroups[*].[GroupId,GroupName]" --output table
  aws ec2 delete-security-group --group-id <K8S_SG_ID>
  ```
  *(Do NOT delete the `default` security group — Terraform manages that.)*

### Step 20.3: Destroy All Terraform Infrastructure
```powershell
cd infra/terraform
terraform destroy -var="cluster_name=ai-code-reviewer" -var="db_password=YourStrongPassword123!" -var="environment=production"
cd ../..
```
* **Replace:** Use your exact `<YOUR_DB_PASSWORD>` from Phase 8.2; type `yes` when prompted.
* **Note:** All 6 ECR repos set `force_delete = true` and RDS sets `skip_final_snapshot = true`, so teardown finishes cleanly without manual ECR/snapshot errors.
* **Expected Output:** `Destroy complete! Resources: 66 destroyed.`

### Step 20.4: Final Zero-Bill Audit (ALL 10 Must Print Completely Empty!)
```powershell
aws eks list-clusters --region us-east-1 --query "clusters" --output text
aws ec2 describe-instances --region us-east-1 --filters "Name=instance-state-name,Values=running,pending,stopping,stopped" --query "Reservations[].Instances[].InstanceId" --output text
aws elbv2 describe-load-balancers --region us-east-1 --query "LoadBalancers[].LoadBalancerArn" --output text
aws ec2 describe-volumes --region us-east-1 --query "Volumes[].VolumeId" --output text
aws ec2 describe-addresses --region us-east-1 --query "Addresses[].AllocationId" --output text
aws ec2 describe-nat-gateways --region us-east-1 --query "NatGateways[].NatGatewayId" --output text
aws rds describe-db-instances --region us-east-1 --query "DBInstances[].DBInstanceIdentifier" --output text
aws elasticache describe-cache-clusters --region us-east-1 --query "CacheClusters[].CacheClusterId" --output text
aws ecr describe-repositories --region us-east-1 --query "repositories[].repositoryName" --output text
aws logs describe-log-groups --region us-east-1 --log-group-name-prefix "/aws/eks" --query "logGroups[].logGroupName" --output text
```
* **Expected Output:** Every single command prints **nothing** (empty output).

### Step 20.5: Non-AWS Wrap-Up (Stop Cron Runs & Surprise Spend)
1. **GitHub Actions:** **Actions → Evaluate → `...` → Disable workflow** (stops the Monday `09:00 UTC` cron from failing/burning API credits while EKS is down).
2. **GitHub App:** Uncheck **Webhook → Active** (optional, avoids failed delivery attempts).
3. **LLM Provider:** Turn **OFF** auto-recharge / set a hard spend cap (e.g., `\$5`), and glance at **AWS Console → Billing & Cost Management → Bills** ~24h later to verify no hourly charges remain.
4. **Local `.env`:** Delete with `Remove-Item .env` if you don't want secrets sitting on disk.
