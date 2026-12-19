created db 

set alembic.ini env.py and versions using 

```powershell
uvx alembic init -t async migrations
```

task of alembic:
1. data versioning
2. data migration

For building this project (**FastAPI + SQLAlchemy + PostgreSQL**), you **do not need to read the entire Alembic documentation**. 

You only need about **15–20% of Alembic** (the 80/20 rule) to handle 95% of your project's database needs.

Here is the exact breakdown of **what you must know**, **the commands you will use**, and **what you can ignore**.

---

### 1. The 5 Core Concepts You Must Know

| # | Concept | What it means for your project |
|---|---|---|
| **1** | **`Base.metadata` in `env.py`** | How Alembic knows your tables exist. In `migrations/env.py`, you point `target_metadata = Base.metadata` from your SQLAlchemy models. |
| **2** | **Dynamic DB URL** | How Alembic connects to Postgres securely without hardcoding passwords in `alembic.ini` (reading `DATABASE_URL` from `.env`). |
| **3** | **Autogenerate** | Alembic compares your SQLAlchemy models against the actual PostgreSQL schema and writes the migration script for you. |
| **4** | **`upgrade()` & `downgrade()`** | Every migration file has two functions: `upgrade()` (applies changes) and `downgrade()` (undoes them). |
| **5** | **The `alembic_version` table** | A single 1-row table Alembic creates in PostgreSQL to track which migration hash is currently applied. |

---

### 2. Complete Alembic Command Reference (Generic Syntax vs. Project Usage)

