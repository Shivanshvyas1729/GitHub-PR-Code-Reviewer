# AI Code Reviewer — Complete Fast Deploy Guide (`Shivanshvyas1729/GitHub-PR-Code-Reviewer`)

This guide takes you from **zero to a fully running production system on AWS EKS**, written in the clean, step-by-step style of `CODE/README.md` — **fully updated for this repository** and every real mistake we hit during deployment.

All commands use **Windows PowerShell** *(CMD `%s` equivalent is shown where you used it)*.
Follow every step in exact order. Do not skip anything.

---

## ⚡ Auto-Trigger All 5 CI/CD Pipelines (Command You Used)

Your 5 service pipelines do **not** have `workflow_dispatch:`. They only run when files inside their folder change on `main`.
Each service folder has a `deploy.txt` file (currently `2` in each file). Bump the number to trigger all 5 pipelines at once without editing real code:

**In CMD (`cmd.exe` — the `%s` command):**
```cmd
for %s in (gateway webhook orchestrator reviewer learner) do echo 3 > services\%s\deploy.txt
```

**In PowerShell (does the exact same thing):**
```powershell
"gateway","webhook","orchestrator","reviewer","learner" | ForEach-Object { Set-Content "services\$_\deploy.txt" "3" }
```

**Then commit and push:**
```powershell
git add services/
```
```powershell
git commit -m "deploy: trigger all 5 pipelines"
```
```powershell
git push origin main
```

Next time you want a fresh trigger, change `3` to `4`, then `5`, etc.

> **Important:** If you changed a workflow file (`.github/workflows/*.yml`) or a `Dockerfile`, **never click `Re-run jobs`** on an old GitHub Actions run — GitHub replays the old commit snapshot. Always push a commit (or click **`Run workflow`** for `Evaluate`).

---

## ✅ Do These Things First (Checklist Before Running Commands)

Make sure you have every item below ready before starting:

- [ ] **AWS CLI profile** named `github_code_reviewer` (`aws configure --profile github_code_reviewer`)
- [ ] **GitHub OIDC IAM role** named `github-actions-ai-reviewer` trusting `token.actions.githubusercontent.com`
- [ ] **3 GitHub Repo Secrets** (`AWS_ACCOUNT_ID`, `AWS_ROLE_ARN`, `EKS_CLUSTER_NAME`)
- [ ] **GitHub App** (`ai-code-reviewer-project`) created with:
  - `Contents`: Read-only
  - `Pull requests`: Read and write
  - **`Permissions & events` → `Subscribe to events` → `Pull request` checked & saved** *(separate Save button from `General`!)*
  - Installed on your test repo
  - Saved: `GITHUB_APP_ID`, full `.pem` file (`GITHUB_APP_PRIVATE_KEY`), `GITHUB_WEBHOOK_SECRET`
- [ ] **LLM API key** — OpenAI (`sk-proj-...`) **or** custom OpenAI-compatible provider (`sk-live-...` + `OPENAI_BASE_URL` in [configmap.yaml](../infra/k8s/configmap.yaml))
- [ ] **Langfuse keys & region** (`pk-lf-...`, `sk-lf-...`, `https://us.cloud.langfuse.com` for US or `https://cloud.langfuse.com` for EU)
- [ ] **Database password** (you pick it in `terraform apply -var="db_password=YourStrongPassword123!"` — avoid `@`, `/`, `:`)
- [ ] **Infisical account** (`prod` environment created at `app.infisical.com`) — *or use Option B manual `kubectl` push*
- [ ] **All local files pushed to `main`** (especially `services/**`, `scripts/Dockerfile`, `.github/workflows/evaluate.yml`, `infra/k8s/configmap.yaml`, `infra/k8s/evaluate-job.yaml`)

---

## 🔗 Every URL & Endpoint — What It Looks Like & Where to Get It

