# AI Code Reviewer — Secrets & Credentials Format Reference (`secrets.example.md`)

> **TEMPLATE ONLY (Safe for GitHub):** All values below are **fake placeholders**.
> Do **not** paste real credentials into this file. Store runtime app secrets in **Infisical** (`prod` env)
> and only the 3 CI/CD values (`AWS_ACCOUNT_ID`, `AWS_ROLE_ARN`, `EKS_CLUSTER_NAME`) in **GitHub Repository Secrets**.

---

## 1. AWS CLI Credentials (`aws configure --profile github_code_reviewer`)
*Where it goes:* Local machine only (`%USERPROFILE%\.aws\credentials`) — **NOT** in GitHub Secrets, **NOT** in Infisical, **NOT** in EKS.

```ini
# Format check:
#   Access key ID     : Starts with `AKIA` (20 uppercase alphanumeric characters)
#   Secret access key : 40 characters (letters, digits, `/`, `+`)
AWS_ACCESS_KEY_ID     = AKIAxxxxXXXXXXXXXXXX
AWS_SECRET_ACCESS_KEY = xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

### Verification Output (`aws sts get-caller-identity`)
```json
{
    "UserId": "AIDARxxxxxXXXXXXXXXXX",
    "Account": "123456789012",
    "Arn": "arn:aws:iam::123456789012:user/github_code_reviewer"
}
```
* *Note:* AWS **Account ID** is always **exactly 12 digits** (save this 12-digit number as `AWS_ACCOUNT_ID` in GitHub Secrets).

---

## 2. GitHub Actions CI/CD Secrets (GitHub Repo Settings $\rightarrow$ Secrets $\rightarrow$ Actions)
*Where they go:* **GitHub Repository Secrets ONLY** (used by `.github/workflows/service-ci.yml` and `evaluate.yml`).

```ini
# 1. Your 12-digit AWS Account ID from `aws sts get-caller-identity`
AWS_ACCOUNT_ID   = 123456789012

# 2. IAM OIDC Role ARN (must match role name in infra/terraform/main.tf L93: `github-actions-ai-reviewer`)
#    Trust condition must allow: repo:Shivanshvyas1729/GitHub-PR-Code-Reviewer:*
AWS_ROLE_ARN     = arn:aws:iam::123456789012:role/github-actions-ai-reviewer

# 3. EKS cluster name passed to `terraform apply -var="cluster_name=..."`
EKS_CLUSTER_NAME = ai-code-reviewer
```

---

## 3. GitHub Personal Access Token (Local Git Push Only)
*Where it goes:* Local machine / Git Credential Manager — **NOT** in GitHub Secrets, **NOT** in Infisical, **NOT** in EKS.

```ini
# Classic token format: starts with `ghp_` (40 chars total)
# Needed scopes: `repo` and `workflow`
GITHUB_PAT = ghp_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

---

## 4. Runtime App Secrets — Store All 8 Keys in Infisical (`prod` Environment)
*Where they go:* **Infisical Dashboard (`prod`)**, then exported to local `.env` and pushed to EKS Secret **`app-secrets`**.

### 4.1 GitHub App & Webhook Credentials
```ini
# Random string you invent — MUST match identically in GitHub App settings AND Infisical
GITHUB_WEBHOOK_SECRET = "myWebhookSecret_xxxxxxxxxxxxxxxx"

# Numeric App ID from GitHub App settings page (usually 6-7 digits)
GITHUB_APP_ID = "613xxxx"
```

```pem
# GITHUB_APP_PRIVATE_KEY — MUST keep BOTH header/footer lines and ALL ~27 lines verbatim from the .pem file
-----BEGIN RSA PRIVATE KEY-----
MIIEowIBAAKCAQEAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
... (all middle lines from your downloaded .pem file) ...
xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
-----END RSA PRIVATE KEY-----
```
*(Remember: `orchestrator` and `reviewer` accept either multi-line PEM blocks or single-line `\n`-escaped strings.)*

### 4.2 Langfuse Observability Credentials
```ini
# Format: `sk-lf-<uuid>` and `pk-lf-<uuid>`
LANGFUSE_SECRET_KEY = "sk-lf-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
LANGFUSE_PUBLIC_KEY = "pk-lf-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"

# Note: In this project's `infra/k8s/configmap.yaml` and `services/orchestrator/models.py`,
# the env var name is `LANGFUSE_HOST` (not `LANGFUSE_BASE_URL`):
#   US region -> https://us.cloud.langfuse.com
#   EU region -> https://cloud.langfuse.com
LANGFUSE_HOST = "https://us.cloud.langfuse.com"
```

### 4.3 OpenAI, PostgreSQL & Redis (Add These 3 Missing Keys Too)
```ini
# OpenAI API key (starts with `sk-proj-...`)
OPENAI_API_KEY = "sk-proj-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"

# From `terraform output` -> `rds_endpoint` (must use `postgresql+asyncpg://` prefix)
# Replace <YOUR_DB_PASSWORD> and <rds_endpoint> (keeps `:5432`)
DATABASE_URL = "postgresql+asyncpg://dbadmin:<YOUR_DB_PASSWORD>@<rds_endpoint>/codereviewer"

# From `terraform output` -> `redis_endpoint` (keeps `:6379`, ends with `/0`)
REDIS_URL = "redis://<redis_endpoint>/0"
```

---

## Quick Checklist Before Deploying
- [ ] `Account` ID and `AWS_ACCOUNT_ID` are **12 digits** (and identical in both `Account` and `Arn`!).
- [ ] `AWS_ROLE_ARN` ends with `:role/github-actions-ai-reviewer` and trusts `repo:Shivanshvyas1729/GitHub-PR-Code-Reviewer:*`.
- [ ] `GITHUB_APP_PRIVATE_KEY` includes **`-----BEGIN RSA PRIVATE KEY-----`**, all ~27 lines untouched, and **`-----END RSA PRIVATE KEY-----`**.
- [ ] `LANGFUSE_HOST` matches your Langfuse region (`us.cloud.langfuse.com` vs `cloud.langfuse.com`).
- [ ] `DATABASE_URL`, `REDIS_URL`, and `OPENAI_API_KEY` are added in Infisical (`prod`).
- [ ] Keep `secrets.example.md` placeholder-only (never paste real keys into Git-tracked files).