> [!NOTE]
> In our project, all dependencies are isolated inside `.venv`. Always run Alembic commands from the **[`db/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/db)** folder using **`uv run alembic`**.

#### Quick Navigation Table:

| Action | Generic Alembic Syntax | Exact Project Command (from `db/`) | Purpose |
|---|---|---|---|
| **Initialize Async** | `alembic init -t <template> <folder>` | `uvx alembic init -t async migrations` | One-time setup of async config & template files |
| **Autogenerate Revision** | `alembic revision --autogenerate -m "<msg>"` | `uv run alembic revision --autogenerate -m "initial_schema"` | Compares Python models with Postgres & writes migration script |
| **Apply All Pending** | `alembic upgrade head` | `uv run alembic upgrade head` | Runs `upgrade()` up to the latest revision |
| **Apply N Steps Forward** | `alembic upgrade +<n>` | `uv run alembic upgrade +1` | Steps forward by 1 migration |
| **Check Current Status** | `alembic current` | `uv run alembic current` | Shows revision hash currently active in PostgreSQL |
| **Roll Back 1 Step** | `alembic downgrade -<n>` | `uv run alembic downgrade -1` | Runs `downgrade()` to undo the last migration |
| **Roll Back Everything** | `alembic downgrade base` | `uv run alembic downgrade base` | Reverts all migrations back to an empty database |
| **View Migration History** | `alembic history --verbose` | `uv run alembic history --verbose` | Lists all past migrations and their hashes |
| **Manual Revision (No DB)**| `alembic revision -m "<msg>"` | `uv run alembic revision -m "add_custom_indexes"` | Creates blank migration file for custom SQL operations |
| **Offline SQL Generation** | `alembic upgrade head --sql` | `uv run alembic upgrade head --sql` | Outputs raw SQL statements without connecting to database |

---

#### Detailed Practical Usage Scenarios for this Project:

##### Scenario A: After Adding a New Column to `models.py` (e.g. `code_snippet` in `Finding`)
```powershell
# 1. Switch to the database folder
cd C:\Users\DELL\Desktop\git_hub_code_reviewer\db

# 2. Autogenerate the migration file
uv run alembic revision --autogenerate -m "add_code_snippet_to_findings"

# 3. Always inspect the generated file in db/migrations/versions/<hash>_...py

# 4. Apply to PostgreSQL
uv run alembic upgrade head

# 5. Verify it succeeded
uv run alembic current
```

##### Scenario B: Undo an Accidental Migration (Made a Mistake)
```powershell
cd C:\Users\DELL\Desktop\git_hub_code_reviewer\db

# Revert the last applied migration
uv run alembic downgrade -1

# Verify you rolled back to the previous version
uv run alembic current
```

##### Scenario C: Check Migration History & Hash Identifiers
```powershell
cd C:\Users\DELL\Desktop\git_hub_code_reviewer\db
uv run alembic history
```
*(Example output: `<base> -> fd60e0b17b18 (head), initial_schema`)*

---

### 3. The 3 "Gotchas" You Must Be Careful About

Alembic's autogenerate is smart, but not perfect. You should know:

1. **Renaming a column:** Alembic thinks you **dropped** the old column and **created** a new one (which will delete existing data). You have to manually edit the migration file to use `op.alter_column('table', 'old_name', new_column_name='new_name')`.
2. **Postgres Enums & UUIDs:** Custom Postgres types sometimes need to be imported manually in the generated migration file.
3. **Always inspect the migration file:** Never run `alembic upgrade head` immediately after `--autogenerate`. Open the generated file in `migrations/versions/` and verify that `upgrade()` and `downgrade()` make sense.

---

### 4. What You Can Safely IGNORE Right Now

Do **not** waste time reading about:
* ❌ Alembic branches, joins, and merge trees (`alembic merge`, multiple heads) — only needed in large teams with 10+ devs making conflicting migrations simultaneously.
* ❌ Offline migrations (`--sql` dump mode) — only needed if your company's DBA requires raw SQL scripts.
* ❌ Custom migration script templates (`script.py.mako` customization).
* ❌ Alembic internal Operations API.

---

### 💡 Summary: Recommended 10-Minute Next Step

Instead of reading extensive docs, your next practical steps are:
1. Define your SQLAlchemy models (e.g., `PullRequest`, `ReviewComment`, `Repository`).
2. Wire `target_metadata = Base.metadata` in `migrations/env.py`.
3. Run `alembic revision --autogenerate -m "initial schema"` to generate your first real migration file.

---

## 🐳 Docker PostgreSQL Commands (Turn ON / OFF / Check Status)

Our project uses Docker container `codereviewer-db` (Postgres 15 Alpine) mapped to port **`5433`** (to avoid colliding with Windows port 5432).

### 1. Turn ON the PostgreSQL Container:
```powershell
docker start codereviewer-db
```

### 2. Check If It Is Running & Accepting Connections:
```powershell
# Check container status
docker ps --filter "name=codereviewer-db"

# Check if PostgreSQL is ready to accept queries
docker exec codereviewer-db pg_isready -U user -d codereviewer
```

### 3. Turn OFF the PostgreSQL Container:
```powershell
docker stop codereviewer-db
```

### 4. First-Time Setup Only (If container is ever deleted):
```powershell
docker run -d --name codereviewer-db -e POSTGRES_USER=user -e POSTGRES_PASSWORD=password -e POSTGRES_DB=codereviewer -p 5433:5432 postgres:15-alpine
```

---

## 🗄️ PostgreSQL (The Database Engine)

### **What it is:**
PostgreSQL is the **storage engine** running on your server (or AWS RDS). It is where data actually lives on disk.

### **Purpose in your project:**
* **Persistent Storage:** Stores PR records, review comments, bot analysis results, and repo configs permanently.
* **Deduplication:** Uses unique indexes (e.g., commit `SHA` + `PR Number`) so your bot doesn't review the same commit twice.
* **JSONB Support:** GitHub webhooks and LangGraph AI agent outputs are large JSON structures. PostgreSQL has native, indexed JSON storage (`JSONB`).
* **ACID Transactions:** Ensures that if saving a review fails midway, the database rolls back cleanly without leaving corrupted or partial data.

### **Why you need it:**
> Without a database like PostgreSQL, everything your bot learns, reviews, or processes would disappear from RAM every time your FastAPI app restarts.

---

## 🐍 SQLAlchemy (The Python ORM & Query Builder)

### **What it is:**
SQLAlchemy is the bridge between your **Python code** and **PostgreSQL**. It is an **ORM** (*Object-Relational Mapper*).

### **Purpose in your project:**
* **Write Python, not raw SQL strings:** Instead of writing messy SQL queries by hand:
  ```python
  # ❌ Without SQLAlchemy (Raw SQL - prone to typos & SQL injection):
  cursor.execute("SELECT * FROM pull_requests WHERE repo_name = %s", (repo,))

  # ✅ With SQLAlchemy (Clean Python objects):
  result = await session.execute(select(PullRequest).where(PullRequest.repo == repo))
  ```
* **Define Database Tables as Python Classes:**
  ```python
  class PullRequest(Base):
      __tablename__ = "pull_requests"

      id = Column(Integer, primary_key=True)
      repo_name = Column(String, index=True)
      pr_number = Column(Integer)
      commit_sha = Column(String, unique=True)
      status = Column(String, default="pending")
  ```
* **Async Performance:** Paired with `asyncpg`, SQLAlchemy lets FastAPI execute queries non-blockingly, handling thousands of webhook requests concurrently.
* **Security:** Automatically sanitizes queries against SQL injection attacks.

### **Why you need it:**
> Without SQLAlchemy, you would have to write, maintain, and sanitize hundreds of lines of raw SQL queries manually, and convert SQL query results into Python dictionaries by hand.

---

## 🧩 How PostgreSQL + SQLAlchemy + Alembic Work Together

Think of them like this:

| Tool | Real-World Analogy | Role in your Project |
| :--- | :--- | :--- |
| **PostgreSQL** | 🏢 **The Secure Warehouse** | Stores the physical tables and data on disk. |
| **SQLAlchemy** | 🗣️ **The Translator** | Translates Python code into SQL queries and converts database rows back into Python objects. |
| **Alembic** | 📐 **The Architect** | Modifies the layout of the warehouse (adds columns, creates new tables) over time **without destroying existing data**. |

### In Summary:
* **PostgreSQL** holds the data.
* **SQLAlchemy** lets your FastAPI app read and write that data using Python.
* **Alembic** evolves the database structure as your SQLAlchemy models change over time.

---

# 📊 Complete Database Tables Reference

All tables are defined in Python using SQLAlchemy 2.0 and mapped directly to PostgreSQL.

![Database Schema Diagram](assets/database_schema_diagram.png)

### Model Locations in Project:
* **Primary / Central Definition:** [`db/models.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/db/models.py)
* **Migrations Directory:** [`db/migrations/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/db/migrations)
* **Service Model Mirrors:**
  * [`services/webhook/models.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/webhook/models.py)
  * [`services/orchestrator/models.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/orchestrator/models.py)
  * [`services/reviewer/models.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/reviewer/models.py)
  * [`services/learner/models.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/learner/models.py)

---

### 1. `pull_requests` Table

**Used By:** 
* **Webhook Service** (inserts record on PR open / update)
* **Reviewer Service** (updates status from `pending` to `reviewed`)
* **Learner Service** (looks up PR on merge event)

#### Schema Definition:
| Column | Type | Nullable | Default | Description |
|---|---|---|---|---|
| `id` | `UUID` | No | `uuid.uuid4` | Unique PR identifier (Primary Key) |
| `repo_full_name` | `Text` | No | — | Repository identifier (`owner/repo`) |
| `pr_number` | `Integer` | No | — | Pull request number on GitHub |
| `head_sha` | `Text` | No | — | Commit hash under review (deduplication key) |
| `installation_id` | `BigInteger` | No | — | GitHub App installation ID |
| `status` | `Text` | No | `'pending'` | Lifecycle review state: `pending`, `reviewed` |
| `created_at` | `TIMESTAMP(tz)` | No | `now()` | Ingestion timestamp |

#### Example Data (Table View):
| id (PK) | repo_full_name | pr_number | head_sha | installation_id | status | created_at |
|---|---|---|---|---|---|---|
| `e3b0c442-98fc...` | `octocat/Hello-World` | `42` | `6dcb09b5b578...` | `9876543` | `reviewed` | `2026-11-08 00:15:30+00` |
| `8a71d293-11aa...` | `octocat/Hello-World` | `43` | `1bf3489ac890...` | `9876543` | `pending` | `2026-11-08 00:28:10+00` |

---

### 2. `findings` Table

**Used By:**
* **Orchestrator Service** (writes detected bugs from all 4 parallel AI agents)
* **Reviewer Service** (reads findings to format inline comments and summary review)
* **Learner Service** (queries findings with severity `warning` or `error` when PR is merged)
* **Evaluation Script** ([`scripts/evaluate.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/scripts/evaluate.py) uses findings to compute RAGAS faithfulness & relevancy)