| URL / Endpoint | What It Looks Like | Where / Which Command Gives It To You |
|---|---|---|
| **GitHub Repo Remote** | `https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer.git` | `git remote -v` |
| **EKS Cluster Endpoint** | `https://XXXXX.gr7.us-east-1.eks.amazonaws.com` | `cd infra/terraform` → `terraform output eks_cluster_endpoint` |
| **ECR Registry URLs (6)** | `123456789012.dkr.ecr.us-east-1.amazonaws.com/gateway` *(+ `webhook`, `orchestrator`, `reviewer`, `learner`, `evaluate`)* | `cd infra/terraform` → `terraform output` |
| **RDS Endpoint** | `ai-code-reviewer-postgres.XXXX.us-east-1.rds.amazonaws.com:5432` | `cd infra/terraform` → `terraform output rds_endpoint` *(or AWS Console → RDS → Databases → Connectivity & security)* |
| **`DATABASE_URL`** | `postgresql+asyncpg://dbadmin:YourStrongPassword123!@ai-code-reviewer-postgres.XXXX.us-east-1.rds.amazonaws.com:5432/codereviewer` | Built from your `terraform apply` password + `rds_endpoint` (Phase 12) |
| **Redis Endpoint** | `ai-code-reviewer-redis.XXXX.0001.use1.cache.amazonaws.com:6379` | `cd infra/terraform` → `terraform output redis_endpoint` *(or AWS Console → ElastiCache → Redis caches → Primary endpoint)* |
| **`REDIS_URL`** | `redis://ai-code-reviewer-redis.XXXX.0001.use1.cache.amazonaws.com:6379/0` | Built from `redis_endpoint` + `/0` (no password/AUTH in this Terraform setup) |
| **Internal K8s Services** | `http://webhook:8001`, `http://orchestrator:8002`, `http://reviewer:8003`, `http://learner:8004` | Already in [infra/k8s/configmap.yaml](../infra/k8s/configmap.yaml); verify with `kubectl get svc` |
| **Public ALB Hostname** | `k8s-default-gatewayi-d0c66c7699-480635705.us-east-1.elb.amazonaws.com` *(changes every redeploy!)* | `kubectl get ingress gateway-ingress -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"` *(or AWS Console → EC2 → Load Balancers)* |
| **Public Health Check URL** | `http://k8s-default-gatewayi-xxxx.us-east-1.elb.amazonaws.com/health` | `Invoke-RestMethod -Uri "http://$ALB/health"` |
| **GitHub App Webhook URL** | `http://k8s-default-gatewayi-xxxx.us-east-1.elb.amazonaws.com/webhook/github` | Paste into **GitHub App → General → Webhook URL** (**MUST be `http://`**, NOT `https://`!) |
| **GitHub App Install Page** | `https://github.com/settings/installations/<INSTALLATION_ID>` | From webhook payload `installation.html_url` (or **GitHub App → Install App**) |
| **Prometheus Internal URL** | `http://prometheus-server.monitoring.svc.cluster.local` | Paste into **Grafana → Connections → Data sources → Prometheus** |
| **Prometheus Local UI** | `http://localhost:9090` | `kubectl port-forward -n monitoring svc/prometheus-server 9090:80` |
| **Grafana Local UI** | `http://localhost:3001` | `kubectl port-forward -n monitoring svc/grafana 3001:80` *(uses `3001` so it doesn't clash with busy port `3000`)* |
| **Langfuse Cloud Dashboard** | `https://us.cloud.langfuse.com` *(US)* or `https://cloud.langfuse.com` *(EU)* | Hosted externally (NOT on EKS) — must match `LANGFUSE_HOST` in [configmap.yaml](../infra/k8s/configmap.yaml) |
| **`OPENAI_BASE_URL` (Optional)** | `https://aicredits.in/v1` *(custom)* or omit for `https://api.openai.com/v1` | In [infra/k8s/configmap.yaml](../infra/k8s/configmap.yaml) + [infra/k8s/evaluate-job.yaml](../infra/k8s/evaluate-job.yaml) |

---

## ⚠️ All Mistakes & Problems We Faced (With Exact Fixes)

| # | Problem / Mistake | Why It Happened | Exact Solution |
|---|---|---|---|
| **1** | **PowerShell `>` broke `kubectl create secret --from-env-file=.env`** | Windows PowerShell 5.1 `>` writes **UTF-16 LE with BOM**, not UTF-8. | Use `[System.IO.File]::WriteAllText("$PWD\.env", $envContent, (New-Object System.Text.UTF8Encoding($false)))`. |
| **2** | **`BucketAlreadyExists` (409) on S3** | S3 bucket names are globally unique across all AWS accounts. | Append `-${data.aws_caller_identity.current.account_id}` (`ai-code-reviewer-reports-<AWS_ACCOUNT_ID>`). |
| **3** | **`not eligible for Free Tier` on `t3.medium`** | AWS Free Plan blocks `t3.medium` node groups. | Use **`3x t3.small`** (already in `deploy the project.md` / `main.tf`). If stuck `CREATE_FAILED`, re-run with `-replace='module.eks.module.eks_managed_node_group["default"].aws_eks_node_group.this[0]'`. |
| **4** | **GitHub Actions `AssumeRoleWithWebIdentity` failed** | GitHub can send immutable `sub` claim `repo:<OWNER>@<OWNER_ID>/<REPO>@<REPO_ID>:*`. | Look up exact `sub` in CloudTrail and add both patterns to `github-actions-ai-reviewer` trust policy ([Section 5.5](#55-if-github-actions-fails-with-stsassumerolewithwebidentity-cloudtrail-fix)). |
| **5** | **GitHub delivery: `failed to connect to host`** | Wrong Webhook URL (`placeholder.com`, old deleted ALB, or **`https://`** instead of **`http://`** — [ingress.yaml](../infra/k8s/ingress.yaml) only listens on port `80`). | Print fresh `$ALB` in [Step 15.5](#155-get-your-real-public-alb-url-webhook-url-source) and set **`http://$ALB/webhook/github`**. |
| **6** | **`Invoke-RestMethod : Invalid URI: The hostname could not be parsed`** | Ran `"http://<ALB_ADDRESS>/health"` literally instead of replacing `<ALB_ADDRESS>`. | Capture `$ALB` into a variable first, then run `Invoke-RestMethod -Uri "http://$ALB/health"`. |
| **7** | **Old delivery stayed red with `"events": []`** | Old GitHub deliveries are **frozen historical snapshots**. | Check the **newest timestamp** at the top of **Recent Deliveries** after triggering a new event or clicking **Redeliver**. |
| **8** | **Redelivery returned `200`, but new PRs never fired webhooks** | **`Permissions & events`** is a **separate sidebar page with its own green Save button**. | Check **`Pull request`** (NOT `Pull request review`) → click **Save changes** → check `settings/installations/<ID>` for pending approvals. |
| **9** | **Newly created/updated `app-secrets` didn't take effect** | Existing pods don't auto-reload Kubernetes Secrets (e.g., `gateway` was 19m old while `app-secrets` was 1s old). | Run `kubectl rollout restart deployment` after any secret change. |
| **10** | **PR posted summary only — NO inline comments** | GitHub `/pulls/{n}/reviews` is **all-or-nothing `422`**: 1 miscounted line (e.g., `eval()` on line `4` instead of `3`) dropped *all* inline comments. | **Fixed (`bad0de0`):** [graph.py](../services/orchestrator/graph.py) annotates `[L<num>]` diff lines + fixes `operator.add` doubling; [reviewer/main.py](../services/reviewer/main.py) validates each line against the real PR diff. |
| **11** | **Added `test4.py` to existing PR #4 (still got summary-only)** | GitHub sends the **entire** PR diff, so old `test_code.py` / `test2.py` / `test3.py` stayed in the review batch before the fix deployed. | Push the fix **and** test in a **fresh branch from `main`** with a single file (`test4.py`). |
| **12** | **PowerShell `kubectl exec ... python -c $py` threw `SyntaxError`** | PowerShell 5.1 strips/mangles `"""` triple quotes inside CLI arguments. | Pipe Python via **stdin**: `@' ... '@ \| kubectl exec -i deployment/<svc> -- python -`. |
| **13** | **`evaluate`, `grafana`, `alertmanager` stuck `Pending` (`3 Too many pods`)** | **`t3.small` allows only `11` pods/node** (`3 × 11 = 33` max, including DaemonSets!). | Disable Alertmanager & Pushgateway (`--set alertmanager.enabled=false --set prometheus-pushgateway.enabled=false`), lower `orchestrator-hpa` `minReplicas` to `1`, and scale demo deployments to `1` (or enable VPC CNI Prefix Delegation for 110 pods/node on new nodes). |
| **14** | **Grafana NLB stayed empty (`OperationNotPermitted`)** | AWS blocked creating a **2nd** Load Balancer (ALB already used by `gateway-ingress`). | Install/patch Grafana as **`ClusterIP`** and use `port-forward` (saves ~\$18/mo). |
| **15** | **Grafana `port-forward 3000:80` failed & browser refused `localhost:3000`** | Port `3000` was busy on Windows; forwarded `3001:80`, then opened `localhost:3000`. | Forward **`3001:80`** and open **`http://localhost:3001`**. |
| **16** | **Grafana Dashboards page was empty** | Fresh Grafana has no pre-loaded data sources or dashboards. | Add Prometheus (`http://prometheus-server.monitoring.svc.cluster.local`), then **Dashboards → New ▾ → Import** [grafana-dashboard.json](../monitoring/grafana-dashboard.json). |
| **17** | **`prometheus.yml` ConfigMap wasn't needed** | [prometheus.yml](../monitoring/prometheus.yml) uses short DNS names (`gateway:8000`), and the Helm chart ignores a separate `prometheus-config` ConfigMap. | Skip creating `prometheus-config` — Helm scrapes all 5 services automatically via their `prometheus.io/scrape: "true"` annotations. |
| **18** | **HPA showed `<unknown>` / PVCs briefly `Pending` after Helm install** | `orchestrator-hpa` needs **`metrics-server`**; PVCs wait until **`aws-ebs-csi-driver`** becomes `ACTIVE`. | Install `metrics-server` ([Step 17.1](#171-install-metrics-server-required-for-orchestrator-hpa)) and wait until `describe-addon` prints `ACTIVE`. |
| **19** | **`evaluate` crashed: `pyarrow requires NumPy 2.0 or newer, found 1.26.4`** | `ragas==0.1.21` pins `numpy 1.26.4`; unpinned `datasets` pulled newer `pyarrow`. | **Fixed (`fc1ffb9`):** [scripts/Dockerfile](../scripts/Dockerfile) pins `"datasets<3.0.0" "pyarrow<18.0.0"`. |
| **20** | **`evaluate` hung 10m even after pod crashed** | Double `--for=condition=complete --for=condition=failed` in `kubectl wait` doesn't reliably OR across versions. | **Fixed (`fc1ffb9`):** [evaluate.yml](../.github/workflows/evaluate.yml) uses a 5s polling loop on `.status.succeeded` / `.status.failed`. |
| **21** | **Fixed `evaluate.yml` still ran old `kubectl wait`** | Clicked **Re-run jobs** on an old run (replays the old commit snapshot), or viewed old cancelled run `#1`. | Trigger a **new** run via **Actions → Evaluate → `Run workflow`** on `main` and open the latest run. |
| **22** | **`evaluate` got `401 invalid_api_key` (`sk-live-...`) & printed `Mean Faithfulness: nan`** | Local [evaluate-job.yaml](../infra/k8s/evaluate-job.yaml) (with `OPENAI_BASE_URL`) wasn't pushed to `main`, so GitHub sent `sk-live-...` to `api.openai.com`. In Python, `nan < 0.7` is `False`, so CI exited `0`! | Push `infra/k8s/configmap.yaml` and `infra/k8s/evaluate-job.yaml` to `main` and confirm `app-config` has `OPENAI_BASE_URL`. *(Note: `answer_relevancy` also calls `/embeddings`.)* |
| **23** | **`learner` `patterns` table had fewer items than expected** | [learner/main.py](../services/learner/main.py) filters strictly for lowercase `["warning", "error"]` (skips `"HIGH"` / `"info"`). | Expected behavior — merge a PR containing `warning`/`error` findings. |
| **24** | **Silent failures in `webhook-worker` & `orchestrator`** | `webhook-worker` doesn't call `raise_for_status()` on `orchestrator`; `orchestrator` catches `HTTPError` when calling `reviewer` and returns `202`. | Always check `orchestrator` and `reviewer` logs directly plus DB tables — never rely on Celery `succeeded` alone. |
| **25** | **Webhook returns `401` / `404`** | `404`: missing `/webhook/github`. `401`: `GITHUB_WEBHOOK_SECRET` mismatch. | Fix URL/secret, re-push `app-secrets`, and run `kubectl rollout restart deployment gateway`. |
| **26** | **`You must be logged in to the server` / `VPC limit exceeded`** | Missing `$env:AWS_PROFILE = "github_code_reviewer"` or stale kubeconfig; default AWS quota is **5 VPCs/region**. | Set `$env:AWS_PROFILE`, re-run `aws eks update-kubeconfig`, or delete an unused VPC. |
| **27** | **`CrashLoopBackOff` / `ImagePullBackOff`** | Bad `DATABASE_URL` (must start with `postgresql+asyncpg://`), missing key in `app-secrets` (`DATA` ≠ 8), bad `REDIS_URL`, or missing ECR image. | Check `kubectl logs <POD> --previous` and `kubectl describe pod <POD>`. |
| **28** | **Pre-push hygiene in [secret.yaml](../infra/k8s/secret.yaml)** | Commented-out old endpoints / App ID still exist on lines 12, 23, and 27. | Keep `secret.yaml` placeholder-only and check `git status` before committing. |
| **29** | **`terraform destroy` risks leftover bills or IAM detach error** | Manually added `aws-ebs-csi-driver`, `AmazonEBSCSIDriverPolicy`, monitoring PVCs, and S3 objects live outside Terraform state. | Follow exact **Phase 20 Zero-Bill Teardown** order and verify all 10 AWS CLI checks print empty. |

---

## Progress Tracker

| Phase | Description | Status |
|---|---|---|
| Phase 1 | Accounts You Need | `[ ]` |
| Phase 2 | Install Tools on Windows | `[ ]` |
| Phase 3 | AWS Profile & GitHub OIDC Role | `[ ]` |
| Phase 4 | GitHub Repository Setup | `[ ]` |
| Phase 5 | Create GitHub App (and Check `Pull request` Event!) | `[ ]` |
| Phase 6 | Langfuse Setup | `[ ]` |
| Phase 7 | OpenAI / Custom LLM API Key | `[ ]` |
| Phase 8 | Provision AWS Infrastructure with Terraform | `[ ]` |
| Phase 9 | Configure 3 GitHub Repository Secrets | `[ ]` |
| Phase 10 | First Build via GitHub Actions | `[ ]` |
| Phase 11 | Connect `kubectl` to EKS | `[ ]` |
| Phase 12 | Store 8 Secrets in Infisical & Push `app-secrets` | `[ ]` |
| Phase 13 | Apply Kubernetes Manifests & ALB Controller | `[ ]` |
| Phase 14 | Re-run CI/CD `deploy` Jobs | `[ ]` |
| Phase 15 | Set Up Prometheus & Grafana (Port-Forward) | `[ ]` |
| Phase 16 | Verify Langfuse Tracing | `[ ]` |
| Phase 17 | Update GitHub App Webhook URL (`http://`) | `[ ]` |
| Phase 18 | End-to-End PR Test & Check `learner` Patterns | `[ ]` |
| Phase 19 | RAGAS Evaluation (`Run workflow`) & Health Checks | `[ ]` |
| Phase 20 | Zero-Bill Teardown & 10-Check Audit | `[ ]` |

---

## Table of Contents

1. [What This System Does](#1-what-this-system-does)
2. [Architecture Overview](#2-architecture-overview)
3. [Phase 1 — Accounts You Need](#3-phase-1--accounts-you-need)
4. [Phase 2 — Install Tools on Windows](#4-phase-2--install-tools-on-windows)
5. [Phase 3 — AWS Account Setup](#5-phase-3--aws-account-setup)
6. [Phase 4 — GitHub Repository Setup](#6-phase-4--github-repository-setup)
7. [Phase 5 — Create GitHub App](#7-phase-5--create-github-app)
8. [Phase 6 — Langfuse Setup](#8-phase-6--langfuse-setup)
9. [Phase 7 — OpenAI / Custom LLM API Key](#9-phase-7--openai--custom-llm-api-key)
10. [Phase 8 — Provision AWS Infrastructure with Terraform](#10-phase-8--provision-aws-infrastructure-with-terraform)
11. [Phase 9 — Configure GitHub Secrets (3 Only)](#11-phase-9--configure-github-secrets-3-only)
12. [Phase 10 — First Build via GitHub Actions](#12-phase-10--first-build-via-github-actions)
13. [Phase 11 — Connect kubectl to EKS](#13-phase-11--connect-kubectl-to-eks)
14. [Phase 12 — Set Up Infisical & Push `app-secrets`](#14-phase-12--set-up-infisical--push-app-secrets)
15. [Phase 13 — Apply Kubernetes Manifests & ALB Controller](#15-phase-13--apply-kubernetes-manifests--alb-controller)
16. [Phase 14 — Re-run CI/CD `deploy` Jobs](#16-phase-14--re-run-cicd-deploy-jobs)
17. [Phase 15 — Set Up Prometheus & Grafana](#17-phase-15--set-up-prometheus--grafana)
18. [Phase 16 — Verify Langfuse Tracing](#18-phase-16--verify-langfuse-tracing)
19. [Phase 17 — Update GitHub App Webhook URL](#19-phase-17--update-github-app-webhook-url)
20. [Phase 18 — End-to-End Pull Request Test](#20-phase-18--end-to-end-pull-request-test)
21. [Phase 19 — Weekly RAGAS Evaluation & Health Checks](#21-phase-19--weekly-ragas-evaluation--health-checks)
22. [Phase 20 — Zero-Bill Teardown & Complete Cleanup](#22-phase-20--zero-bill-teardown--complete-cleanup)
23. [Cost Estimate](#23-cost-estimate)

---

## 1. What This System Does

When a developer opens or updates a Pull Request on any repository where your GitHub App is installed:

1. GitHub sends a signed webhook (`POST /webhook/github`) to your public AWS Application Load Balancer (ALB).
2. **`gateway`** (port `8000`) verifies GitHub's HMAC-SHA256 signature and forwards valid events to `webhook`.
3. **`webhook`** (port `8001`) filters PR events, deduplicates by `head_sha` in PostgreSQL, queues a lightweight job in Redis (`webhook` queue), and returns `202 Accepted` immediately.
4. **`webhook-worker`** pops the job from Redis and calls `http://orchestrator:8002/analyze`.
5. **`orchestrator`** (port `8002`) downloads the real git diff, loads the top 10 learned team patterns from PostgreSQL, and runs **4 parallel LangGraph agents**:
   - `static_analysis` — complexity, unused variables, bad naming
   - `security` — OWASP Top 10, hardcoded secrets, SQL injection
   - `style` — formatting, readability, **plus learned team patterns**
   - `architecture` — separation of concerns, error handling, dependency usage
6. `orchestrator` annotates exact `[L<num>]` line numbers, deduplicates findings (`raw_findings` → `findings`), saves them to PostgreSQL, and forwards them to **`reviewer`** (`http://reviewer:8003/post-review`).
7. **`reviewer`** validates every line against the real PR diff (dropping only bad inline items instead of all of them), posts inline comments + summary on GitHub, and marks the PR `reviewed`.
8. When the PR is **merged**, `webhook` queues a job on Redis (`learning` queue) → **`learner-worker`** → **`learner`** (`http://learner:8004/learn`) upserts lowercase `warning`/`error` findings into `patterns`.

---

## 2. Architecture Overview

```text
GitHub Webhook (metadata only)
    |
    v
AWS Application Load Balancer (ALB, HTTP port 80 -> target-type: ip)
    |
    v
gateway (:8000)                  <- verifies HMAC-SHA256 signature (no DB/Redis creds)
    |  POST /events
    v
webhook (:8001)                  <- deduplicates head_sha, writes RDS, replies 202
    |  LPUSH "webhook"
    v
ElastiCache Redis 7.0 (:6379)    <- queues: "webhook" & "learning"
    |  BRPOP -Q webhook
    v
webhook-worker                   <- Celery worker -> POST http://orchestrator:8002/analyze
    |
    v
orchestrator (:8002, HPA)        <- fetches diff, loads top 10 patterns, 4 parallel agents:
    +-- static_analysis  -+
    +-- security          +-- parallel LangGraph fan-out (+ Langfuse tracing)
    +-- style             |
    +-- architecture     -+
    |  merge_node -> save findings -> POST /post-review
    v
reviewer (:8003)                 <- validates diff lines, posts inline comments, marks reviewed

[On PR Merge: action == "closed" && merged == true]
webhook -> Redis "learning" -> learner-worker -> learner (:8004) -> upsert `patterns`

Infrastructure:
- EKS v1.32          : 3x t3.small nodes (Free Plan eligible; 11 pods/node = 33 max)
- RDS PostgreSQL 15  : db.t3.micro, 20 GB (`pull_requests`, `findings`, `patterns`)
- ElastiCache Redis  : cache.t3.micro (0.5 GB RAM)
- ECR (6 repos)      : gateway, webhook, orchestrator, reviewer, learner, evaluate
- S3 Bucket          : ai-code-reviewer-reports-<AWS_ACCOUNT_ID>
- Infisical (`prod`) : vault for all 8 runtime secrets -> EKS `app-secrets`
- Monitoring         : Prometheus + Grafana (ClusterIP + port-forward 3001)
- Observability      : Langfuse Cloud
```

---

## 3. Phase 1 — Accounts You Need

Create all 5 accounts before starting:

### 3.1 AWS Account
1. Go to https://aws.amazon.com → **Create an AWS Account**.
2. Complete email, payment method, and phone verification.
3. Choose **Basic support** (free) and log in at https://console.aws.amazon.com.

### 3.2 GitHub Account
1. Sign in to https://github.com as `Shivanshvyas1729` (or your fork owner).

### 3.3 OpenAI (or Custom OpenAI-Compatible Provider)
1. **Standard OpenAI:** https://platform.openai.com → **Billing** → load at least **\$10** credits and set a monthly cap (e.g., **\$20**).
2. **Custom provider:** Keep both your API key (e.g., `sk-live-...`) and your `OPENAI_BASE_URL` (e.g., `https://aicredits.in/v1`).

### 3.4 Langfuse Account (Free Tier)
1. Go to https://langfuse.com → **Get Started Free**.
2. Create a project named `ai-code-reviewer`.
3. Note your region from the browser URL bar:
   - US: `https://us.cloud.langfuse.com`
   - EU: `https://cloud.langfuse.com`

### 3.5 Infisical Account (Free Tier)
1. Go to https://app.infisical.com and sign up.
2. Create a project named **`ai-code-reviewer`**.
3. Open its **`prod`** environment (you will paste all 8 secrets here in Phase 12).

---

## 4. Phase 2 — Install Tools on Windows

Install these **6 tools** (run PowerShell as Administrator when installing):

1. **AWS CLI v2:** https://docs.aws.amazon.com/cli/latest/userguide/install-cliv2-windows.html
2. **Terraform:** https://developer.hashicorp.com/terraform/install (Windows AMD64)
3. **kubectl:** https://kubernetes.io/docs/tasks/tools/install-kubectl-windows/
4. **Git:** https://git-scm.com/download/win
5. **Helm:** https://helm.sh/docs/intro/install/ (windows-amd64)
6. **Infisical CLI:** `winget install infisical.infisical`

Open a **fresh PowerShell window** and verify all 6 show version numbers:

```powershell
aws --version
```
```powershell
terraform --version
```
```powershell
kubectl version --client
```
```powershell
git --version
```
```powershell
helm version
```
```powershell
infisical --version
```

---

## 5. Phase 3 — AWS Account Setup

### 5.1 Create an IAM User for Local CLI Access
1. AWS Console → **IAM** → **Users** → **Create user**.
2. Username: `github_code_reviewer` → **Next**.
3. Select **Attach policies directly** → check **`AdministratorAccess`** → **Next** → **Create user**.
4. Open the user → **Security credentials** tab → **Create access key**.
5. Choose **Command Line Interface (CLI)** → check confirmation → **Create access key**.
6. **IMPORTANT: Copy both keys into Notepad right now.** AWS never shows the Secret Access Key again.

### 5.2 Configure Named AWS CLI Profile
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

Activate this profile *(run this in **every** new PowerShell window!)*:
```powershell
$env:AWS_PROFILE = "github_code_reviewer"
```

Verify it works:
```powershell
aws sts get-caller-identity
```
Save the 12-digit **`Account`** number. This is your **`AWS_ACCOUNT_ID`**.

### 5.3 Create GitHub OIDC Identity Provider (One-Time)
1. AWS Console → **IAM** → **Identity providers** → **Add provider**. *(Skip if `token.actions.githubusercontent.com` already exists.)*
2. Provider type: **OpenID Connect**.
3. Provider URL: `https://token.actions.githubusercontent.com` → click **Get thumbprint**.
4. Audience: `sts.amazonaws.com` → click **Add provider**.

### 5.4 Create IAM Role `github-actions-ai-reviewer`
1. AWS Console → **IAM** → **Roles** → **Create role**.
2. Trusted entity type: **Web identity**.
3. Identity provider: `token.actions.githubusercontent.com`.
4. Audience: `sts.amazonaws.com`.
5. Add condition:
   - Operator: `StringLike`
   - Key: `token.actions.githubusercontent.com:sub`
   - Value: `repo:Shivanshvyas1729/GitHub-PR-Code-Reviewer:*` *(must match your `git remote -v`)*
6. Attach **`AdministratorAccess`**.
7. **Exact role name** (hardcoded in [main.tf](../infra/terraform/main.tf)): **`github-actions-ai-reviewer`**.
8. Click **Create role**, open it, and copy its **ARN**.
   - Format: `arn:aws:iam::<AWS_ACCOUNT_ID>:role/github-actions-ai-reviewer`
   - **Save this.** It is your **`AWS_ROLE_ARN`**.

### 5.5 If GitHub Actions Fails With `sts:AssumeRoleWithWebIdentity` (CloudTrail Fix)
GitHub can send an immutable numeric-ID `sub` claim (`repo:<OWNER>@<OWNER_ID>/<REPO>@<REPO_ID>:ref:refs/heads/main`). Check the exact claim GitHub sent:

```powershell
aws cloudtrail lookup-events `
  --lookup-attributes AttributeKey=EventName,AttributeValue=AssumeRoleWithWebIdentity `
  --max-results 1 --region us-east-1 `
  --query "Events[0].CloudTrailEvent" --output text |
  ConvertFrom-Json | Select-Object errorCode, errorMessage, @{N='sub';E={$_.userIdentity.userName}} | Format-List
```

Then update the trust policy (replace `<AWS_ACCOUNT_ID>`, `<OWNER_ID>`, `<REPO_ID>`):

```powershell
$policy = @'
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": { "Federated": "arn:aws:iam::<AWS_ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com" },
      "Action": "sts:AssumeRoleWithWebIdentity",
      "Condition": {
        "StringEquals": { "token.actions.githubusercontent.com:aud": "sts.amazonaws.com" },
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

*(If thumbprints are missing, run `aws iam update-open-id-connect-provider-thumbprint --open-id-connect-provider-arn "arn:aws:iam::<AWS_ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com" --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1 1c58a3a8518e8759bf075b76b750d4f2df264fcd`.)*

---

## 6. Phase 4 — GitHub Repository Setup

Verify your remote matches `Shivanshvyas1729/GitHub-PR-Code-Reviewer`:

```powershell
git remote -v
```

Expected output:
```text
origin  https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer.git (fetch)
origin  https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer.git (push)
```

- If Git asks for a password on push, use a **Classic Personal Access Token** (`ghp_...`, scopes: `repo` + `workflow`) — do **not** put `ghp_...` into GitHub Secrets or Infisical.
- Confirm `.env`, `*.pem`, `*.key`, `.terraform/`, `*.tfstate`, `*.tfvars`, and `CODE/` are ignored by [.gitignore](../.gitignore).

---

## 7. Phase 5 — Create GitHub App

1. GitHub → Profile picture → **Settings** → **Developer settings** → **GitHub Apps** → **New GitHub App**.
2. Fill in **General**:
   - **GitHub App name:** Globally unique (e.g., `ai-code-reviewer-project`)
   - **Homepage URL:** `https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer`
   - **Webhook Active:** **Checked**
   - **Webhook URL:** `https://placeholder.com` *(you will replace this with `http://<ALB>/webhook/github` in Phase 17)*
   - **Webhook secret:** Invent a long random string. **Save this as `GITHUB_WEBHOOK_SECRET`.**
3. Set **Repository permissions**:
   - **Contents:** `Read-only`
   - **Pull requests:** `Read and write`
   - Leave all others as `No access`.
4. **Subscribe to events (`Permissions & events` page — SEPARATE Save button!):**
   - Click **`Permissions & events`** in the left sidebar *(saving `General` does **NOT** save events!)*.
   - Check **`Pull request`** *(do NOT confuse with `Pull request review` or `Pull request review comment`)*.
   - Click the green **`Save changes`** button at the bottom of that page.
5. **Where can this app be installed?** Select **Any account** (or **Only on this account**).
6. Click **Create GitHub App**.
7. **Save `GITHUB_APP_ID`:** Copy the numeric **App ID** near the top (6–7 digits).
8. **Save `GITHUB_APP_PRIVATE_KEY`:** Scroll to **Private keys** → **Generate a private key** → open the downloaded `.pem` file in Notepad → `Ctrl+A`, `Ctrl+C` (keep `-----BEGIN RSA PRIVATE KEY-----` through `-----END RSA PRIVATE KEY-----`).
9. **Install App:** Left sidebar → **Install App** → **Install** on your account → **Only select repositories** → pick your test repository → **Install**.
   - *(Verify anytime at `https://github.com/settings/installations/<INSTALLATION_ID>` that your repo is listed and no yellow permission banner is pending.)*

---

## 8. Phase 6 — Langfuse Setup

Langfuse is already wired into [services/orchestrator/graph.py](../services/orchestrator/graph.py) via `from langfuse.openai import OpenAI`.

1. Open your Langfuse project `ai-code-reviewer`.
2. Go to **Settings** → **API Keys** → **Create new API key**.
3. Save:
   - **`LANGFUSE_PUBLIC_KEY`** (`pk-lf-...`)
   - **`LANGFUSE_SECRET_KEY`** (`sk-lf-...`)
   - **`LANGFUSE_HOST`** (`https://us.cloud.langfuse.com` for US or `https://cloud.langfuse.com` for EU)

---

## 9. Phase 7 — OpenAI / Custom LLM API Key

- **Standard OpenAI:** https://platform.openai.com → Profile → **API keys** → **Create new secret key** → save `sk-proj-...`.
- **Custom OpenAI-compatible provider:** Save your API key (e.g., `sk-live-...`) **and** confirm `OPENAI_BASE_URL` is set in both [infra/k8s/configmap.yaml](../infra/k8s/configmap.yaml) and [infra/k8s/evaluate-job.yaml](../infra/k8s/evaluate-job.yaml) (and **pushed to `main`**!).

---

## 10. Phase 8 — Provision AWS Infrastructure with Terraform

Make sure `$env:AWS_PROFILE = "github_code_reviewer"` is active in this PowerShell window.

### 10.1 Go to `infra/terraform`
```powershell
cd infra/terraform
```

### 10.2 Initialize Terraform
```powershell
terraform init
```
Expected output: `Terraform has been successfully initialized!`

### 10.3 Preview What Terraform Will Create
```powershell
terraform plan -var="cluster_name=ai-code-reviewer" -var="db_password=YourStrongPassword123!" -var="environment=production"
```
- Swap `YourStrongPassword123!` with your own strong password (avoid `@`, `/`, `:`).
- **Save this exact password** — you need it for `DATABASE_URL` (Phase 12) and `terraform destroy` (Phase 20).

### 10.4 Create Everything on AWS (15–25 Minutes)
```powershell
terraform apply -var="cluster_name=ai-code-reviewer" -var="db_password=YourStrongPassword123!" -var="environment=production"
```
Type `yes` and press Enter.

Expected output: `Apply complete! Resources: <N> added, 0 changed, 0 destroyed.`

*(On AWS Free Plan accounts, use **`3x t3.small`** nodes and S3 bucket `ai-code-reviewer-reports-<AWS_ACCOUNT_ID>` to avoid `not eligible for Free Tier` and `BucketAlreadyExists`.)*

### 10.5 Save All Terraform Outputs
```powershell
terraform output
```
```powershell
cd ../..
```

Expected output (example format):
```text
eks_cluster_endpoint = "https://XXXXX.gr7.us-east-1.eks.amazonaws.com"
rds_endpoint         = "ai-code-reviewer-postgres.XXXX.us-east-1.rds.amazonaws.com:5432"
redis_endpoint       = "ai-code-reviewer-redis.XXXX.0001.use1.cache.amazonaws.com:6379"
ecr_gateway_url      = "123456789012.dkr.ecr.us-east-1.amazonaws.com/gateway"
ecr_webhook_url      = "123456789012.dkr.ecr.us-east-1.amazonaws.com/webhook"
ecr_orchestrator_url = "123456789012.dkr.ecr.us-east-1.amazonaws.com/orchestrator"
ecr_reviewer_url     = "123456789012.dkr.ecr.us-east-1.amazonaws.com/reviewer"
ecr_learner_url      = "123456789012.dkr.ecr.us-east-1.amazonaws.com/learner"
```
**Save `rds_endpoint` (with `:5432`) and `redis_endpoint` (with `:6379`)** — you will paste them in Phase 12.

---

## 11. Phase 9 — Configure GitHub Secrets (3 Only)

1. Go to https://github.com/Shivanshvyas1729/GitHub-PR-Code-Reviewer
2. Click **Settings** → **Secrets and variables** → **Actions** → **New repository secret**.
3. Add **exactly these 3 secrets**:

| Secret Name | Value |
|---|---|
| `AWS_ACCOUNT_ID` | Your 12-digit number from Phase 3.2 |
| `AWS_ROLE_ARN` | `arn:aws:iam::<AWS_ACCOUNT_ID>:role/github-actions-ai-reviewer` |
| `EKS_CLUSTER_NAME` | `ai-code-reviewer` |

Do **NOT** add `OPENAI_API_KEY`, `DATABASE_URL`, `REDIS_URL`, `LANGFUSE_*`, or `GITHUB_*` here — all 8 runtime secrets go into **Infisical / `app-secrets`** (Phase 12).

---

## 12. Phase 10 — First Build via GitHub Actions

> **Expected on the first run:** `test` and `build-and-push` turn **Green**. `deploy` turns **Red** (`deployments.apps "..." not found`) because the Kubernetes Deployments haven't been created yet — fixed in Phase 13–14!

### 12.1 Check `git status` & Push
Make sure `.env`, `*.pem`, `*.tfstate`, `*.tfvars`, and `CODE/` do **not** appear, and keep [secret.yaml](../infra/k8s/secret.yaml) placeholder-only:

```powershell
git status
```
```powershell
git add .
```
```powershell
git commit -m "chore: updated CI/CD, infisical config, and parameterized k8s manifests"
```
```powershell
git push -u origin main
```

### 12.2 Verify All 5 Docker Images Landed in ECR
```powershell
"gateway","webhook","orchestrator","reviewer","learner" | ForEach-Object {
  Write-Host "--- $_ ---"
  aws ecr list-images --repository-name $_ --query "imageIds[].imageTag" --output text
}
```
Expected: each service prints `latest` and a 40-character commit SHA.

*(If any service didn't trigger, use the **Auto-Trigger `deploy.txt`** command at the top of this guide!)*

---

## 13. Phase 11 — Connect `kubectl` to EKS

```powershell
aws eks update-kubeconfig --name ai-code-reviewer --region us-east-1
```

Verify your nodes are ready:
```powershell
kubectl get nodes
```

Expected output:
```text
NAME                         STATUS   ROLES    AGE   VERSION
ip-10-0-1-xxx.ec2.internal   Ready    <none>   5m    v1.32.x
ip-10-0-2-xxx.ec2.internal   Ready    <none>   5m    v1.32.x
ip-10-0-2-yyy.ec2.internal   Ready    <none>   5m    v1.32.x
```

---

## 14. Phase 12 — Set Up Infisical & Push `app-secrets`

### 14.1 Add All 8 Keys in Infisical Dashboard (`prod` env)

| Key Name (Exact) | Value to Enter | Where It Comes From |
|---|---|---|
| `GITHUB_WEBHOOK_SECRET` | `<GITHUB_WEBHOOK_SECRET>` | Random secret from Phase 5 |
| `GITHUB_APP_ID` | Numeric App ID | GitHub App settings page (Phase 5) |
| `GITHUB_APP_PRIVATE_KEY` | Full `.pem` contents | Downloaded `.pem` key (Phase 5) |
| `OPENAI_API_KEY` | `sk-proj-...` (or `sk-live-...`) | OpenAI / custom provider (Phase 7) |
| `LANGFUSE_PUBLIC_KEY` | `pk-lf-...` | Langfuse settings (Phase 6) |
| `LANGFUSE_SECRET_KEY` | `sk-lf-...` | Langfuse settings (Phase 6) |
| `DATABASE_URL` | `postgresql+asyncpg://dbadmin:YourStrongPassword123!@<rds_endpoint>/codereviewer` | `db_password` + `terraform output rds_endpoint` (Phase 8.5) |
| `REDIS_URL` | `redis://<redis_endpoint>/0` | `terraform output redis_endpoint` (Phase 8.5; no password) |

*(Keep `postgresql+asyncpg://` — [evaluate.py](../scripts/evaluate.py) strips `+asyncpg` automatically for `psycopg2`.)*

### 14.2 Option A (Recommended) — Export UTF-8 No-BOM & Push via Infisical CLI
```powershell
infisical login
```
```powershell
infisical init
```
```powershell
$envContent = (infisical export --env=prod --format=dotenv) -join "`n"
[System.IO.File]::WriteAllText("$PWD\.env", $envContent, (New-Object System.Text.UTF8Encoding($false)))
```
```powershell
kubectl create secret generic app-secrets --from-env-file=.env --dry-run=client -o yaml | kubectl apply -f -
```
```powershell
kubectl get secret app-secrets
```

Expected output:
```text
secret/app-secrets created
NAME          TYPE     DATA   AGE
app-secrets   Opaque   8      5s
```

### 14.3 Option B (Quick Backup) — Push Manually Without Infisical
Never edit [infra/k8s/secret.yaml](../infra/k8s/secret.yaml). Run:
```powershell
kubectl create secret generic app-secrets `
  --from-literal=GITHUB_WEBHOOK_SECRET="<GITHUB_WEBHOOK_SECRET>" `
  --from-literal=GITHUB_APP_ID="<GITHUB_APP_ID>" `
  --from-file=GITHUB_APP_PRIVATE_KEY="C:\path\to\your-github-app.pem" `
  --from-literal=OPENAI_API_KEY="sk-proj-<YOUR_KEY>" `
  --from-literal=LANGFUSE_PUBLIC_KEY="pk-lf-<YOUR_KEY>" `
  --from-literal=LANGFUSE_SECRET_KEY="sk-lf-<YOUR_KEY>" `
  --from-literal=DATABASE_URL="postgresql+asyncpg://dbadmin:YourStrongPassword123!@<rds_endpoint>/codereviewer" `
  --from-literal=REDIS_URL="redis://<redis_endpoint>/0" `
  --dry-run=client -o yaml | kubectl apply -f -
```

Verify all 8 key names exist (without printing secret values):
```powershell
(kubectl get secret app-secrets -o json | ConvertFrom-Json).data.PSObject.Properties.Name | Sort-Object
```

> **Important:** Whenever you create or update `app-secrets` **after** pods are already running, run:
> ```powershell
> kubectl rollout restart deployment
> ```

---

## 15. Phase 13 — Apply Kubernetes Manifests & ALB Controller

### 15.1 Apply `configmap.yaml`
First check [infra/k8s/configmap.yaml](../infra/k8s/configmap.yaml):
- `LANGFUSE_HOST` matches your Langfuse region (US vs EU).
- If using a custom LLM provider, `OPENAI_BASE_URL` is set **and pushed to `main`** (along with `infra/k8s/evaluate-job.yaml`).

```powershell
kubectl apply -f infra/k8s/configmap.yaml
```
Expected output: `configmap/app-config created` (or `unchanged`).

### 15.2 Run Database Migration Job
```powershell
$AWS_ACCOUNT_ID = aws sts get-caller-identity --query Account --output text
echo $AWS_ACCOUNT_ID
```
```powershell
(Get-Content infra/k8s/migration-job.yaml) -replace '\$\{AWS_ACCOUNT_ID\}', $AWS_ACCOUNT_ID | kubectl apply -f -
```
```powershell
kubectl wait --for=condition=complete job/db-migrate --timeout=120s
```
```powershell
kubectl delete job db-migrate --ignore-not-found
```
Expected output: `job.batch/db-migrate condition met`. *(If it fails, inspect `kubectl logs job/db-migrate`.)*

### 15.3 Deploy All 5 APIs, 2 Celery Workers & HPA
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
*(Do **not** apply `secret.yaml`, `infisical-secret.yaml`, or raw `evaluate-job.yaml`.)*

**If using `3x t3.small` (11 pods/node = 33 max) with Prometheus + Grafana + `evaluate`:**
Run these 2 lines now so you keep plenty of free pod slots (and let `orchestrator-hpa` visibly scale `1 → 2+` in demos!):
```powershell
kubectl patch hpa orchestrator-hpa --type=merge -p '{"spec":{"minReplicas":1}}'
```
```powershell
kubectl scale deployment gateway webhook webhook-worker orchestrator reviewer learner --replicas=1
```

### 15.4 Install AWS Load Balancer Controller & Apply Ingress
```powershell
$VPC_ID = aws eks describe-cluster --name ai-code-reviewer --region us-east-1 --query "cluster.resourcesVpcConfig.vpcId" --output text
```
```powershell
helm repo add eks https://aws.github.io/eks-charts
helm repo update
```
```powershell
helm install aws-load-balancer-controller eks/aws-load-balancer-controller `
  -n kube-system `
  --set clusterName=ai-code-reviewer `
  --set serviceAccount.create=true `
  --set region=us-east-1 `
  --set vpcId=$VPC_ID
```
```powershell
kubectl rollout status deployment/aws-load-balancer-controller -n kube-system --timeout=120s
```
```powershell
kubectl apply -f infra/k8s/ingress.yaml
```
Expected output: `ingress.networking.k8s.io/gateway-ingress created`.

### 15.5 Get Your REAL Public ALB URL (Webhook URL Source)
AWS auto-generates this hostname ~2–4 minutes after `ingress.yaml` is applied — and **creates a brand-new hostname every time you destroy & redeploy**.

```powershell
kubectl get pods
```
```powershell
kubectl get pods -A --field-selector=status.phase=Pending
```
```powershell
$ALB = kubectl get ingress gateway-ingress -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
echo "ALB: $ALB"
echo "Webhook URL: http://$ALB/webhook/github"
```
```powershell
Invoke-RestMethod -Uri "http://$ALB/health"
```

Expected output (example format):
```text
ALB: k8s-default-gatewayi-d0c66c7699-480635705.us-east-1.elb.amazonaws.com
Webhook URL: http://k8s-default-gatewayi-d0c66c7699-480635705.us-east-1.elb.amazonaws.com/webhook/github
status : ok
```
- **AWS Console backup:** **EC2 → Load Balancers** → click `k8s-default-gatewayi-...` → copy **DNS name**.
- **Save this URL.** You will paste it into GitHub App settings in Phase 17 (with **`http://`**, NOT `https://`).

---

## 16. Phase 14 — Re-run CI/CD `deploy` Jobs

1. Go to GitHub → **Actions**.
2. Open each of the 5 Phase 10 runs (`Gateway CI/CD`, `Webhook CI/CD`, `Orchestrator CI/CD`, `Reviewer CI/CD`, `Learner CI/CD`).
3. Click **`Re-run failed jobs`** on each *(or use the **Auto-Trigger `deploy.txt`** command at the top of this guide!)*.

Verify every Deployment runs an exact 40-char commit SHA (not `:latest`):
```powershell
kubectl get deployments -o custom-columns=NAME:.metadata.name,IMAGE:.spec.template.spec.containers[0].image
```

---

## 17. Phase 15 — Set Up Prometheus & Grafana

### 17.1 Install `metrics-server` (Required for `orchestrator-hpa`)
```powershell
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
```

### 17.2 Install EBS CSI Driver (Required for Prometheus/Grafana Storage)
```powershell
$NG_NAME = aws eks list-nodegroups --cluster-name ai-code-reviewer --region us-east-1 --query "nodegroups[0]" --output text
$ROLE_ARN = aws eks describe-nodegroup --cluster-name ai-code-reviewer --nodegroup-name $NG_NAME --region us-east-1 --query "nodegroup.nodeRole" --output text
$ROLE_NAME = $ROLE_ARN.Split("/")[-1]
echo "Node Role: $ROLE_NAME"
```
```powershell
aws iam attach-role-policy --role-name $ROLE_NAME --policy-arn arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy
```
```powershell
aws eks create-addon --cluster-name ai-code-reviewer --addon-name aws-ebs-csi-driver --region us-east-1
```
```powershell
aws eks describe-addon --cluster-name ai-code-reviewer --addon-name aws-ebs-csi-driver --region us-east-1 --query addon.status --output text
```
Wait 1–2 minutes until this prints **`ACTIVE`**.

### 17.3 Install Prometheus (No Manual `prometheus-config` Needed!)
On `t3.small` nodes, disable unused Alertmanager & Pushgateway to save pod slots. Prometheus automatically scrapes all 5 services via their `prometheus.io/scrape: "true"` annotations.

```powershell
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add grafana https://grafana.github.io/helm-charts
helm repo update
```
```powershell
helm install prometheus prometheus-community/prometheus `
  --namespace monitoring --create-namespace `
  --set server.persistentVolume.size=8Gi `
  --set server.persistentVolume.storageClass=gp2 `
  --set alertmanager.enabled=false `
  --set prometheus-pushgateway.enabled=false
```

### 17.4 Install Grafana as `ClusterIP` (Avoids AWS 2nd-LB Block & Saves ~\$18/mo)
```powershell
helm install grafana grafana/grafana `
  --namespace monitoring `
  --set persistence.enabled=true `
  --set persistence.size=5Gi `
  --set persistence.storageClassName=gp2 `
  --set service.type=ClusterIP
```

Get your Grafana admin password:
```powershell
$b64 = kubectl get secret --namespace monitoring grafana -o jsonpath="{.data.admin-password}"
[System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($b64))
```

Verify all monitoring pods are `Running` (not `Pending`):
```powershell
kubectl get pods -n monitoring
```

Open Grafana via port-forward *(use `3001` to avoid conflicts if port `3000` is busy on Windows)*:
```powershell
kubectl port-forward -n monitoring svc/grafana 3001:80
```
Open **`http://localhost:3001`** in your browser *(keep this PowerShell window open)* and log in with **`admin`** + the password above.

### 17.5 Connect Prometheus & Import Your Dashboard
1. Left sidebar → **Connections** → **Data sources** → **Add data source** → **Prometheus**.
2. **Prometheus server URL:** `http://prometheus-server.monitoring.svc.cluster.local`
3. Click **Save & test** *(expected: green `Successfully queried the Prometheus API.`)*.
4. Left sidebar → **Dashboards** → **New ▾** → **Import**.
5. Click **Upload dashboard JSON file** → choose [monitoring/grafana-dashboard.json](../monitoring/grafana-dashboard.json).
6. Select your Prometheus data source (`DS_PROMETHEUS`) → **Import**.

*(Prometheus UI shortcut: `kubectl port-forward -n monitoring svc/prometheus-server 9090:80` → `http://localhost:9090`.)*

---

## 18. Phase 16 — Verify Langfuse Tracing

After triggering a PR review in Phase 18:
```powershell
kubectl logs -l app=orchestrator --tail=50 | Select-String -Pattern "langfuse|401|export" -CaseSensitive:$false
```
Expected: no `401` or export errors. Open **https://us.cloud.langfuse.com** (or EU `https://cloud.langfuse.com`) → `ai-code-reviewer` → **Traces** to see 4 parallel spans (`static_analysis`, `security`, `style`, `architecture`).

---

## 19. Phase 17 — Update GitHub App Webhook URL

1. Print your exact live Webhook URL:
   ```powershell
   $ALB = kubectl get ingress gateway-ingress -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
   echo "http://$ALB/webhook/github"
   ```
2. Go to GitHub → **Settings** → **Developer settings** → **GitHub Apps** → **Edit** (`ai-code-reviewer-project`).
3. On **General**, replace `https://placeholder.com` with **`http://<ALB>/webhook/github`** *(**MUST be `http://`, NOT `https://`!**)*.
4. Confirm **Webhook secret** matches `GITHUB_WEBHOOK_SECRET` in `app-secrets` → click **Save changes**.
5. Click **`Permissions & events`** in the left sidebar → confirm **`Pull request`** is checked under **Subscribe to events** → click **Save changes**.
6. Remember: **old failed deliveries stay frozen forever** in **Advanced → Recent Deliveries**. Look only at the **newest timestamp** after a fresh PR event or **Redeliver** (should return **`Response 200`** in `< 0.2s`).

---

## 20. Phase 18 — End-to-End Pull Request Test

1. Confirm your GitHub App is installed on your test repo (**Install App** tab).
2. Create a **fresh branch from `main`** (avoid adding files onto an old failing PR!).
3. Add a single file **`test4.py`** (~17 lines with issues safely in the middle):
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
4. Open a Pull Request and wait **30–60 seconds**.
5. Check **PR → Files changed** → inline comments appear directly on the offending lines (and summary is no longer duplicated!).

### Check What `learner` Learned (Merge the PR First!)
Merge the PR → wait 5 seconds → run:

```powershell
kubectl logs -l app=learner-worker --tail=20
```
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
*(Note: [learner/main.py](../services/learner/main.py) filters strictly for lowercase `["warning", "error"]` — findings labeled `"HIGH"` or `"info"` are skipped.)*

---

## 21. Phase 19 — Weekly RAGAS Evaluation & Health Checks

### Run RAGAS Evaluation
1. Confirm `scripts/Dockerfile`, `.github/workflows/evaluate.yml`, `infra/k8s/configmap.yaml`, and `infra/k8s/evaluate-job.yaml` are all pushed to `main`.
2. Go to **GitHub → Actions → `Evaluate` → `Run workflow`** on `main` *(never click `Re-run` on an old run!)*.
3. Open the **newest** run and expand **`Print logs`**.
   - Expected: `Mean Faithfulness: 0.xx` (or `[INFO] No findings found, skipping evaluation.` on an empty DB).
   - If you get `401 invalid_api_key` (`sk-live-...`) and `Mean Faithfulness: nan`, verify `app-config` has `OPENAI_BASE_URL` and `evaluate-job.yaml` is pushed to `main`. *(Note: `answer_relevancy` also calls `/embeddings`.)*

### Quick Health Checks (Copy-Pasteable)
```powershell
kubectl get pods
```
```powershell
kubectl get pods -A --field-selector=status.phase=Pending
```
```powershell
kubectl get svc
```
```powershell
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
Expected: all app pods `1/1 Running`, `0` Pending, all 5 services listed, and `DB OK`.

### Live Logs Per Service
```powershell
kubectl logs -l app=gateway --tail=30
kubectl logs -l app=webhook --tail=30
kubectl logs -l app=webhook-worker --tail=30
kubectl logs -l app=orchestrator --tail=50
kubectl logs -l app=reviewer --tail=30
kubectl logs -l app=learner-worker --tail=20
kubectl logs -l app=learner --tail=20
```

---

## 22. Phase 20 — Zero-Bill Teardown & Complete Cleanup

**Always run these in exact order** so AWS never blocks deletion or leaves paid ALBs / EBS volumes behind:

### 22.1 Delete Everything Created Outside Terraform
```powershell
$env:AWS_PROFILE = "github_code_reviewer"
```
```powershell
kubectl delete ingress --all
```
```powershell
helm uninstall grafana -n monitoring
helm uninstall prometheus -n monitoring
kubectl delete pvc --all -n monitoring
kubectl delete namespace monitoring --ignore-not-found
```
```powershell
kubectl delete -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml --ignore-not-found
helm uninstall aws-load-balancer-controller -n kube-system
kubectl delete svc --all
```
```powershell
$NG_NAME = aws eks list-nodegroups --cluster-name ai-code-reviewer --region us-east-1 --query "nodegroups[0]" --output text
$ROLE_ARN = aws eks describe-nodegroup --cluster-name ai-code-reviewer --nodegroup-name $NG_NAME --region us-east-1 --query "nodegroup.nodeRole" --output text
$ROLE_NAME = $ROLE_ARN.Split("/")[-1]
aws eks delete-addon --cluster-name ai-code-reviewer --addon-name aws-ebs-csi-driver --region us-east-1
aws iam detach-role-policy --role-name $ROLE_NAME --policy-arn arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy
```
```powershell
Start-Sleep -Seconds 90
```

### 22.2 Empty S3 Bucket
```powershell
$AWS_ACCOUNT_ID = aws sts get-caller-identity --query Account --output text
aws s3 rm "s3://ai-code-reviewer-reports-$AWS_ACCOUNT_ID" --recursive
```

### 22.3 Destroy All Terraform Infrastructure
```powershell
cd infra/terraform
```
```powershell
terraform destroy -var="cluster_name=ai-code-reviewer" -var="db_password=YourStrongPassword123!" -var="environment=production"
```
```powershell
cd ../..
```
Type `yes` when prompted. Expected output: `Destroy complete! Resources: 66 destroyed.`

### 22.4 Final Zero-Bill Audit (ALL 10 Must Print Completely Empty!)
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

### 22.5 Non-AWS Wrap-Up
1. **GitHub Actions:** **Actions → `Evaluate` → `...` → Disable workflow** (stops the Monday `09:00 UTC` cron).
2. **GitHub App:** Uncheck **Webhook → Active** (optional, avoids failed delivery emails).
3. **LLM Provider:** Turn **OFF** auto-recharge / set a hard spend cap, delete local `.env` if not needed, and check **AWS Console → Billing → Bills** ~24h later.

---

## 23. Cost Estimate (If Left Running 24/7)

| Resource | Specification | Approx. Monthly Cost |
|---|---|---|
| EKS Control Plane | Managed (`v1.32`) | ~\$72 |
| EKS Worker Nodes | `3x t3.small` (Free Plan eligible) | ~\$46 |
| RDS PostgreSQL 15 | `db.t3.micro`, 20 GB | ~\$15 |
| ElastiCache Redis 7.0 | `cache.t3.micro` | ~\$12 |
| Load Balancer | 1 ALB (`gateway-ingress`; Grafana uses `ClusterIP` + `port-forward`) | ~\$18+ |
| ECR (6 repos) + S3 | Light usage | ~\$2 |
| **Total AWS** | | **~\$165+/month** |