#### Schema Definition:
| Column | Type | Nullable | Description |
|---|---|---|---|
| `id` | `UUID` | No | Unique finding ID (Primary Key) |
| `pr_id` | `UUID` | Yes | Foreign Key (`pull_requests.id`) linking finding to its PR |
| `file` | `Text` | Yes | File path where issue was found (e.g. `auth.py`) |
| `line` | `Integer` | Yes | Line number in diff |
| `code_snippet` | `Text` | Yes | Actual code snippet that caused the finding |
| `severity` | `Text` | Yes | Severity level: `info`, `warning`, `error` |
| `message` | `Text` | Yes | Description of the issue detected by AI |
| `agent` | `Text` | Yes | Name of agent: `security`, `style`, `architecture`, `static_analysis` |
| `created_at` | `TIMESTAMP(tz)` | No | Timestamp when finding was generated |

#### Example Data (Table View):
> **Key Concept:** Each row represents a single **issue/bug**, NOT a file. A single file or PR can have multiple findings!

![Findings Table Example](assets/findings_table_example.png)

| id (PK) | pr_id | file | line | severity | message | agent |
|---|---|---|---|---|---|---|
| `uuid-1` | `pr-101` | `auth.py` | 12 | `error` | Hardcoded Stripe secret detected | `security` |
| `uuid-2` | `pr-101` | `auth.py` | 45 | `error` | SQL injection via string formatting | `security` |
| `uuid-3` | `pr-101` | `auth.py` | 80 | `info` | Function missing docstring | `style` |
| `uuid-4` | `pr-101` | `routes.py`| 104| `warning` | Unhandled exception on external HTTP call | `architecture` |

---

### 3. `patterns` Table

**Used By:**
* **Learner Service** (upserts recurring issues and increments `frequency` when PR merges)
* **Orchestrator Service** (reads top 10 frequent patterns and injects them into the Style Agent prompt)

#### Schema Definition:
| Column | Type | Nullable | Default | Description |
|---|---|---|---|---|
| `id` | `UUID` | No | `uuid.uuid4` | Unique pattern ID (Primary Key) |
| `repo_full_name` | `Text` | No | — | Repository identifier (`owner/repo`) |
| `pattern_text` | `Text` | No | — | Recurring mistake description |
| `agent` | `Text` | No | — | Agent category that learned the pattern |
| `frequency` | `Integer` | No | `1` | Counter tracking how often this error repeats |
| `updated_at` | `TIMESTAMP(tz)` | No | `now()` | Timestamp of last occurrence |
| *Constraint* | `UniqueConstraint` | — | — | `uq_repo_pattern` on `(repo_full_name, pattern_text)` |

#### Example Data (Table View):
| id (PK) | repo_full_name | pattern_text | agent | frequency | updated_at |
|---|---|---|---|---|---|
| `pat-1` | `octocat/Hello-World` | Missing input validation on POST endpoints | `security` | `14` | `2026-11-08 00:20:00+00` |
| `pat-2` | `octocat/Hello-World` | Unused imports left in service files | `style` | `9` | `2026-11-07 18:40:00+00` |
| `pat-3` | `octocat/Hello-World` | Direct DB queries inside route controllers | `architecture` | `6` | `2026-11-05 12:10:00+00` |

---

### 4. `alembic_version` Table

**Managed Exclusively By Alembic:**
Tracks which migration hash is currently applied in PostgreSQL so running `alembic upgrade head` knows whether any new migrations need to be executed.

| version_num (PK) |
|---|
| `4acff7d52c5d` |

---

## 5. Kubernetes Infrastructure (`infra/k8s/`)

The platform runs as a distributed microservice mesh on Kubernetes (AWS EKS). All infrastructure manifests are stored in [`infra/k8s/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s).

### 5.1 Configuration Decoupling (12-Factor App)

In production, application code is decoupled from environments:
- **`ConfigMap` (`app-config`)**: Holds non-sensitive environment variables and internal service discovery endpoints.
- **`Secret` (`app-secrets`)**: Holds sensitive credentials, API keys, and RSA private keys.
- **`Job` (`db-migrate`)**: Executes batch database migrations to completion before services start.

![Kubernetes Configuration & Database Migration Architecture](assets/k8s_config_migration_diagram.png)

```mermaid
flowchart LR
    subgraph Config & Secrets
        CM["📄 ConfigMap (app-config)"]
        SEC["🔐 Secret (app-secrets)"]
    end

    subgraph Batch Jobs
        JOB["⚙️ Job (db-migrate)"]
    end

    subgraph Workloads
        GW["🚪 Gateway Pods"]
        WH["🪝 Webhook Pods"]
        ORC["🧠 Orchestrator Pods"]
        REV["💬 Reviewer Pods"]
        LRN["📈 Learner Pods"]
    end

    CM -->|envFrom| GW & WH & ORC & REV & LRN
    SEC -->|envFrom| GW & WH & ORC & REV & LRN
    SEC -->|DATABASE_URL| JOB
    JOB -->|alembic upgrade head| DB[(🗄️ PostgreSQL)]
```

### 5.2 Kubernetes Manifests Reference (All 4 Parts)

| Manifest File | Kind | Name | Purpose | Key Fields |
|---|---|---|---|---|
| [`infra/k8s/configmap.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/configmap.yaml) | `ConfigMap` | `app-config` | Internal cluster URLs & endpoints | `LANGFUSE_HOST`, `REDIS_URL`, `WEBHOOK_SERVICE_URL`, `ORCHESTRATOR_SERVICE_URL`, `REVIEWER_SERVICE_URL`, `LEARNER_SERVICE_URL` |
| [`infra/k8s/secret.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/secret.yaml) | `Secret` (`Opaque`) | `app-secrets` | API keys, DB URL, RSA private keys | `stringData`, `GITHUB_APP_PRIVATE_KEY`, `OPENAI_API_KEY`, `DATABASE_URL` |
| [`infra/k8s/migration-job.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/migration-job.yaml) | `Job` | `db-migrate` | Runs `alembic upgrade head` in cluster | `restartPolicy: Never`, `backoffLimit: 3`, Unified Migration Runner (`webhook:latest`) |
| [`infra/k8s/ingress.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/ingress.yaml) | `Ingress` | `gateway-ingress` | Public internet entrance via AWS ALB | `ingressClassName: alb`, `scheme: internet-facing`, `target-type: ip`, `backend: gateway:8000` |
| [`infra/k8s/gateway.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/gateway.yaml) | `Deployment` + 2 `Service`s | `gateway` / `gateway-lb` | HMAC verification front door (Port `8000`) | `replicas: 2`, `livenessProbe`, `readinessProbe`, `resources`, Prometheus annotations |
| [`infra/k8s/webhook.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/webhook.yaml) | `Deployment` + `Service` | `webhook` | Internal event intake & Redis enqueue (Port `8001`) | `replicas: 2`, `ClusterIP` only (private), `/health` probes, `envFrom` |
| [`infra/k8s/webhook-worker.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/webhook-worker.yaml) | `Deployment` (No Service) | `webhook-worker` | Celery worker pulling from `webhook` queue | `command` override (`celery -A worker worker -Q webhook`), `exec` livenessProbe |
| [`infra/k8s/orchestrator.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/orchestrator.yaml) | `Deployment` + `Service` | `orchestrator` | Multi-agent LangGraph AI code reviewer (Port `8002`) | `replicas: 2`, `ClusterIP`, `/health` probes, matches `ORCHESTRATOR_SERVICE_URL` |
| [`infra/k8s/reviewer.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/reviewer.yaml) | `Deployment` + `Service` | `reviewer` | Posts inline PR review comments to GitHub (Port `8003`) | `replicas: 2`, `ClusterIP`, `/health` probes, matches `REVIEWER_SERVICE_URL` |
| [`infra/k8s/learner.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/learner.yaml) | `Deployment` + `Service` | `learner` | Pattern learning FastAPI service (Port `8004`) | `replicas: 2`, `ClusterIP`, `/health` probes, matches `LEARNER_SERVICE_URL` |
| [`infra/k8s/learner-worker.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/learner-worker.yaml) | `Deployment` (No Service) | `learner-worker` | Celery worker pulling from `learning` queue | `command` override (`celery -A worker worker -Q learning`), `replicas: 1` |
| [`infra/k8s/hpa.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/hpa.yaml) | `HorizontalPodAutoscaler` | `orchestrator-hpa` | Autoscales orchestrator pods based on CPU load | `minReplicas: 2`, `maxReplicas: 6`, `target: 70% CPU` |
| [`infra/k8s/evaluate-job.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/evaluate-job.yaml) | `Job` | `evaluate` | Batch offline RAGAS evaluation runner | `restartPolicy: Never`, `backoffLimit: 0`, `DATABASE_URL` + `OPENAI_API_KEY` |

> [!NOTE]
> **Key Architecture & Manifest Concepts (Part 1):**
> * **Why our own `webhook` service?** Webhooks allow real-time, event-driven HTTP POST pushes instead of wasteful polling. GitHub only *sends* the event; our service *receives* it, answers GitHub in `< 200ms` (beating GitHub's 10s timeout), and pushes the heavy 60s LLM review onto Redis for `webhook-worker`.
> * **Why no `GATEWAY_SERVICE_URL` in `app-config`?** Nothing inside the cluster calls `gateway`; it is strictly the public entrance from the internet (`GitHub -> ALB Ingress -> Gateway -> Webhook`).
> * **Secret `type: Opaque` & `stringData:`:** `Opaque` marks a general-purpose key-value secret. `stringData:` lets you write plain text (auto-encoded to Base64 by Kubernetes on apply).
> * **AWS ECR URI (`789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest`):** AWS Account ID (`789438508565`) + ECR Region Registry + Repository Name (`/webhook`) + Tag (`:latest`).
> * **`env:` & `secretKeyRef`:** Think of `env:` as a `.env` file built into Kubernetes. `valueFrom.secretKeyRef` injects a single key (e.g. `DATABASE_URL`) directly from `app-secrets`. (`COPY db/ /db/` in the Dockerfile copies the local `db/` repo folder to `/db/` inside the container).

#### Useful `kubectl` Commands:
```bash
# Apply configuration and secrets
kubectl apply -f infra/k8s/configmap.yaml
kubectl apply -f infra/k8s/secret.yaml

# Run the database migration job
kubectl apply -f infra/k8s/migration-job.yaml

# Check migration job execution status and logs
kubectl get jobs
kubectl logs job/db-migrate
```

### 5.3 How to Generate Standard Kubernetes Templates (Pro Tip)

You do **NOT** have to memorize Kubernetes YAML files or write them from a blank text editor. Real-world DevOps and backend engineers generate official standard boilerplate manifests instantly using the offline flag `--dry-run=client -o yaml`:

| Resource | Standard Generator Command | Generated Template Purpose |
|---|---|---|
| **ConfigMap** | `kubectl create configmap app-config --from-literal=KEY=val --dry-run=client -o yaml > configmap.yaml` | Non-sensitive runtime variables |
| **Secret** | `kubectl create secret generic app-secrets --from-literal=KEY=val --dry-run=client -o yaml > secret.yaml` | Encrypted passwords, keys, tokens |
| **Job** | `kubectl create job db-migrate --image=myimage --dry-run=client -o yaml > job.yaml` | One-off batch task (Alembic migration) |
| **Deployment**| `kubectl create deployment gateway --image=myimage --port=8000 --replicas=2 --dry-run=client -o yaml > deployment.yaml` | Long-running microservices with self-healing |
| **Service** | `kubectl expose deployment gateway --port=8000 --type=ClusterIP --dry-run=client -o yaml > service.yaml` | Internal cluster networking & DNS routing |

Once generated, you simply add project-specific fields like `envFrom`, `resources`, `livenessProbe`, and `readinessProbe`.

### 5.4 Kubernetes Basics & The File Naming Truth

* **Does Kubernetes require specific file names?**  
  **No.** You can name a file `foo.yaml`, `banana.yml`, or put all resources in a single file separated by `---`. Kubernetes only reads `kind:` (e.g. `Deployment`) and `metadata.name:` (e.g. `gateway`) inside the YAML content.

#### The 4-Question Developer Mindset for Any Project:
Whenever you start any new project and need to write Kubernetes files, ask yourself these 4 questions in order:

```text
========================================================================================================
                               THE KUBERNETES DEVELOPER MINDSET
             Ask these 4 fundamental questions in order for ANY component or project
========================================================================================================

  ┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
  │ [01] QUESTION 1: What code needs to run? (Process Lifecycle & Execution Model)                   │
  ├──────────────────────────────────────────────────────────────────────────────────────────────────┤
  │                                                                                                  │
  │   • Runs forever as a continuous service (FastAPI, Webhook)  ──►  DEPLOYMENT  [apps/v1]          │
  │   • Runs once to completion and stops (Alembic DB migration) ──►  JOB         [batch/v1]         │
  │   • Runs on a repeating schedule (Nightly RAGAS evaluation)  ──►  CRONJOB     [batch/v1]         │
  │                                                                                                  │
  └────────────────────────────────────────────────┬─────────────────────────────────────────────────┘
                                                   │
                                                   ▼
  ┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
  │ [02] QUESTION 2: What configuration does it need? (Decouple Config & Credentials)                │
  ├──────────────────────────────────────────────────────────────────────────────────────────────────┤
  │                                                                                                  │
  │   • Public settings, hostnames, port numbers, URLs           ──►  CONFIGMAP   [v1]               │
  │   • Passwords, API tokens, GitHub RSA private keys           ──►  SECRET      [v1 (stringData)]  │
  │   • Persistent stateful disk storage across restarts         ──►  PVC         [v1]               │
  │                                                                                                  │
  └────────────────────────────────────────────────┬─────────────────────────────────────────────────┘
                                                   │
                                                   ▼
  ┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
  │ [03] QUESTION 3: How do other services reach it? (Networking Scope & Traffic Routing)            │
  ├──────────────────────────────────────────────────────────────────────────────────────────────────┤
  │                                                                                                  │
  │   • Internal service-to-service inside private cluster       ──►  SERVICE     [ClusterIP: v1]    │
  │   • Public internet traffic (Developers, GitHub webhooks)    ──►  INGRESS     [AWS ALB]          │
  │   • Direct external port for quick testing / debugging       ──►  NODEPORT    [NodePort: v1]     │
  │                                                                                                  │
  └────────────────────────────────────────────────┬─────────────────────────────────────────────────┘
                                                   │
                                                   ▼
  ┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
  │ [04] QUESTION 4: How do we keep it healthy & stable? (Self-Healing, Sizing & Scaling)            │
  ├──────────────────────────────────────────────────────────────────────────────────────────────────┤
  │                                                                                                  │
  │   • Automatically restart pod if application deadlocks       ──►  livenessProbe   [GET /health]  │
  │   • Do not route HTTP traffic until warmup completes         ──►  readinessProbe  [GET /health]  │
  │   • Guaranteed CPU/RAM vs maximum burst ceiling              ──►  resources       [reqs / limits]│
  │   • Automatically scale replicas based on CPU load           ──►  HPA             [autoscaling/v2│
  │                                                                                                  │
  └──────────────────────────────────────────────────────────────────────────────────────────────────┘
```

![The Kubernetes Developer Mindset: 4 Questions in Order](assets/k8s_developer_mindset_flowchart.png)

1. *What code runs?* ➔ Long-running? `Deployment`. One-shot batch? `Job`. Scheduled? `CronJob`.
2. *What config does it need?* ➔ Public? `ConfigMap`. Sensitive? `Secret`.
3. *How do others reach it?* ➔ Internal? `Service (ClusterIP)`. External? `Ingress`.
4. *How does it stay alive?* ➔ Health? `livenessProbe` & `readinessProbe`. Sizing? `resources.limits`.

---

## 6. AI Agent Skills Setup (`.agents/skills/gravitas`)

The `.agents/` folder contains the **Gravitas Engineering Runtime** (`.agents/skills/gravitas`), which enforces verification, failure recovery, scoped reconnaissance, and decision contracts for coding agents.

### How to Reinstall Gravitas in Another Project:

#### Option 1: Official Skills CLI (Recommended)
From the root of your new project:
```bash
npx skills add udaysharmadev/Gravitas --all
```

#### Option 2: Git Clone (No Node.js / npm required)
```powershell
# Windows PowerShell:
git clone https://github.com/udaysharmadev/Gravitas.git temp_gravitas
New-Item -ItemType Directory -Force -Path .agents/skills
Copy-Item -Recurse -Force temp_gravitas/skills/gravitas .agents/skills/
Remove-Item -Recurse -Force temp_gravitas
```
```bash
# Linux / macOS:
git clone https://github.com/udaysharmadev/Gravitas.git temp_gravitas
mkdir -p .agents/skills
cp -r temp_gravitas/skills/gravitas .agents/skills/
rm -rf temp_gravitas
```

#### Option 3: Direct Local Copy (Instant, 0 Network Traffic)
If you are starting another project on this same computer:
```powershell
Copy-Item -Recurse -Force c:\Users\DELL\Desktop\git_hub_code_reviewer\.agents <path-to-new-project>\
Copy-Item -Force c:\Users\DELL\Desktop\git_hub_code_reviewer\skills-lock.json <path-to-new-project>\
```

---

## 7. Terraform Infrastructure as Code (`infra/terraform/`)

The cloud infrastructure foundation is defined using Terraform:

| File | Purpose | Key Resources Defined |
|---|---|---|
| [`infra/terraform/variables.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/variables.tf) | Configurable Inputs | `region` (`us-east-1`), `cluster_name`, `db_password` (sensitive), `environment` |
| [`infra/terraform/main.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf) | Cloud Resources | VPC (`10.0.0.0/16`), EKS v1.32 (`3x t3.small`, Free Plan eligible), RDS Postgres 15, ElastiCache Redis 7, S3 bucket (`ai-code-reviewer-reports-<AWS_ACCOUNT_ID>`), 6 ECR repos, IAM policy for ALB Controller |
| [`infra/terraform/outputs.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/outputs.tf) | Exported Endpoints | `eks_cluster_endpoint`, `rds_endpoint`, `redis_endpoint`, ECR repository URLs |

> [!NOTE]
> **Key Terraform & Cloud Architecture Notes:**
> * **Staging VPC Shortcut vs. Enterprise 3-Tier:** In [`infra/terraform/main.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf), we intentionally use `public_subnets` only with `enable_nat_gateway = false` (saving ~\$35–\$70/month in NAT Gateway fees). RDS and Redis stay unreachable from the public internet via `publicly_accessible = false` and Security Groups restricted to `10.0.0.0/16`. In enterprise production, move EKS to private subnets behind a NAT Gateway and RDS/Redis to isolated database subnets with zero internet route.
> * **ECR `force_delete = true` (Teardown Only):** Does **not** auto-delete images when Kubernetes pulls them. It only allows `terraform destroy` to wipe non-empty ECR repos cleanly in one command (avoiding `RepositoryNotEmptyException`) when shutting down AWS to stop billing. **Never delete ECR images while the cluster is running:** `:latest` defaults to `imagePullPolicy: Always`, and new EC2 nodes have empty disks—deleting images from ECR breaks pod restarts and HPA scale-ups with `ImagePullBackOff`.


> [!NOTE]
> **Key VPC Networking & Cost Decisions (`infra/terraform/main.tf`):**
> * **ALB Subnet Discovery Tags:** Public subnets carry `"kubernetes.io/role/elb" = "1"` and `"kubernetes.io/cluster/<cluster_name>" = "shared"` so the AWS Load Balancer Controller knows where to bind the public ALB.
> * **No NAT Gateway (`enable_nat_gateway = false`):** Matches the reference architecture and saves ~\$35–\$70/month across 2 AZs. EKS nodes sit in public subnets (`map_public_ip_on_launch = true`) and reach OpenAI/GitHub directly via the free Internet Gateway (IGW).
> * **Database & Cache Isolation:** Even without private subnets, RDS PostgreSQL (`5432`) and ElastiCache Redis (`6379`) remain unreachable from the public internet via `publicly_accessible = false` and Security Groups locked strictly to VPC CIDR `10.0.0.0/16`.
> * See [building_phase.md (Phase 10.5 & 10.6)](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/building_phase.md#L2352-L2435) for the full WHAT/WHY/WHEN/HOW resource blueprint and VPC traffic-flow diagram.

### How the 6 Terraform Sections Connect ([`infra/terraform/main.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf))

The 6 sections in `main.tf` are wired together by Terraform resource references (passing one block's `id`, `name`, `arn`, or `subnet_ids` into another), which defines Terraform's dependency graph:

```text
1. module.vpc
   ├── vpc_id ──────────────┬──► 2. module.eks (line 81)
   │                        ├──► 3. aws_security_group.rds (line 153)
   │                        └──► 3. aws_security_group.elasticache (line 185)
   ├── public_subnets ──────┬──► 2. module.eks (line 82)
   │                        ├──► 4. aws_db_subnet_group.main (line 219) ──► postgres (line 236)
   │                        └──► 4. aws_elasticache_subnet_group.main (line 247) ──► redis (line 260)
   ├── cidr "10.0.0.0/16" ──────► 3. SG ingress rules (lines 165, 196)  [lets EKS Pods reach DB/Redis]
   └── public_subnet_tags ──────► ALB Controller discovers public subnets for ALBs (lines 61–64)

3. Security Groups
   ├── aws_security_group.rds.id ─────────► 4. aws_db_instance.postgres (line 237)
   └── aws_security_group.elasticache.id ─► 4. aws_elasticache_cluster.redis (line 261)

5. IAM Policy (LBC)
   └── aws_iam_policy.lbc.arn + module.eks node iam_role_name
       └──► aws_iam_role_policy_attachment.lbc (lines 314–317)  [connects 5 ──► 2]

6. S3 & 6 ECR Repos (standalone in Terraform)
   └── Not referenced by other Terraform blocks; connected later by CI/CD & K8s manifests.
```

#### Exact Connection Lines in `infra/terraform/main.tf`
* **1 → 2 (VPC to EKS):** [`main.tf#L81-L82`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L81-L82) (`vpc_id = module.vpc.vpc_id`, `subnet_ids = module.vpc.public_subnets`)
* **1 → 3 (VPC to Firewalls):** [`main.tf#L153`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L153) & [`main.tf#L185`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L185) (`vpc_id`), plus `cidr_blocks = ["10.0.0.0/16"]` at [`main.tf#L165`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L165) & [`main.tf#L196`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L196)
* **1 → 4 (VPC Subnets to DB & Redis):** `aws_db_subnet_group.main` ([`main.tf#L219`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L219)) → `postgres` ([`main.tf#L236`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L236)), and `aws_elasticache_subnet_group.main` ([`main.tf#L247`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L247)) → `redis` ([`main.tf#L260`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L260))
* **3 → 4 (Firewalls to DB & Redis):** `vpc_security_group_ids = [aws_security_group.rds.id]` ([`main.tf#L237`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L237)) and `security_group_ids = [aws_security_group.elasticache.id]` ([`main.tf#L261`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L261))
* **5 → 2 (IAM to EKS Nodes):** `aws_iam_role_policy_attachment.lbc` ([`main.tf#L314-L317`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L314-L317)) attaches `aws_iam_policy.lbc.arn` to `module.eks.eks_managed_node_groups["default"].iam_role_name`

#### Connections That Happen *Outside* Terraform (at Runtime / CI Time)
* **EKS Pods → RDS / Redis:** Allowed by the `10.0.0.0/16` SG ingress rules, wired via [`outputs.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/outputs.tf) → Infisical (`DATABASE_URL`, `REDIS_URL`) → EKS Secret `app-secrets`.
* **GitHub Actions / EKS → ECR (6) & EKS (2):** Wired via `access_entries` ([`main.tf#L91-L103`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L91-L103)), the `github-actions-ai-reviewer` IAM role, and `infra/k8s/*.yaml` image URLs.
* **ALB Controller → VPC (1):** Discovers public subnets via `public_subnet_tags` ([`main.tf#L61-L64`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L61-L64)) and creates ALBs using the IAM policy from section 5.

### How `Dockerfile` → ECR → EKS Works (Why a Single `image:` Line Is Enough)

**AWS never reads your `Dockerfile`s directly.** A `Dockerfile` is only used **once** on GitHub's Ubuntu runner to build a container image. From there, three separate mechanisms connect `Dockerfile` → **ECR** → **EKS**:

```text
1. BUILD & PUSH (GitHub Actions: service-ci.yml)
   services/gateway/Dockerfile
      │  docker build -t <ID>.dkr.ecr.us-east-1.amazonaws.com/gateway:$GITHUB_SHA
      ▼
   AWS ECR (repo named "gateway", created by main.tf)

2. POINT EKS AT THAT EXACT ADDRESS (K8s manifest + CI)
   gateway.yaml line 80: ${AWS_ACCOUNT_ID}.dkr.ecr.us-east-1.amazonaws.com/gateway:latest
      │  (replaced with real 12-digit ID on apply; later updated to :$GITHUB_SHA by CI)
      ▼
   EKS Control Plane schedules Pod onto an EC2 worker node

3. AUTHENTICATE & PULL (EC2 Worker Node → ECR)
   kubelet on EC2 node reads the full `image:` URL
      │  uses the node's IAM Role (auto-attached AmazonEC2ContainerRegistryReadOnly)
      ▼
   Pulls layers from private ECR → starts container on port 8000
```

1. **Build & Push (`Dockerfile` → ECR):**
   Each thin caller (e.g., [`gateway.yml#L16-L20`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/.github/workflows/gateway.yml#L16-L20)) passes `service: gateway` to [`service-ci.yml#L69-L80`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/.github/workflows/service-ci.yml#L69-L80), which logs into ECR via `amazon-ecr-login@v2`, builds from `./services/$SERVICE/Dockerfile`, and pushes both `:$GITHUB_SHA` and `:latest` to the matching ECR repository created by [`main.tf#L332-L340`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L332-L340) (`name = "gateway"`). Same pattern for all 5 services plus `evaluate` in [`evaluate.yml#L40-L43`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/.github/workflows/evaluate.yml#L40-L43).
2. **Why one `image:` line is enough to locate it:**
   The line in [`gateway.yaml#L80`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/gateway.yaml#L80) is a globally unique container address:

   | Segment | Meaning |
   |---|---|
   | `<AWS_ACCOUNT_ID>` | AWS account owning the registry (injected via `envsubst` / PowerShell `-replace` on first apply) |
   | `.dkr.ecr.us-east-1.amazonaws.com` | AWS ECR endpoint for region `us-east-1` |
   | `/gateway` | Exact ECR repo name (`aws_ecr_repository.gateway` in `main.tf`) |
   | `:latest` (or `:$GITHUB_SHA`) | Image tag to pull inside that repo |

   On subsequent pushes to `main`, [`service-ci.yml#L110-L113`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/.github/workflows/service-ci.yml#L110-L113) swaps that tag live in EKS using `kubectl set image` (including `extra_deployment` for `webhook-worker` and `learner-worker`).
3. **How EKS pulls from private ECR with no password or `imagePullSecrets`:**
   `terraform-aws-modules/eks/aws` ([`main.tf#L74-L141`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L74-L141)) automatically attaches **`AmazonEC2ContainerRegistryReadOnly`** to your `t3.small` worker node IAM role. When a Pod lands on an EC2 node, `kubelet` uses that node role to fetch a temporary ECR token automatically, pulls the image layers over HTTPS, caches them on disk, and starts the container.

---

## 8. Architectural Deep Dives & Interview Resources

* **[System Components Guide (`docs/SYSTEM_COMPONENTS.md`)](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/docs/SYSTEM_COMPONENTS.md):** Detailed breakdown of every single service, database, Kubernetes object, and cloud resource—explaining the **human definition**, **why we need it**, and **what breaks if we don't use it**.
* **[Interview & Resume Master Guide (`docs/INTERVIEW_AND_RESUME_GUIDE.md`)](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/docs/INTERVIEW_AND_RESUME_GUIDE.md):** Complete resume-ready bullet points, technical skills checklist, and a step-by-step chronological speaking script to explain the system architecture, design decisions, and edge-case recoveries to senior interviewers.


