# AI Code Reviewer — Building Phase Documentation & Knowledge Base

This document provides a comprehensive, phased engineering breakdown of how the entire production AI Code Reviewer is built from scratch. It contains exact architectural patterns, code evolution (legacy vs. modern), and a complete Q&A knowledge bank answering every real-world question encountered during development.

---

## 📑 Table of Contents

1. [Phase 0: Overall Architecture & End-to-End Workflow](#phase-0-overall-architecture--end-to-end-workflow)
2. [Phase 1: Database Migration & Schema Design (PostgreSQL + Alembic)](#phase-1-database-migration--schema-design-postgresql--alembic)
3. [Phase 2: Microservices Implementation](#phase-2-microservices-implementation)
   - [2.1 Gateway Microservice (Port 8000)](#21-gateway-microservice-port-8000)
   - [2.2 Webhook Microservice & Celery Worker (Port 8001)](#22-webhook-microservice--celery-worker-port-8001)
   - [2.3 Orchestrator Microservice & LangGraph AI Multi-Agent (Port 8002)](#23-orchestrator-microservice--langgraph-ai-multi-agent-port-8002)
   - [2.4 Reviewer Microservice (Port 8003)](#24-reviewer-microservice-port-8003)
   - [2.5 Learner Microservice (Port 8004)](#25-learner-microservice-port-8004)
4. [Phase 3: Observability & Monitoring (Prometheus + Grafana)](#phase-3-observability--monitoring-prometheus--grafana)
5. [Phase 4: RAGAS LLM Evaluation & Quality Gates](#phase-4-ragas-llm-evaluation--quality-gates)
6. [Phase 5: Evolutionary Migration (Adding `code_snippet` to Findings)](#phase-5-evolutionary-migration-adding-code_snippet-to-findings)
7. [Phase 6: Kubernetes Infrastructure Code (Part 1: ConfigMap, Secret & Migration Job)](#phase-6-kubernetes-infrastructure-code-part-1-configmap-secret--migration-job)
8. [Phase 7: Kubernetes Infrastructure Code (Part 2: Ingress, Gateway & Webhook Service)](#phase-7-kubernetes-infrastructure-code-part-2-ingress-gateway--webhook-service)
9. [Phase 8: Kubernetes Infrastructure Code (Part 3: Webhook Worker, Orchestrator, Reviewer & Learner)](#phase-8-kubernetes-infrastructure-code-part-3-webhook-worker-orchestrator-reviewer--learner)
10. [Code Evolution & Best Practices (Legacy 1.4 vs Modern 2.0)](#code-evolution--best-practices-legacy-14-vs-modern-20)
11. [Comprehensive Q&A Knowledge Bank](#comprehensive-qa-knowledge-bank)
12. [Upcoming Modules in Syllabus](#upcoming-modules-in-syllabus)

---

## Phase 0: Overall Architecture & End-to-End Workflow

The system is designed as a distributed, event-driven microservices platform.

![Architecture Reference Diagram](assets/architecture_reference.png)

### End-to-End Sequence:
1. **GitHub Pull Request Event**: A developer opens or pushes commits to a Pull Request.
2. **AWS Application Load Balancer**: Routes the external webhook traffic to the Gateway Service.
3. **Gateway Service (8000)**: Verifies HMAC SHA-256 signature (`X-Hub-Signature-256`) to ensure the request is authentically from GitHub, then forwards to the internal Webhook Service.
4. **Webhook Service (8001)**: Parses PR metadata, checks for duplicate commit SHAs in PostgreSQL, inserts a `pending` PR record, and offloads background processing to Redis queue (`webhook`). Responds to GitHub with `202 Accepted` in `<50ms`.
5. **Celery Worker**: Picks the job off Redis and invokes the Orchestrator Service.
6. **Orchestrator Service (8002)**: Authenticates with GitHub via RS256 JWT, pulls the unified raw diff, queries past team patterns from Postgres, and dispatches to **4 parallel LangGraph AI agents** (`static_analysis`, `security`, `style`, `architecture`). Merges findings and saves them to DB.
7. **Reviewer Service (8003)**: Posts inline diff comments (`side: "RIGHT"`) and a Markdown summary directly to the GitHub PR. Fallbacks to summary if lines are outside the diff (HTTP 422 resilience). Updates status to `reviewed`.
8. **PR Merged & Learner Service (8004)**: When the PR merges, Webhook triggers the Learner worker. It extracts all `warning` and `error` findings and upserts them into `patterns` table, increasing their frequency.

```mermaid
flowchart TD
    A[👨‍💻 Developer creates PR] --> B[🐙 GitHub Webhook Event]
    B --> C[🚪 Gateway Service :8000]
    C -- Validates HMAC SHA-256 --> D[🪝 Webhook Service :8001]
    D -- Deduplicates SHA in DB --> E[(🗄️ PostgreSQL)]
    D -- Enqueues job --> F[(⚡ Redis Queue)]
    F --> G[⚙️ Celery Worker]
    G --> H[🧠 Orchestrator Service :8002]
    H -- Fetches PR diff --> B
    H -- Loads top patterns --> E
    H -- Parallel Multi-Agent Review --> I{4 LangGraph Agents}
    I --> I1[🔍 Static Analysis Agent]
    I --> I2[🛡️ Security Agent]
    I --> I3[🎨 Style Agent]
    I --> I4[🏗️ Architecture Agent]
    I1 & I2 & I3 & I4 --> J[Merge & Deduplicate Findings]
    J --> E
    J --> K[💬 Reviewer Service :8003]
    K -- Posts inline comments --> A
    A -- When PR Merged --> L[📈 Learner Service :8004]
    L -- Upserts recurring patterns --> E
```

---

## Phase 1: Database Migration & Schema Design (PostgreSQL + Alembic)

All microservices share a single PostgreSQL database. Migrations are managed via **Alembic** using asynchronous drivers (`asyncpg`).

![Database Schema Diagram](assets/database_schema_diagram.png)

### Tables Specification & Purpose

#### 1. `pull_requests` Table
* **Relative Model Location:** [`db/models.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/db/models.py)
* **Purpose:** Stores PR metadata, commit SHAs for deduplication, and track review lifecycle (`pending` $\rightarrow$ `reviewed`).

| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | `UUID` | Primary Key | Generated via `uuid.uuid4` |
| `repo_full_name` | `Text` | `nullable=False` | Full repository name (`owner/repo`) |
| `pr_number` | `Integer` | `nullable=False` | GitHub PR number |
| `head_sha` | `Text` | `nullable=False` | Git commit SHA (used for deduplication) |
| `installation_id` | `BigInteger` | `nullable=False` | GitHub App installation ID |
| `status` | `Text` | `nullable=False`, default: `'pending'` | Current review status (`pending`, `reviewed`) |
| `created_at` | `TIMESTAMP(tz)` | `server_default=now()`, `nullable=False` | Ingestion timestamp |

---

#### 2. `findings` Table
* **Relative Model Location:** [`db/models.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/db/models.py)
* **Purpose:** Stores every individual issue detected by the AI agents.
* **Key Concept:** Each row represents **one bug/finding**, NOT a file. A single file or PR can have multiple findings.

![Findings Table Example](assets/findings_table_example.png)

| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | `UUID` | Primary Key | Generated via `uuid.uuid4` |
| `pr_id` | `UUID` | Foreign Key (`pull_requests.id`), `nullable=True` | Linked PR identifier |
| `file` | `Text` | `nullable=True` | Relative file path where issue was found |
| `line` | `Integer` | `nullable=True` | Line number in code |
| `code_snippet` | `Text` | `nullable=True` | Actual code snippet that caused the finding (added for RAGAS evaluation) |
| `severity` | `Text` | `nullable=True` | Severity: `info`, `warning`, `error` |
| `message` | `Text` | `nullable=True` | Issue explanation & recommendation |
| `agent` | `Text` | `nullable=True` | Name of AI agent (`security`, `style`, etc.) |
| `created_at` | `TIMESTAMP(tz)` | `server_default=now()`, `nullable=False` | Creation timestamp |

##### Example Table Representation:
| id (PK) | pr_id | file | line | severity | message | agent |
|---|---|---|---|---|---|---|
| `uuid-1` | `pr-101` | `auth.py` | 12 | `error` | Hardcoded Stripe secret detected | `security` |
| `uuid-2` | `pr-101` | `auth.py` | 45 | `error` | SQL injection via string formatting | `security` |
| `uuid-3` | `pr-101` | `auth.py` | 80 | `info` | Function missing docstring | `style` |
| `uuid-4` | `pr-101` | `routes.py`| 104| `warning` | Unhandled exception on external HTTP call | `architecture` |

---

#### 3. `patterns` Table
* **Relative Model Location:** [`db/models.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/db/models.py)
* **Purpose:** Stores recurring coding mistakes learned from merged PRs. Injected into future reviews to adapt to team conventions.

| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | `UUID` | Primary Key | Generated via `uuid.uuid4` |
| `repo_full_name` | `Text` | `nullable=False` | Repository identifier |
| `pattern_text` | `Text` | `nullable=False` | Signature or description of recurring mistake |
| `agent` | `Text` | `nullable=False` | Category / Agent |
| `frequency` | `Integer` | `nullable=False`, default: `1` | Occurrences counter (incremented on PR merge) |
| `updated_at` | `TIMESTAMP(tz)` | `server_default=now()`, `nullable=False` | Timestamp of last occurrence |
| *Constraint* | `UniqueConstraint` | `(repo_full_name, pattern_text)` | Prevents duplicate pattern rows |

---

#### 4. `alembic_version` Table
* **Purpose:** 1-row internal table maintained by Alembic storing the current migration hash (e.g. `fd60e0b17b18`).

---

### Step-by-Step Alembic Setup & Execution

1. **Initialize Async Alembic:**
   ```powershell
   cd db
   uvx alembic init -t async migrations
   ```
2. **Wire `target_metadata = Base.metadata` in `db/migrations/env.py`**:
   ```python
   import sys
   from pathlib import Path
   sys.path.append(str(Path(__file__).resolve().parents[2]))
   from db.models import Base

   target_metadata = Base.metadata
   ```
3. **Start / Run PostgreSQL via Docker:**

   * **If container already exists (Turn it ON after restart / shut down):**
     ```powershell
     docker start codereviewer-db
     ```

   * **Verify it is running and healthy:**
     ```powershell
     docker ps --filter "name=codereviewer-db"
     docker exec codereviewer-db pg_isready -U user -d codereviewer
     ```

   * **Turn it OFF (when you want to stop it):**
     ```powershell
     docker stop codereviewer-db
     ```

   * **If creating fresh from scratch (First-time only):**
     ```powershell
     docker run -d --name codereviewer-db -e POSTGRES_USER=user -e POSTGRES_PASSWORD=password -e POSTGRES_DB=codereviewer -p 5433:5432 postgres:15-alpine
     ```
     *(Note: Mapped to port `5433` to prevent port collision with native Windows PostgreSQL 18 service).*
4. **Generate and Apply Migrations:**
   ```powershell
   uv run alembic revision --autogenerate -m "initial_schema"
   uv run alembic upgrade head
   uv run alembic current
   ```

---

## Phase 2: Microservices Implementation

### 2.1 Gateway Microservice (Port 8000)
* **Directory:** [`services/gateway/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/gateway)
* **Purpose:** Public security barrier. Validates incoming GitHub webhooks via HMAC SHA-256 signatures.

#### Key Mechanics:
1. Reads raw bytes: `body = await request.body()`.
2. Computes expected HMAC hash using secret:
   ```python
   expected = "sha256=" + hmac.new(settings.github_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
   ```
3. Performs constant-time comparison `hmac.compare_digest(expected, received_signature)` to prevent timing attacks.
4. Forwards event headers (`X-GitHub-Event`, `X-GitHub-Delivery`) to internal Webhook service (`http://webhook:8001/events`).
5. Exposes Prometheus `/metrics`.

---

### 2.2 Webhook Microservice & Celery Worker (Port 8001)
* **Directory:** [`services/webhook/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/webhook)
* **Purpose:** Ingestion, commit deduplication, and asynchronous job queuing.

```mermaid
flowchart TD
    A[Incoming GitHub PR Event] --> B{Action == 'closed' AND merged == true?}
    B -- Yes --> C[Find PR in DB & Enqueue 'trigger_learning' Celery Task]
    C --> End1[Return 202 'accepted']
    
    B -- No --> D{Action in 'opened', 'reopened', 'synchronize'?}
    D -- No (labeled, assigned, etc.) --> End2[Return 202 'skipped']
    
    D -- Yes --> E{Commit SHA already exists in DB?}
    E -- Yes --> End3[Return 202 'already_processing']
    
    E -- No --> F[Insert PR into DB with status='pending']
    F --> G[Enqueue 'analyze_pr' Celery Task to Redis]
    G --> End4[Return 202 'accepted']
```

#### Why Fast Response Matters:
GitHub webhooks time out after **10 seconds**. The Webhook service records the PR in Postgres and enqueues a Celery task in `<50ms`, returning `202 Accepted` immediately.

---

### 2.3 Orchestrator Microservice & LangGraph AI Multi-Agent (Port 8002)
* **Directory:** [`services/orchestrator/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/orchestrator)
* **Purpose:** The central AI Brain. Pulls code diffs, retrieves historical patterns, and coordinates 4 parallel specialized AI agents.

#### Execution Pipeline:
1. **GitHub App Authentication:** Signs an RS256 JWT with private key and exchanges it for a 1-hour installation access token.
2. **Unified Raw Diff Fetching:** Calls `GET /repos/{owner}/{repo}/pulls/{number}` with header `Accept: application/vnd.github.v3.diff` to fetch the complete PR diff in a single request.
3. **Pattern Retrieval:** Selects top 10 recurring issues from `patterns` table.
4. **LangGraph Parallel Fan-Out:**
   - **Static Analysis Agent:** Evaluates code complexity, unused variables, and naming.
   - **Security Scanner Agent:** Scans for OWASP Top 10, secrets, and SQL injections.
   - **Style Agent:** Evaluates readability, formatting, and incorporates learned patterns.
   - **Architecture Agent:** Checks separation of concerns, error handling, and dependency usage.
   - **Merge Node:** Combines findings from all 4 agents and deduplicates identical comments.
5. **Persistence & Forwarding:** Saves findings to `findings` table in PostgreSQL and posts review payload to Reviewer Service (`http://reviewer:8003/post-review`).

---

### 2.4 Reviewer Microservice (Port 8003)
* **Directory:** [`services/reviewer/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/reviewer)
* **Purpose:** Posts review findings back to the GitHub Pull Request.

#### Key Mechanics:
1. **Inline Comments (`side: "RIGHT"`):** Attaches comments to specific modified lines on the right side of the diff.
2. **HTTP 422 Resiliency Fallback:** If an agent suggests a line number outside the diff, GitHub returns `422 Unprocessable Entity`. Reviewer catches this 422 and immediately falls back to posting the full Markdown summary review, guaranteeing findings are delivered without failure.
3. **Status Update:** Updates `pull_requests.status` from `pending` $\rightarrow$ `reviewed`.

---

### 2.5 Learner Microservice (Port 8004)
* **Directory:** [`services/learner/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/learner)
* **Purpose:** Closes the continuous learning feedback loop.

#### Key Mechanics:
1. Triggered when a PR is `closed` and `merged == True`.
2. Queries all `warning` and `error` findings generated for that PR.
3. Executes atomic PostgreSQL Upsert:
   ```sql
   INSERT INTO patterns (repo_full_name, pattern_text, frequency)
   VALUES (:repo, :text, 1)
   ON CONFLICT (repo_full_name, pattern_text)
   DO UPDATE SET frequency = patterns.frequency + 1;
   ```
4. Future reviews for this repository automatically become smarter without retraining model weights!

---

## Phase 3: Observability & Monitoring (Prometheus + Grafana)

* **Directory:** [`monitoring/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/monitoring)

### How Prometheus Scrapes FastAPI Services:
1. Each service includes `Instrumentator().instrument(app).expose(app)`.
2. Middleware tracks request counts, status codes (2xx, 4xx, 5xx), and latencies, exposing them on `GET /metrics`.
3. In [`monitoring/prometheus.yml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/monitoring/prometheus.yml), scrape jobs target all 5 services every 15 seconds:
   - `gateway:8000`
   - `webhook:8001`
   - `orchestrator:8002`
   - `reviewer:8003`
   - `learner:8004`
4. Grafana visualizes the metrics via dashboard [`monitoring/grafana-dashboard.json`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/monitoring/grafana-dashboard.json).

---

## Phase 4: RAGAS LLM Evaluation & Quality Gates

* **Directory:** [`scripts/`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/scripts)
* **File:** [`scripts/evaluate.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/scripts/evaluate.py)

### Architecture of LLM Evaluation:
To prevent hallucinations and monitor review quality over time, a batch evaluation script runs periodically (via Kubernetes CronJob or CI/CD).

```text
       ┌────────────────────────┐
       │ PostgreSQL (RDS)       │
       │ 'findings' & 'pull_req'│
       └───────────┬────────────┘
                   │
                   ▼ (SELECT f.message, f.file LIMIT 50)
       ┌────────────────────────┐
       │ scripts/evaluate.py    │
       │ (RAGAS Evaluation Job) │
       └───────────┬────────────┘
                   │
                   ├── 1. Format Dataset:
                   │      • question: "What issues exist in this code?"
                   │      • answer: finding.message
                   │      • contexts: [finding.file]
                   │
                   ├── 2. Evaluate with RAGAS (faithfulness, answer_relevancy)
                   │
                   └── 3. Quality Gate Check:
                          faithfulness < 0.70 ──► sys.exit(1) (Fails CI/CD Pipeline!)
```

---

## Phase 5: Evolutionary Migration (Adding `code_snippet` to Findings)

### The Architectural Limitation of Baseline Code:
In the baseline design, `evaluate.py` only passes `contexts: [finding.file]`.
When RAGAS evaluates faithfulness, it only receives `["auth.py"]` with no actual code! It cannot factually verify whether the reported issue actually existed in that file.

### The Solution:
Extend `findings` table with a `code_snippet` column:

```mermaid
flowchart LR
    A["1. Update SQLAlchemy Models<br/>(add code_snippet column)"] --> B["2. alembic revision --autogenerate<br/>(creates migration script)"]
    B --> C["3. alembic upgrade head<br/>(alters PostgreSQL table)"]
    C --> D["4. Update Orchestrator & Evaluate<br/>(passes code snippet to RAGAS)"]
```

#### Updated Model:
```python
class Finding(Base):
    __tablename__ = "findings"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pr_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), ForeignKey("pull_requests.id"), nullable=True)
    file: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    line: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    code_snippet: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # 👈 Added!
    severity: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    agent: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
```

---

## Phase 6: Kubernetes Infrastructure Code (Part 1: ConfigMap, Secret & Migration Job)

In this phase, we translate our localized microservices into cloud-native Kubernetes workloads deployed to Amazon EKS. Following the **12-Factor App methodology**, application source code is completely decoupled from configuration and environment credentials.

![Kubernetes Configuration & Database Migration Architecture](assets/k8s_config_migration_diagram.png)

```mermaid
flowchart TD
    subgraph K8s Storage & Configuration
        CM["📄 ConfigMap: app-config<br/>(Cluster URLs, Redis, Langfuse)"]
        SEC["🔐 Secret: app-secrets<br/>(GitHub RSA Key, OpenAI API Key, DB URL)"]
    end

    subgraph Batch Execution
        JOB["⚙️ Kubernetes Job: db-migrate<br/>(Alembic Migration Runner)"]
    end

    subgraph Microservices Deployments
        PODS["🚀 Microservice Pods<br/>(Gateway, Webhook, Orchestrator, Reviewer, Learner)"]
    end

    CM -->|envFrom: configMapRef| PODS
    SEC -->|envFrom: secretRef| PODS
    SEC -->|secretKeyRef: DATABASE_URL| JOB
    JOB -->|alembic upgrade head| RDS[(🗄️ AWS RDS PostgreSQL)]
```

---

### 6.0 The Developer's Master Guide to Kubernetes: Basics, Mindset & Creation Technique

To become a confident cloud & backend engineer, you do not need to memorize hundreds of YAML options. You need to understand the **core mental models**, the **developer mindset**, and the **universal creation techniques**.

#### 1. The Core Basics (The "Shipping Harbor" Mental Model)
If you understand a shipping harbor, you understand Kubernetes forever:

```
┌────────────────────────────────────────────────────────────────────────┐
│                        KUBERNETES CLUSTER                              │
│                                                                        │
│  [ Harbor Control Tower : Control Plane / API Server ]                 │
│                                                                        │
│  ┌───────────────────────┐          ┌───────────────────────┐          │
│  │ WORKER NODE (Cargo Ship)│        │ WORKER NODE (Cargo Ship)│        │
│  │  ┌─────────────────┐  │          │  ┌─────────────────┐  │          │
│  │  │  POD (Container)│  │          │  │  POD (Container)│  │          │
│  │  │  [FastAPI App]  │  │          │  │  [FastAPI App]  │  │          │
│  │  └─────────────────┘  │          │  └─────────────────┘  │          │
│  └───────────────────────┘          └───────────────────────┘          │
│                                                                        │
│  [ SERVICE ] ──► Radio Dispatcher with Static Call Sign (ClusterIP)     │
│  [ INGRESS ] ──► Harbor Entrance Customs Gate (Public Web Routing)      │
└────────────────────────────────────────────────────────────────────────┘
```

* **Cluster**: The entire shipping harbor (all the servers, networking, and storage pooled together).
* **Node**: A physical machine or virtual server (e.g. an AWS EC2 instance). Nodes provide CPU and RAM.
* **Pod**: The smallest deployable unit. A Pod is a lightweight wrapper around your Docker container(s). Each Pod gets its own private IP address inside the cluster.
* **Deployment**: The "Harbor Master". You tell a Deployment: *"I always want 2 copies (replicas) of the Gateway running"*. If a pod crashes or a server catches fire, the Deployment automatically creates a new pod on a healthy node to replace it.
* **Service**: The "Static Radio Dispatcher". Pods are temporary—they die and get replaced with brand new, random IP addresses. A `Service` gives your pods a single, permanent DNS name (like `http://gateway:8000`) and automatically balances traffic across all healthy pods behind it.
* **Ingress**: The "Harbor Gate". Services are only reachable *inside* the private cluster network. An `Ingress` is the public front door connected to an external Load Balancer that lets users from the internet reach your services.
* **ConfigMap & Secret**: The "Cargo Manifest & Secure Safe". Separates settings and passwords from the container code.
* **Job**: A "One-Time Cargo Crane". Runs a task to completion (e.g., `alembic upgrade head`) and stops.

---

#### 2. Does Kubernetes Require Specific File Names? How Does It Know What to Do?

> [!IMPORTANT]
> **Kubernetes does NOT care what you name your files.**
> There is NO rule saying you must create `configmap.yaml` or `gateway.yaml`. You could name the file `potato.yaml` or `my-project.yml` and Kubernetes will execute it identically.

##### How Kubernetes Actually Knows What to Do:
When you run `kubectl apply -f filename.yaml`, `kubectl` sends the file's **contents** over HTTP to the Kubernetes API server (`kube-apiserver`). 

The API server ignores the filename completely and reads only two critical fields inside the YAML:
1. **`kind:`** (e.g. `Deployment`, `Service`, `ConfigMap`, `Job`)  
   👉 *This tells Kubernetes WHAT action/controller to invoke.*
2. **`metadata.name:`** (e.g. `gateway`, `app-config`, `db-migrate`)  
   👉 *This gives the object a unique ID inside the cluster's internal database (etcd).*

Inside Kubernetes, every object is indexed as:
```text
/<ResourceKind>/<Namespace>/<ResourceName>
# Examples:
/configmaps/default/app-config
/deployments/default/gateway
/jobs/default/db-migrate
```

##### Why Do We Name Files `configmap.yaml`, `gateway.yaml`, etc.?
**Purely for human developers!** Separating components into descriptive files makes git commits readable, keeps code reviews clean, and allows teammates to find configurations instantly.

##### Multi-Document Files (The `---` Separator):
You can even combine multiple Kubernetes resources into a **single file** using three dashes `---`:
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: gateway
spec: ...
---
apiVersion: v1
kind: Service
metadata:
  name: gateway
spec: ...
```
When you run `kubectl apply -f gateway.yaml`, Kubernetes creates both the Deployment and the Service simultaneously.

---

#### 3. The Developer Mindset: The 4-Question Framework

Whenever you start a brand new project and need to build Kubernetes files, ask yourself these **4 questions in exact order**:

##### 1. Text Decision Flowchart:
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

##### 2. Architectural Diagram:
![The Kubernetes Developer Mindset: 4 Questions in Order](assets/k8s_developer_mindset_flowchart.png)

##### 3. Logic Flowchart:

```mermaid
flowchart TD
    Q1["1. What code needs to run?"] --> A1{"Lifecycle?"}
    A1 -->|Runs Forever| D["Deployment (FastAPI, Celery worker)"]
    A1 -->|Runs Once & Stops| J["Job (DB Migration, Script)"]
    A1 -->|Runs on Schedule| CJ["CronJob (Nightly Evaluation)"]

    Q2["2. What configuration does it need?"] --> A2{"Confidential?"}
    A2 -->|Public URLs, Hosts| CM["ConfigMap"]
    A2 -->|Passwords, Private Keys| SEC["Secret"]

    Q3["3. How do other services reach it?"] --> A3{"Audience?"}
    A3 -->|Internal Microservices Only| SVC["Service (type: ClusterIP)"]
    A3 -->|Public Internet Traffic| ING["Ingress (ALB Load Balancer)"]

    Q4["4. How do we keep it healthy?"] --> A4["Probes & Resources"]
    A4 --> P1["livenessProbe: Restart if frozen (/health)"]
    A4 --> P2["readinessProbe: Wait until booted before sending traffic"]
    A4 --> P3["resources: requests (guaranteed) & limits (maximum)"]
```

---

#### 4. The Developer Technique: Building Files Without Guesswork

##### Why didn't `k-deploy` or `k-service` work in your editor?
Editor snippets (like typing `k-deploy` and hitting `Tab`) only work if:
1. You have installed a specific 3rd-party extension (such as **"Kubernetes Snippets"** by Juan Blanco).
2. The file language mode at the bottom-right corner of your editor is explicitly set to **YAML** (not "Plain Text").

##### The Foolproof Universal Method (Works on ANY machine with zero extensions):
Senior engineers never rely on editor plugins because they break across different computers. Instead, use the **offline client dry-run generator**:

```bash
# 1. Generate ConfigMap template
kubectl create configmap app-config --from-literal=KEY=val --dry-run=client -o yaml > configmap.yaml

# 2. Generate Secret template
kubectl create secret generic app-secrets --from-literal=PASSWORD=secret --dry-run=client -o yaml > secret.yaml

# 3. Generate Job template
kubectl create job db-migrate --image=myimage --dry-run=client -o yaml > migration-job.yaml

# 4. Generate Deployment template (with 2 replicas and port)
kubectl create deployment gateway --image=myimage --port=8000 --replicas=2 --dry-run=client -o yaml > gateway.yaml

# 5. Generate Service template
kubectl create service clusterip gateway --tcp=8000:8000 --dry-run=client -o yaml > gateway-service.yaml
```

##### The 5-Step Project Pipeline:
1. **Dockerize First:** Write and test your `Dockerfile` locally with `docker run`. Never attempt to write Kubernetes manifests for an application that doesn't run cleanly in Docker.
2. **Audit Environment Variables:** Open your `.env` or settings file. Split variables into two piles:
   - Non-sensitive (URLs, Ports, Hostnames) ➔ Go into `configmap.yaml`.
   - Sensitive (Database passwords, API tokens, Private keys) ➔ Go into `secret.yaml`.
3. **Generate Skeletons:** Run the `kubectl create ... --dry-run=client -o yaml` commands above to produce valid boilerplate.
4. **Wire Them Together:**
   - Add `envFrom:` pointing to your `configMapRef` and `secretRef`.
   - Add `resources:` (`requests` and `limits`).
   - Add `livenessProbe` and `readinessProbe` pointing to your `/health` route.
5. **Apply & Verify:**
   ```bash
   kubectl apply -f infra/k8s/
   kubectl get pods
   kubectl describe pod <pod-name>   # 👈 Your #1 debugging command
   kubectl logs <pod-name>           # 👈 Check application console logs
   ```

---

### 6.1 Centralized ConfigMap (`infra/k8s/configmap.yaml`)
* **File Location:** [`infra/k8s/configmap.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/configmap.yaml)
* **API Version & Kind:** `v1 / ConfigMap`
* **Purpose:** Stores non-sensitive configuration values and internal cluster networking endpoints.

#### 1. Template Generation Command (CLI):
```bash
kubectl create configmap app-config \
  --from-literal=LANGFUSE_HOST="https://us.cloud.langfuse.com" \
  --from-literal=REDIS_URL="redis://ai-code-reviewer-redis...:6379/0" \
  --from-literal=WEBHOOK_SERVICE_URL="http://webhook:8001" \
  --dry-run=client -o yaml > infra/k8s/configmap.yaml
```

#### 2. Raw Template Output from Kubernetes:
```yaml
apiVersion: v1
data:
  LANGFUSE_HOST: https://us.cloud.langfuse.com
  REDIS_URL: redis://ai-code-reviewer-redis...:6379/0
  WEBHOOK_SERVICE_URL: http://webhook:8001
kind: ConfigMap
metadata:
  name: app-config
```

#### 3. Final Production Manifest:
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: app-config
data:
  LANGFUSE_HOST: "https://us.cloud.langfuse.com"
  REDIS_URL: "redis://ai-code-reviewer-redis.khmhzg.0001.use1.cache.amazonaws.com:6379/0"
  WEBHOOK_SERVICE_URL: "http://webhook:8001"
  ORCHESTRATOR_SERVICE_URL: "http://orchestrator:8002"
  REVIEWER_SERVICE_URL: "http://reviewer:8003"
  LEARNER_SERVICE_URL: "http://learner:8004"
```

#### 4. Detailed Breakdown of Keys:
1. **`apiVersion: v1`**: Core API group for basic cluster resources (`Pod`, `Service`, `ConfigMap`, `Secret`).
2. **`kind: ConfigMap`**: Resource type defining an unencrypted key-value configuration dictionary.
3. **`metadata.name: app-config`**: The unique identifier in the cluster referenced by pods via `configMapRef`.
4. **`LANGFUSE_HOST`**: Cloud endpoint for Langfuse LLM generation traces, token metrics, and latency graphs.
5. **`REDIS_URL`**: AWS ElastiCache Redis cluster URI used by Celery task queues (`webhook` and `learning`).
6. **`*_SERVICE_URL`**: Internal Kubernetes CoreDNS service names. In Kubernetes, any Service named `webhook` exposed on port `8001` is automatically resolvable cluster-wide at `http://webhook:8001`. This completely eliminates hardcoded container IP addresses.
7. **Why is there NO `GATEWAY_SERVICE_URL` here?** Nothing inside the cluster ever calls `gateway`. It is the **public front door** (traffic flows *outward-to-inward*: `GitHub -> Ingress -> Gateway -> Webhook`). Only internal services that receive calls from other pods get a ConfigMap URL.

---

### 6.2 Centralized Secret (`infra/k8s/secret.yaml`)
* **File Location:** [`infra/k8s/secret.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/secret.yaml)
* **API Version & Kind:** `v1 / Secret` (`type: Opaque`)
* **Purpose:** Stores sensitive data like API keys, database passwords, and private keys.

#### 1. Template Generation Command (CLI):
```bash
kubectl create secret generic app-secrets \
  --from-literal=GITHUB_APP_ID="3551327" \
  --from-literal=OPENAI_API_KEY="sk-proj-..." \
  --dry-run=client -o yaml > infra/k8s/secret.yaml
```

#### 2. Raw Template Output from Kubernetes:
```yaml
apiVersion: v1
data:
  GITHUB_APP_ID: MzU1MTMyNw==
  OPENAI_API_KEY: c2stcHJvai0uLi4=
kind: Secret
metadata:
  name: app-secrets
```
*(Notice: Kubernetes automatically base64-encodes values under `data:`. For complex multiline strings like RSA keys, we switch `data:` to `stringData:`).*

#### 3. Final Production Manifest:
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: app-secrets
type: Opaque
stringData:
  GITHUB_WEBHOOK_SECRET: "myWebhookSecret_abc123XYZ789"
  GITHUB_APP_ID: "3551327"
  GITHUB_APP_PRIVATE_KEY: |
    -----BEGIN RSA PRIVATE KEY-----
    MIIEpAIBAAKCAQEApnHCmXo9zHN1MoIkzBLgMZD5wMKLJB4gqTLqcmzcA8IRtOck
    ...
    -----END RSA PRIVATE KEY-----
  OPENAI_API_KEY: "sk-proj-..."
  LANGFUSE_PUBLIC_KEY: "pk-lf-..."
  LANGFUSE_SECRET_KEY: "sk-lf-..."
  DATABASE_URL: "postgresql+asyncpg://dbadmin:YourStrongPassword123!@ai-code-reviewer-postgres.cshe84og0h2z.us-east-1.rds.amazonaws.com/codereviewer"
```

#### 4. Detailed Breakdown of Keys:
1. **`type: Opaque`**: Marks it as a standard, general-purpose Secret holding arbitrary key-value pairs.
2. **`stringData:` vs `data:`**:
   - Lets you write your secret values in **plain text** inside the YAML file instead of manually encoding them in Base64 (Kubernetes converts them automatically when applied).
   - **Why this matters:** The GitHub App RSA Private Key is a multiline PEM file. Encoding and decoding multiline PEM files manually often introduces formatting corruptions (lost newlines). With `stringData:` and YAML's `|` block scalar, the PEM key format is preserved flawlessly.
   - *Security Reminder:* Base64 is encoding, not encryption. Store placeholder strings in Git (`...` or `REPLACE_ME`) and inject live secrets only at deploy time.
3. **`DATABASE_URL`**: Points to AWS RDS PostgreSQL using the `postgresql+asyncpg://` async dialect for all services, while Alembic dynamically converts it to `postgresql://` in `env.py`.

---

### 6.3 Database Migration Job (`infra/k8s/migration-job.yaml`)
* **File Location:** [`infra/k8s/migration-job.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/migration-job.yaml)
* **API Version & Kind:** `batch/v1 / Job`
* **Purpose:** Executes Alembic database migrations (`alembic -c /db/alembic.ini upgrade head`) inside the EKS cluster to update PostgreSQL to the latest schema revision.

#### 1. Template Generation Command (CLI):
```bash
kubectl create job db-migrate \
  --image=789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest \
  --dry-run=client -o yaml > infra/k8s/migration-job.yaml
```

#### 2. Raw Template Output from Kubernetes:
```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: db-migrate
spec:
  template:
    spec:
      containers:
      - image: 789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest
        name: db-migrate
      restartPolicy: Never
```

#### 3. Final Production Manifest:
```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: db-migrate
spec:
  backoffLimit: 3
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: migrate
          image: 789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest
          workingDir: /db
          command: ["alembic", "-c", "/db/alembic.ini", "upgrade", "head"]
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: app-secrets
                  key: DATABASE_URL
```

#### 4. Detailed Breakdown of Keys & Concepts:
1. **`apiVersion: batch/v1` & `kind: Job`**:
   - Belongs to the batch API group. Unlike a `Deployment` (which runs indefinitely and restarts on failure), a `Job` runs a container until it exits with code 0 and terminates.
2. **`restartPolicy: Never` & `backoffLimit: 3`**:
   - Never restart infinitely in place on syntax errors; retry up to 3 times if RDS Postgres has a transient network glitch.
3. **Where does the `--image=...` URI come from? (AWS ECR Breakdown)**:
   The URI `789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest` points to a **private Docker image stored in AWS Elastic Container Registry (ECR)**:
   * **`789438508565`**: Your specific **AWS Account ID** (12 digits).
   * **`.dkr.ecr.us-east-1.amazonaws.com`**: The **AWS ECR registry server** located in North Virginia (`us-east-1`).
   * **`/webhook`**: The **repository name** where your webhook Docker image was pushed (e.g., via `docker push` or GitHub Actions).
   * **`:latest`**: The **image version tag** (note: in production CI/CD, prefer immutable Git commit SHA tags instead of `:latest`).
4. **Why does `COPY db/ /db/` have `db` twice? (`workingDir: /db`)**:
   - In [`services/webhook/Dockerfile`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/webhook/Dockerfile), `COPY <source> <destination>` takes two arguments:
     - **`db/`** (first): The local source folder inside your Git repo (`git_hub_code_reviewer/db/`).
     - **`/db/`** (second, with leading slash): The destination folder inside the container's root filesystem (`/db/`).
   - Setting `workingDir: /db` starts the Job directly inside that copied folder where `alembic.ini` lives.
5. **How `env:` and `secretKeyRef` Inject Passwords Securely:**
   - **`env:`** is a YAML list inside a container's spec where you declare environment variables—**think of it as a `.env` file built into Kubernetes** (equivalent to `export DATABASE_URL=...`).
   - **`- name: DATABASE_URL`**: The variable name your code reads via `os.getenv("DATABASE_URL")`.
   - **`valueFrom:` + `secretKeyRef:`**: Tells Kubernetes to fetch the value dynamically from a `Secret` instead of hardcoding it in plain text.
   - **`name: app-secrets`**: The `Secret` resource (`metadata.name: app-secrets`) to inspect.
   - **`key: DATABASE_URL`**: The exact key inside `app-secrets` to copy into the container.
   - *(Indentation Rule: `valueFrom:` MUST align vertically right under `name:` inside `- name: DATABASE_URL` with the exact same indentation level).*

---

## Phase 7: Kubernetes Infrastructure Code (Part 2: Ingress, Gateway & Webhook Service)

In Part 2, we build the **public entry doorway** (`ingress.yaml`), the **security verifier** (`gateway.yaml`), and the **event intake service** (`webhook.yaml`).

```mermaid
flowchart LR
    GH["🐙 GitHub PR Webhook"] -->|HTTPS / HTTP| ALB["🌐 AWS ALB (ingress.yaml)"]
    ALB -->|Port 8000| GSVC["🔀 Service: gateway (ClusterIP)"]
    GSVC --> GPOD["🚪 Gateway Pods (replicas: 2)"]
    GPOD -->|Validates HMAC SHA-256\nhttp://webhook:8001| WSVC["🔀 Service: webhook (ClusterIP)"]
    WSVC --> WPOD["🪝 Webhook Pods (replicas: 2)"]
    WPOD -->|Enqueue task| REDIS["⚡ AWS ElastiCache Redis"]
```

---

### 7.1 AWS Application Load Balancer Ingress (`infra/k8s/ingress.yaml`)
* **File Location:** [`infra/k8s/ingress.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/ingress.yaml)
* **Thinking (4-Question Framework):** Answers **Q3 (Public Internet Traffic)**. Gives GitHub a single public URL to hit. All internal backend services remain hidden inside the private cluster.

#### 1. Template Generation Command (CLI — PowerShell):
```powershell
kubectl create ingress gateway-ingress `
  --class=alb `
  --rule='/*=gateway:8000' `
  --dry-run=client -o yaml | Out-File -Encoding utf8 infra/k8s/ingress.yaml
```
*(Note: The generator creates the basic structure, then you add the AWS Load Balancer Controller annotations and set `path: /`, `pathType: Prefix`).*

#### 2. Complete Reference Manifest (`infra/k8s/ingress.yaml`):
```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: gateway-ingress
  annotations:
    alb.ingress.kubernetes.io/scheme: internet-facing
    alb.ingress.kubernetes.io/target-type: ip
    alb.ingress.kubernetes.io/listen-ports: '[{"HTTP": 80}]'
    alb.ingress.kubernetes.io/healthcheck-path: /health
spec:
  ingressClassName: alb
  rules:
    - http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: gateway
                port:
                  number: 8000
```

#### 3. Line-by-Line Breakdown, Wiring & What Breaks:
1. **Why do we need an ALB?** Pods live inside private AWS subnets (`10.0.x.x`). GitHub on the internet cannot reach private IPs. An **Ingress** tells the **AWS Load Balancer Controller** (installed in EKS) to automatically spin up an external AWS Application Load Balancer (ALB) with a public DNS name.
2. **`alb.ingress.kubernetes.io/scheme: internet-facing`**: Makes the ALB accessible from the public internet (as opposed to `internal` for VPC-only traffic).
3. **`alb.ingress.kubernetes.io/target-type: ip`**: Tells the AWS ALB to route incoming traffic **directly to Pod IP addresses** (faster, fewer network hops than `instance` mode).
4. **`alb.ingress.kubernetes.io/listen-ports: '[{"HTTP": 80}]'`**: Configures the ALB to listen on Port 80 (in production with a custom domain + ACM certificate, update to `[{"HTTPS": 443}]`).
5. **`alb.ingress.kubernetes.io/healthcheck-path: /health`**: Tells AWS Target Groups to ping `GET /health` on every Gateway pod. If a pod stops returning `200 OK`, AWS pulls it out of rotation automatically.
6. **`ingressClassName: alb`**: Tells Kubernetes which Ingress Controller handles this file (AWS ALB vs NGINX/Traefik).
7. **Wiring Rule:** `backend.service.name: gateway` and `port.number: 8000` **must exactly match** the `ClusterIP` Service inside `gateway.yaml`.
8. **If It Breaks:** No AWS Load Balancer Controller installed in EKS means no public address ever appears. Wrong `backend.service.name` or wrong `port.number` causes AWS ALB to return `503 Service Unavailable`.

---

### 7.2 Gateway Deployment & Services (`infra/k8s/gateway.yaml`)
* **File Location:** [`infra/k8s/gateway.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/gateway.yaml)
* **Thinking (4-Question Framework):** Answers **Q1 (Runs forever: Deployment)**, **Q3 (Reachable by Ingress: Service)**, and **Q4 (Probes & Sizing)**. Combines 1 `Deployment` + 2 `Service`s in one file using `---`.

#### 1. Template Generation Commands (CLI — PowerShell):
```powershell
# 1. Generate Deployment skeleton
kubectl create deployment gateway `
  --image=789438508565.dkr.ecr.us-east-1.amazonaws.com/gateway:latest `
  --port=8000 `
  --replicas=2 `
  --dry-run=client -o yaml | Out-File -Encoding utf8 infra/k8s/gateway.yaml

# 2. Append document separator + ClusterIP Service skeleton
"---" | Add-Content -Encoding utf8 infra/k8s/gateway.yaml
kubectl create service clusterip gateway `
  --tcp=8000:8000 `
  --dry-run=client -o yaml | Add-Content -Encoding utf8 infra/k8s/gateway.yaml

# 3. Append document separator + LoadBalancer Service skeleton (optional direct LB)
"---" | Add-Content -Encoding utf8 infra/k8s/gateway.yaml
kubectl create service loadbalancer gateway-lb `
  --tcp=80:8000 `
  --dry-run=client -o yaml | Add-Content -Encoding utf8 infra/k8s/gateway.yaml
```

#### 2. Complete Reference Manifest (`infra/k8s/gateway.yaml`):
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: gateway
spec:
  replicas: 2
  selector:
    matchLabels:
      app: gateway
  template:
    metadata:
      labels:
        app: gateway
      annotations:
        prometheus.io/scrape: "true"
        prometheus.io/port: "8000"
        prometheus.io/path: "/metrics"
    spec:
      containers:
        - name: gateway
          image: 789438508565.dkr.ecr.us-east-1.amazonaws.com/gateway:latest
          ports:
            - containerPort: 8000
          envFrom:
            - configMapRef:
                name: app-config
            - secretRef:
                name: app-secrets
          resources:
            requests:
              cpu: 200m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 30
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
---
apiVersion: v1
kind: Service
metadata:
  name: gateway
spec:
  selector:
    app: gateway
  ports:
    - port: 8000
      targetPort: 8000
  type: ClusterIP
---
apiVersion: v1
kind: Service
metadata:
  name: gateway-lb
spec:
  selector:
    app: gateway
  ports:
    - port: 80
      targetPort: 8000
  type: LoadBalancer
```

#### 3. Key Anatomy, Wiring & What Breaks:
1. **`replicas: 2`**: High availability—keeps 2 Gateway pods alive at all times. If one crashes or a server node fails, the second handles all traffic with zero downtime.
2. **The Golden Label Matching Rule (`selector` vs `template.metadata.labels`)**:
   - `spec.selector.matchLabels.app: gateway` tells the Deployment which pods it owns.
   - `spec.template.metadata.labels.app: gateway` stamps that exact label onto every newly spawned Pod.
   - `Service.spec.selector.app: gateway` uses that same label to find Pods to send traffic to.
   - *If they mismatch:* Kubernetes rejects the Deployment or the Service shows empty endpoints (`no ready Pod`).
3. **Prometheus Auto-Discovery Annotations**:
   ```yaml
   annotations:
     prometheus.io/scrape: "true"
     prometheus.io/port: "8000"
     prometheus.io/path: "/metrics"
   ```
   Tells Prometheus to automatically scrape `/metrics` on port `8000` (provided by `prometheus-fastapi-instrumentator` in [`services/gateway/main.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/gateway/main.py)).
4. **CPU & Memory Sizing (`resources`)**:
   - `requests` (`cpu: 200m`, `memory: 256Mi`): Guaranteed minimum resources reserved by the Kubernetes Scheduler before placing the Pod on a Node (`200m` = 0.2 CPU core).
   - `limits` (`cpu: 500m`, `memory: 512Mi`): Hard upper ceiling. If memory exceeds `512Mi`, Kubernetes terminates the container with **`OOMKilled`** to protect other pods on the node.
5. **Self-Healing Health Checks (`livenessProbe` vs `readinessProbe`)**:
   - **`readinessProbe` (`initialDelaySeconds: 5`, `periodSeconds: 10`)**: Checks if the FastAPI server has finished booting. Until `GET /health` returns 200 OK, Kubernetes removes the pod from the Service so no user traffic hits an unready container.
   - **`livenessProbe` (`initialDelaySeconds: 10`, `periodSeconds: 30`)**: Checks if the running Python process is deadlocked/frozen. If it fails repeatedly, Kubernetes destroys and restarts the container.
6. **Why two Services (`gateway` ClusterIP + `gateway-lb` LoadBalancer)?**
   - `gateway` (`type: ClusterIP`, port `8000`): The standard internal Service that `ingress.yaml` forwards traffic to.
   - `gateway-lb` (`type: LoadBalancer`, port `80 -> 8000`): Directly creates a Classic/Network AWS Load Balancer bypassing Ingress. *Production Rule (Handbook Section 14):* Having both provisions two separate AWS Load Balancers (two public doors and two AWS bills). Keep `gateway-lb` only for quick direct testing before ALB Controller is installed, and delete it in production.
7. **What Breaks If Missing:**
   - Missing `envFrom` (`app-config`, `app-secrets`): Gateway fails signature verification (`GITHUB_WEBHOOK_SECRET` missing) and cannot reach `WEBHOOK_SERVICE_URL`.
   - Wrong `targetPort` (e.g., `80` instead of `8000`): Traffic reaches the Service, fails to connect to Uvicorn on `8000`, and returns connection refused / 502.

---

### 7.3 Webhook Deployment & Service (`infra/k8s/webhook.yaml`)
* **File Location:** [`infra/k8s/webhook.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/webhook.yaml)
* **Thinking (4-Question Framework):** Answers **Q1 (Runs forever: Deployment)**, **Q3 (Internal Service only: ClusterIP)**, and **Q4 (Probes & Sizing)**.

#### 1. Template Generation Commands (CLI — PowerShell):
```powershell
# 1. Generate Deployment skeleton
kubectl create deployment webhook `
  --image=789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest `
  --port=8001 `
  --replicas=2 `
  --dry-run=client -o yaml | Out-File -Encoding utf8 infra/k8s/webhook.yaml

# 2. Append document separator + ClusterIP Service skeleton
"---" | Add-Content -Encoding utf8 infra/k8s/webhook.yaml
kubectl create service clusterip webhook `
  --tcp=8001:8001 `
  --dry-run=client -o yaml | Add-Content -Encoding utf8 infra/k8s/webhook.yaml
```

#### 2. Complete Reference Manifest (`infra/k8s/webhook.yaml`):
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: webhook
spec:
  replicas: 2
  selector:
    matchLabels:
      app: webhook
  template:
    metadata:
      labels:
        app: webhook
      annotations:
        prometheus.io/scrape: "true"
        prometheus.io/port: "8001"
        prometheus.io/path: "/metrics"
    spec:
      containers:
        - name: webhook
          image: 789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest
          ports:
            - containerPort: 8001
          envFrom:
            - configMapRef:
                name: app-config
            - secretRef:
                name: app-secrets
          resources:
            requests:
              cpu: 200m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
          livenessProbe:
            httpGet:
              path: /health
              port: 8001
            initialDelaySeconds: 10
            periodSeconds: 30
          readinessProbe:
            httpGet:
              path: /health
              port: 8001
            initialDelaySeconds: 5
            periodSeconds: 10
---
apiVersion: v1
kind: Service
metadata:
  name: webhook
spec:
  selector:
    app: webhook
  ports:
    - port: 8001
      targetPort: 8001
  type: ClusterIP
```

#### 3. Key Architecture, Wiring & What Breaks:
* **Strictly Private (`ClusterIP` only):** Unlike Gateway, `webhook.yaml` has NO `LoadBalancer` and NO `Ingress` rule. It is completely unreachable from the outside internet—only `gateway` inside the cluster can reach it!
* **The 4-Layer Wiring Chain:**
  1. [`configmap.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/configmap.yaml): `WEBHOOK_SERVICE_URL: "http://webhook:8001"`
  2. `gateway` pod: Loads `WEBHOOK_SERVICE_URL` via `envFrom` and forwards verified GitHub payloads to `http://webhook:8001/webhook`.
  3. `webhook.yaml` (`Service`): Named `webhook`, listening on `port: 8001`, forwarding to `targetPort: 8001`, matching `selector: app: webhook`.
  4. `webhook.yaml` (`Deployment`): Pods labeled `app: webhook`, Uvicorn listening on `containerPort: 8001`, probes checking `/health` on port `8001`.
* **What Breaks If Missing:**
  * Mismatched Service name (`webhook-svc` instead of `webhook`) breaks `http://webhook:8001` DNS resolution inside `gateway` (`Name or service not known`).
  * Missing `app-config` (`REDIS_URL`) means `webhook` cannot push jobs onto Redis for `webhook-worker`.

---

## Phase 8: Kubernetes Infrastructure Code (Part 3: Webhook Worker, Orchestrator, Reviewer & Learner)

In Part 3, we build the **engine room** of the AI Code Reviewer: the background **Celery worker** (`webhook-worker`) and the **3 core HTTP microservices** (`orchestrator`, `reviewer`, `learner`).

```mermaid
flowchart LR
    REDIS["⚡ Redis Queue ('webhook')"] -->|Pulls task| WW["⚙️ webhook-worker<br/>(Deployment ONLY — NO Service/Port)"]
    WW -->|POST http://orchestrator:8002/analyze| ORC["🧠 orchestrator (:8002)<br/>Deployment + ClusterIP Service"]
    ORC -->|POST http://reviewer:8003/post-review| REV["💬 reviewer (:8003)<br/>Deployment + ClusterIP Service"]
    REV -->|Posts Review Comments| GH["🐙 GitHub PR"]
    LRN["📈 learner (:8004)<br/>Deployment + ClusterIP Service"] --> DB[(🗄️ RDS Postgres)]
```

---

### 8.0 The Core Concept: HTTP Services vs. Queue Workers

Before writing a single line of YAML, notice the fundamental difference between a **Web Server** and a **Queue Worker**:

| Question | HTTP Microservice (`orchestrator`, `reviewer`, `learner`) | Background Queue Worker (`webhook-worker`) |
|---|---|---|
| **How does work arrive?** | Someone **pushes** an HTTP request to it (`http://orchestrator:8002`) | Nobody calls it! It **pulls** tasks out of Redis |
| **Does it need a `Service`?** | **Yes**, so other pods can find it by DNS name | **No**, nothing ever connects to it over HTTP |
| **Does it need `containerPort`?** | **Yes** (`8002`, `8003`, `8004`) | **No** |
| **Does it need `readinessProbe`?** | **Yes**, holds traffic until FastAPI boots | **No** (no Service routes HTTP traffic to it) |
| **How does `livenessProbe` work?** | `httpGet` on `/health` | **`exec`** command running `celery inspect ping` inside the container |

> [!TIP]
> **Windows PowerShell UTF-8 Note:**  
> In Windows PowerShell 5, `kubectl ... > file.yaml` can save files in UTF-16 encoding, which Kubernetes rejects. Always pipe to **`| Out-File -Encoding utf8 <filename>.yaml`** when generating files in PowerShell!

---

### 8.1 Webhook Worker (`infra/k8s/webhook-worker.yaml`)
* **File Location:** [`infra/k8s/webhook-worker.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/webhook-worker.yaml)
* **Thinking (4-Question Framework):**
  - **Q1 (Lifecycle):** Runs forever ➔ `Deployment` (`replicas: 2`).
  - **Q2 (Config):** Needs Redis URL & Secrets ➔ `envFrom` (`app-config`, `app-secrets`).
  - **Q3 (Reachability):** Pulls from Redis; nobody calls it ➔ **NO `Service`, NO `ports`!**
  - **Q4 (Health):** Uses an `exec` livenessProbe + resource limits.

#### 1. Generate Skeleton with CLI (PowerShell):
```powershell
kubectl create deployment webhook-worker `
  --image=789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest `
  --replicas=2 `
  --dry-run=client -o yaml -- celery -A worker worker --loglevel=info -Q webhook | Out-File -Encoding utf8 infra/k8s/webhook-worker.yaml
```

#### 2. Complete Reference Manifest (Edit your generated skeleton to add `envFrom`, `resources`, `livenessProbe`):
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: webhook-worker
spec:
  replicas: 2
  selector:
    matchLabels:
      app: webhook-worker
  template:
    metadata:
      labels:
        app: webhook-worker
    spec:
      containers:
        - name: webhook-worker
          image: 789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest
          command: ["celery", "-A", "worker", "worker", "--loglevel=info", "-Q", "webhook"]
          envFrom:
            - configMapRef:
                name: app-config
            - secretRef:
                name: app-secrets
          resources:
            requests:
              cpu: 200m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
          livenessProbe:
            exec:
              command: ["celery", "-A", "worker", "inspect", "ping", "--timeout=10"]
            initialDelaySeconds: 60
            periodSeconds: 120
            timeoutSeconds: 30
            failureThreshold: 3
```

#### 3. Line-by-Line Breakdown & Wiring:
1. **`image: .../webhook:latest` + `command:` Override:** Reuses the `webhook` Docker image! Normally that image runs `uvicorn main:app`. Adding `command:` overrides the Dockerfile's `CMD`, turning the exact same code image into a Celery worker instead of a web server.
2. **`-A worker` and `-Q webhook`:** `-A worker` loads the Celery app from [`services/webhook/worker.py`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/webhook/worker.py). **`-Q webhook`** tells it to consume tasks ONLY from the `webhook` queue (must match `task_routes` in `worker.py`).
3. **`livenessProbe.exec`:** Because a Celery worker has no HTTP `/health` endpoint, Kubernetes runs a shell command (`celery -A worker inspect ping`) inside the container every 120 seconds (after waiting 60s on startup) to verify the worker hasn't frozen.
4. *(Production Note from Handbook Section 14.4)*: Basic `celery inspect ping` pings all workers on the broker. In stricter production setups, use `['sh', '-c', 'celery -A worker inspect ping -d celery@$HOSTNAME --timeout=10']` so each pod checks only itself.

#### 4. If It Breaks:
* **Wrong queue name (`-Q webhooks` typo):** Tasks pile up inside Redis indefinitely, **nothing throws an error**, and the Pod still shows `Running`. Always double-check queue names!
* **Missing `envFrom` (`app-config`):** Worker cannot find `REDIS_URL`, crashes into `CrashLoopBackOff` trying to connect to `localhost:6379`.

---

### 8.2 Orchestrator (`orchestrator.yaml`), Reviewer (`reviewer.yaml`), Learner (`learner.yaml`)

All three services follow **the exact same pattern**! Learn the pattern once; only **Name**, **ECR Image Repo**, and **Port** change per file:

| File to Create | `name` / `app` Label | ECR Repository Image | Port (`containerPort`, `port`, `targetPort`) | ConfigMap URL It Must Match |
|---|---|---|---|---|
| [`infra/k8s/orchestrator.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/orchestrator.yaml) | `orchestrator` | `.../orchestrator:latest` | `8002` | `ORCHESTRATOR_SERVICE_URL` (`http://orchestrator:8002`) |
| [`infra/k8s/reviewer.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/reviewer.yaml) | `reviewer` | `.../reviewer:latest` | `8003` | `REVIEWER_SERVICE_URL` (`http://reviewer:8003`) |
| [`infra/k8s/learner.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/learner.yaml) | `learner` | `.../learner:latest` | `8004` | `LEARNER_SERVICE_URL` (`http://learner:8004`) |

#### 1. Generate Skeletons with CLI (PowerShell):
Run these commands to create the base Deployment + Service skeletons for each of the 3 services:

```powershell
# 1. Orchestrator (Port 8002)
kubectl create deployment orchestrator --image=789438508565.dkr.ecr.us-east-1.amazonaws.com/orchestrator:latest --port=8002 --replicas=2 --dry-run=client -o yaml | Out-File -Encoding utf8 infra/k8s/orchestrator.yaml
kubectl create service clusterip orchestrator --tcp=8002:8002 --dry-run=client -o yaml | Add-Content -Encoding utf8 infra/k8s/orchestrator.yaml

# 2. Reviewer (Port 8003)
kubectl create deployment reviewer --image=789438508565.dkr.ecr.us-east-1.amazonaws.com/reviewer:latest --port=8003 --replicas=2 --dry-run=client -o yaml | Out-File -Encoding utf8 infra/k8s/reviewer.yaml
kubectl create service clusterip reviewer --tcp=8003:8003 --dry-run=client -o yaml | Add-Content -Encoding utf8 infra/k8s/reviewer.yaml

# 3. Learner (Port 8004)
kubectl create deployment learner --image=789438508565.dkr.ecr.us-east-1.amazonaws.com/learner:latest --port=8004 --replicas=2 --dry-run=client -o yaml | Out-File -Encoding utf8 infra/k8s/learner.yaml
kubectl create service clusterip learner --tcp=8004:8004 --dry-run=client -o yaml | Add-Content -Encoding utf8 infra/k8s/learner.yaml
```
*(Remember to put `---` on a blank line between the Deployment and Service inside each file, and remove `status: {}` / `creationTimestamp: null` noise).*

#### 2. Complete Reference Pattern (Example: `orchestrator.yaml`):
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orchestrator
spec:
  replicas: 2
  selector:
    matchLabels:
      app: orchestrator
  template:
    metadata:
      labels:
        app: orchestrator
      annotations:
        prometheus.io/scrape: "true"
        prometheus.io/port: "8002"       # 👈 Change per service (8002, 8003, 8004)
        prometheus.io/path: "/metrics"
    spec:
      containers:
        - name: orchestrator
          image: 789438508565.dkr.ecr.us-east-1.amazonaws.com/orchestrator:latest
          ports:
            - containerPort: 8002        # 👈 Change per service (8002, 8003, 8004)
          envFrom:
            - configMapRef:
                name: app-config
            - secretRef:
                name: app-secrets
          resources:
            requests:
              cpu: 200m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
          livenessProbe:
            httpGet:
              path: /health
              port: 8002                 # 👈 Must match containerPort!
            initialDelaySeconds: 10
            periodSeconds: 30
          readinessProbe:
            httpGet:
              path: /health
              port: 8002                 # 👈 Must match containerPort!
            initialDelaySeconds: 5
            periodSeconds: 10
---
apiVersion: v1
kind: Service
metadata:
  name: orchestrator                   # 👈 Must match hostname in ConfigMap URL!
spec:
  selector:
    app: orchestrator                    # 👈 Must match Pod template.metadata.labels!
  ports:
    - port: 8002                         # 👈 Must match port in ConfigMap URL!
      targetPort: 8002                   # 👈 Must match containerPort!
  type: ClusterIP
```

#### 3. The 4-Layer Wiring Check & What Breaks:
1. **Change `targetPort` without changing the FastAPI port:** The Service forwards packets to a dead port, and callers (`webhook-worker`) immediately fail with `Connection refused`.
2. **Probe port differs from `containerPort`:** Kubernetes hits the wrong port for `/health`, marks the Pod **`0/1 Ready`** (so the Service drops it), and restarts the Pod forever (`CrashLoopBackOff`).
3. **Remove the `ClusterIP` Service:** Pods keep running, but other services calling `http://orchestrator:8002` fail with DNS resolution errors.
4. **Mismatch `selector` vs `template.metadata.labels`:** `kubectl get endpoints orchestrator` shows `<none>`, and all traffic fails.

---

## Phase 9: Kubernetes Infrastructure Code (Part 4: Learner Worker, HPA & LLM Evaluation Job)

In Part 4, we complete the Kubernetes cluster with background pattern learning (`learner-worker`), dynamic auto-scaling (`hpa.yaml`), and batch LLM evaluation (`evaluate-job.yaml`).

```mermaid
flowchart TD
    subgraph Part4["Part 4: Background Learning, Autoscaling & Evaluation"]
        LW["⚙️ learner-worker (Deployment)<br/>Celery Queue: 'learning'"] --> DB[(🗄️ RDS Postgres)]
        HPA["📊 orchestrator-hpa (HPA)<br/>Autoscales orchestrator (2 to 6 pods) at 70% CPU"] -.-> ORC["🧠 orchestrator Pods"]
        EJ["🧪 evaluate (Job / CronJob)<br/>Runs RAGAS evaluation against DB"] --> DB
    end
```

---

### 9.1 Learner Worker (`infra/k8s/learner-worker.yaml`)
* **File Location:** [`infra/k8s/learner-worker.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/learner-worker.yaml)
* **Thinking (4-Question Framework):**
  - **Q1 (Lifecycle):** Runs continuously ➔ `Deployment` (`replicas: 1`).
  - **Q2 (Config):** Needs `DATABASE_URL` and `REDIS_URL` ➔ `envFrom` (`app-config`, `app-secrets`).
  - **Q3 (Traffic):** Consumes tasks from Redis queue `learning`; nobody calls it over HTTP ➔ **NO `Service`, NO `ports`!**
  - **Q4 (Health):** Shell command `exec` probe checking Celery health (`celery -A worker inspect ping`).

#### 1. Generate Skeleton with CLI (PowerShell):
```powershell
kubectl create deployment learner-worker `
  --image=789438508565.dkr.ecr.us-east-1.amazonaws.com/learner:latest `
  --replicas=1 `
  --dry-run=client -o yaml -- celery -A worker worker --loglevel=info -Q learning | Out-File -Encoding utf8 infra/k8s/learner-worker.yaml
```

#### 2. Complete Reference Manifest (`infra/k8s/learner-worker.yaml`):
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: learner-worker
spec:
  replicas: 1
  selector:
    matchLabels:
      app: learner-worker
  template:
    metadata:
      labels:
        app: learner-worker
    spec:
      containers:
        - name: learner-worker
          image: 789438508565.dkr.ecr.us-east-1.amazonaws.com/learner:latest
          command: ["celery", "-A", "worker", "worker", "--loglevel=info", "-Q", "learning"]
          envFrom:
            - configMapRef:
                name: app-config
            - secretRef:
                name: app-secrets
          resources:
            requests:
              cpu: 200m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
          livenessProbe:
            exec:
              command: ["celery", "-A", "worker", "inspect", "ping", "--timeout=10"]
            initialDelaySeconds: 60
            periodSeconds: 120
            timeoutSeconds: 30
            failureThreshold: 3
```

#### 3. Key Wiring & What Breaks:
* **Queue Name Binding (`-Q learning`):** Must match the Celery task queue name routed by the learner service. If mistyped, tasks remain untouched in Redis forever.
* **Why `replicas: 1` instead of `2`?** Pattern learning runs periodically when PR reviews finish; a single worker easily drains the low-frequency learning queue without extra compute cost.

---

### 9.2 Horizontal Pod Autoscaler (`infra/k8s/hpa.yaml`)
* **File Location:** [`infra/k8s/hpa.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/hpa.yaml)
* **Thinking (4-Question Framework):**
  - **Q1 (What to scale):** Scales the `orchestrator` Deployment dynamically as developers push PRs.
  - **Q2 (Scale bounds):** Minimum 2 pods (high availability), maximum 6 pods (budget ceiling).
  - **Q3 (Trigger metric):** Average CPU utilization reaches 70%.

#### 1. Generate Skeleton with CLI (PowerShell):
```powershell
kubectl autoscale deployment orchestrator `
  --min=2 `
  --max=6 `
  --cpu-percent=70 `
  --dry-run=client -o yaml | Out-File -Encoding utf8 infra/k8s/hpa.yaml
```

#### 2. Complete Reference Manifest (`infra/k8s/hpa.yaml`):
```yaml
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: orchestrator-hpa
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: orchestrator
  minReplicas: 2
  maxReplicas: 6
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 70
```

#### 3. Why HPA Needs `resources.requests.cpu`:
* **The Fatal HPA Gotcha:** The HPA calculates percentage as:
  $$\text{Utilization} = \frac{\text{Current CPU Usage}}{\text{spec.containers[].resources.requests.cpu}} \times 100$$
* If `orchestrator.yaml` did **not** define `resources.requests.cpu`, the HPA shows `<unknown>/70%` and **can NEVER autoscale**! Because we defined `requests.cpu: 200m` in `orchestrator.yaml`, HPA triggers when usage passes $0.7 \times 200\text{m} = 140\text{m}$.
* Requires the **Metrics Server** addon to be running inside the EKS cluster (`kubectl top pods`).

---

### 9.3 LLM Evaluation Batch Job (`infra/k8s/evaluate-job.yaml`)
* **File Location:** [`infra/k8s/evaluate-job.yaml`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/k8s/evaluate-job.yaml)
* **Thinking (4-Question Framework):**
  - **Q1 (Lifecycle):** Runs to completion once (batch evaluation) ➔ `Job` (`restartPolicy: Never`, `backoffLimit: 0`).
  - **Q2 (Config):** Needs `DATABASE_URL` and `OPENAI_API_KEY` directly from `app-secrets`.
  - **Q3 (Traffic):** None (batch script).

#### 1. Generate Skeleton with CLI (PowerShell):
```powershell
kubectl create job evaluate `
  --image=IMAGE_PLACEHOLDER `
  --dry-run=client -o yaml | Out-File -Encoding utf8 infra/k8s/evaluate-job.yaml
```

#### 2. Complete Reference Manifest (`infra/k8s/evaluate-job.yaml`):
```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: evaluate
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: evaluate
          image: IMAGE_PLACEHOLDER
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: app-secrets
                  key: DATABASE_URL
            - name: OPENAI_API_KEY
              valueFrom:
                secretKeyRef:
                  name: app-secrets
                  key: OPENAI_API_KEY
```

---

## Code Evolution & Best Practices (Legacy 1.4 vs Modern 2.0)

| Concept | Legacy (Instructor's Starter Code) | Modern Standard (Implemented in our System) | Reason for Modernization |
|---|---|---|---|
| **Declarative Base** | `from sqlalchemy.orm import declarative_base`<br/>`Base = declarative_base()` | `from sqlalchemy.orm import DeclarativeBase`<br/>`class Base(DeclarativeBase): pass` | Official SQLAlchemy 2.0 type-safe class standard. |
| **Model Columns** | `id = Column(UUID(as_uuid=True), primary_key=True)` | `id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)` | Full static typing in IDE, autocompletion, no runtime deprecations. |
| **Session Maker** | `sessionmaker(engine, class_=AsyncSession)` | `async_sessionmaker(bind=engine, expire_on_commit=False)` | Native async session factory in SQLAlchemy 2.0. |
| **Pydantic Config** | `class Config: env_file = ".env"` | `model_config = SettingsConfigDict(env_file=".env")` | Pydantic v2 modern configuration pattern. |
| **LangGraph Entry Point** | `builder.set_conditional_entry_point(fan_out)` | `builder.add_conditional_edges(START, fan_out)` | `set_conditional_entry_point` was deprecated in LangGraph 0.2+. |
| **LangGraph Execution** | Synchronous `.invoke(...)` | Asynchronous `await graph.ainvoke(...)` | Avoids blocking the FastAPI async event loop during multi-agent analysis. |

---

## Comprehensive Q&A Knowledge Bank

### Q1: Why did we use port `5433` instead of the default `5432`?
* **Problem:** Encountered `asyncpg.exceptions.InvalidPasswordError: password authentication failed for user "user"`.
* **Root Cause:** A native Windows service (`postgresql-x64-18`) was already running on the developer machine listening on port `5432`. Windows routed traffic to the native Windows database instead of the Docker container.
* **Resolution:** Mapped Docker container port `5433:5432`. Inside Docker, Postgres runs on standard `5432`. On Windows, development tools connect to `localhost:5433` with zero conflict.

---

### Q2: What is `deploy.txt` doing in each service folder?
* **Purpose:** Dummy redeployment trigger file for GitHub Actions CI/CD.
* **Mechanism:** Pipelines use path filters (`paths: ["services/gateway/**"]`). To force redeployment without changing application code, developers simply update the number inside `deploy.txt` (`echo 2 > services\gateway\deploy.txt`) and push to Git.

---

### Q3: Why didn't we use `add_messages` as the reducer in `graph.py`?
* **`add_messages`** is specifically built for **chatbots** managing conversational turn history (`HumanMessage`, `AIMessage`, `ToolMessage`).
* **Our AI agents return structured data records** (`list[dict]`).
* **`operator.add`** is standard Python list concatenation (`[finding_1] + [finding_2] = [finding_1, finding_2]`), providing high performance without chatbot abstraction overhead.

---

### Q4: What are the types in `GraphState` and why are they used?
```python
class GraphState(TypedDict):
    diff: str
    patterns: list[str]
    findings: Annotated[list[dict], operator.add]
```
1. **`diff: str`**: Complete unified raw Git diff from GitHub API. Read-only input for all agents.
2. **`patterns: list[str]`**: List of learned team patterns from Postgres passed to Style Agent.
3. **`findings: Annotated[list[dict], operator.add]`**: Reducer for parallel execution. Without `operator.add`, whichever agent finishes last would overwrite the state (last-write-wins). With `operator.add`, LangGraph concatenates findings from all 4 agents.

---

### Q5: What is `parse_json_response` doing (with vs. without)?
LLMs frequently wrap JSON in markdown backticks (```` ```json ... ``` ````) or add introductory text.
* **Without `parse_json_response`:** `json.loads(response)` throws `json.decoder.JSONDecodeError` and crashes the service.
* **With `parse_json_response`:** Strips markdown backticks via regex `r"```(?:json)?\s*([\s\S]*?)```"`, safely parses JSON, and returns `[]` on invalid formatting.

---

### Q6: What does OpenAI return, and why is a loop needed for a single agent?
When OpenAI returns `response.choices[0].message.content`, it is a JSON array string containing **all issues found by that agent** in the PR.
* A single agent can discover **multiple bugs** in a single code diff.
* `items` is a `list[dict]`.
* We loop over `items` to stamp each finding with the agent's name (`item["agent"] = agent_name`) before returning.

---

### Q7: What are `Mapped` and `mapped_column`, and why are many fields `Optional[...]`?
* **`Mapped[...]`**: Declares the Python runtime type for IDE autocompletion and static typing.
* **`mapped_column(...)`**: Declares database schema constraints (`primary_key`, `nullable`, `server_default`).
* **Why `Optional[...]`?**:
  In PostgreSQL, `nullable=True` columns can be `NULL`. In Python, `NULL` is `None`. Marking attributes `Mapped[Optional[str]]` correctly indicates that the value could be a string or `None`. For example, high-level architecture findings apply to the whole PR and may not have a specific `file` or `line` number.

---

### Q8: Why use Full Unified Raw Diff (`Accept: application/vnd.github.v3.diff`) instead of REST API `/files`?
1. **Single Request:** One HTTP GET fetches the complete PR changeset across all files (eliminating pagination loops).
2. **Cross-File Context:** The AI can see changes across multiple files simultaneously (e.g. a modified function signature in `models.py` and its caller in `main.py`).
3. **Token Efficiency:** Raw diffs contain only code modifications without bloated JSON metadata (`blob_url`, `contents_url`, `patch`), saving 30–50% in LLM token costs.
4. **No Silent Truncation:** Avoids GitHub's silent omission of `patch` on large files.

---

### Q9: Why `psycopg2` (synchronous) in `evaluate.py` instead of `asyncio` / `asyncpg`?
1. `evaluate.py` is a **batch CLI script / CronJob**, not a concurrent web server. There are no simultaneous requests to juggle.
2. The bottleneck is RAGAS / OpenAI (60–90 seconds), not the 8ms database query.
3. `ragas.evaluate()` is synchronous by default. Writing async DB queries would add event loop complexity with zero performance gain.

---

### Q10: Why didn't the instructor use `with` for database connections in `evaluate.py`?
1. In `psycopg2`, `with conn` manages a **transaction** (`commit`/`rollback`), **not connection closing**. The connection remains open until `.close()` is called.
2. For pedagogical simplicity, manual open-and-close makes the lifecycle visible to students.
3. In production, using `contextlib.closing(psycopg2.connect(...))` ensures safe, automatic closure.

---

### Q11: Should we use Context Precision and Context Recall in this project?
* **No.** Context Precision and Recall evaluate **vector database retrievers** (checking if the search engine retrieved the right document chunks from a large corpus).
* Our code reviewer does not use a vector search retriever—it receives the **exact unified Git diff** directly from the GitHub API.
* Furthermore, Context Recall requires human ground-truth answers, which do not exist for autonomous PR reviews. **Faithfulness** and **Answer Relevancy** are the correct metrics.

---

### Q12: Why `JOIN pull_requests` when only selecting columns from `findings`?
```sql
SELECT f.message, f.file, f.code_snippet
FROM findings f
JOIN pull_requests pr ON pr.id = f.pr_id
ORDER BY f.created_at DESC
LIMIT 50
```
1. **Integrity Filter:** Because `findings.pr_id` is nullable, an `INNER JOIN` filters out test or orphan findings not linked to a real Pull Request.
2. **Future-Proofing:** Provides the join path to easily add filtering conditions like `WHERE pr.status = 'reviewed'` or `WHERE pr.repo_full_name = 'owner/repo'`.

---

### Q13: Does each row in `findings` represent a file?
* **No.** Each row represents a single **finding / bug**.
* A single file can have multiple findings across different lines (e.g. `auth.py:12` error, `auth.py:45` error, `auth.py:80` info).
* Therefore, in `SELECT f.message, f.file`, multiple rows can point to the same file.

---

### Q14: Why run database migrations as a Kubernetes `Job` instead of inside pod startup or application code?
1. **Race Conditions & Table Locking:** If an application Deployment runs 3 or 5 replica pods, having each pod run `alembic upgrade head` on startup causes simultaneous DDL queries. Multiple pods attempting to alter the same PostgreSQL table concurrently leads to table lock contention, deadlocks, or crashed pods.
2. **Deterministic Deployment Order:** In a CI/CD pipeline, the Kubernetes `Job` allows the deployment workflow to wait until `alembic upgrade head` succeeds completely (`kubectl wait --for=condition=complete job/db-migrate`) before deploying new application pods. If a migration fails, the old application pods keep running safely without crashing.
3. **Principle of Least Privilege:** Running migrations in a single dedicated Job means only that specific Job needs DDL permissions (`ALTER TABLE`, `CREATE TABLE`). Application pods only need DML permissions (`SELECT`, `INSERT`, `UPDATE`).

---

### Q15: What is the difference between `stringData` and `data` in a Kubernetes Secret?
* **`data`**: Values must be Base64-encoded strings before writing the YAML manifest (e.g. `dXNlcg==`).
* **`stringData`**: Values can be written as plain, human-readable UTF-8 strings directly in the manifest.
* When you run `kubectl apply -f secret.yaml`, the Kubernetes API server intercepts `stringData`, encodes each value into Base64, and stores it in the `data` field of the live Secret.
* **Why it matters for this project:** The GitHub App RSA Private Key is a 30-line PEM file. Formatting it inside `stringData` with the YAML block scalar `|` avoids Base64 whitespace and newline corruption issues.

---

### Q16: How does Kubernetes CoreDNS resolve internal service URLs like `http://orchestrator:8002`?
1. When a Kubernetes `Service` is created with `name: orchestrator` in a namespace, Kubernetes assigns a virtual ClusterIP to it.
2. The built-in DNS service (**CoreDNS**) creates an internal DNS record mapping `orchestrator` (and `orchestrator.default.svc.cluster.local`) to that virtual ClusterIP.
3. When `webhook` or `gateway` calls `http://orchestrator:8002`, the Linux resolver queries CoreDNS, gets the ClusterIP, and `kube-proxy` load-balances the TCP request evenly across all healthy `orchestrator` pods.

---

### Q17: Why did we reuse the `webhook` container image for `migration-job.yaml` instead of building a separate `alembic` image?
* **Unified Migration Runner Pattern:**
  - Creating a separate Dockerfile just to run `alembic upgrade head` means creating another ECR repository, another CI/CD build step, and maintaining another base image.
  - In our architecture, [`services/webhook/Dockerfile`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/services/webhook/Dockerfile) already copies `db/` into `/db/` (`COPY db/ /db/`) and has `alembic` and `asyncpg` installed in its Python environment.
  - By simply pointing the Kubernetes Job to the `webhook:latest` image and setting `workingDir: /db`, we get an out-of-the-box migration runner without any extra image builds!

---

### Q18: Are there standard templates for all Kubernetes manifests, or how do engineers know how to build them from scratch?
Nobody memorizes 50-line YAML files or types them from a blank text editor. Engineers build Kubernetes manifests using **4 core methods**:

1. **The Universal "DNA" of Every Kubernetes Object (The 4 Top-Level Keys):**
   Every single Kubernetes manifest follows the exact same 4 root keys:
   - `apiVersion`: Defines which API group/version owns this resource (`v1` for core primitives like Pod, Service, ConfigMap, Secret; `apps/v1` for Deployments; `batch/v1` for Jobs; `networking.k8s.io/v1` for Ingress).
   - `kind`: Specifies the resource type (`ConfigMap`, `Secret`, `Job`, `Deployment`, `Service`).
   - `metadata`: Uniquely identifies the object (`name`, `labels`, `annotations`).
   - `spec`: Defines the desired state (replicas, containers, images, ports, environment variables). *(Note: `ConfigMap` and `Secret` use `data` or `stringData` instead of `spec` because they are data stores rather than container runtime specifications).*

2. **The "Secret Weapon": Client-Side Dry Run (`--dry-run=client -o yaml`):**
   `kubectl` has an offline boilerplate generator built directly into the client CLI. You don't even need a running Kubernetes cluster:
   ```bash
   # Generates standard Job template:
   kubectl create job db-migrate --image=myimage --dry-run=client -o yaml > job.yaml

   # Generates standard Deployment template:
   kubectl create deployment gateway --image=myimage --port=8000 --replicas=2 --dry-run=client -o yaml > deployment.yaml

   # Generates standard Service template:
   kubectl create service clusterip gateway --tcp=8000:8000 --dry-run=client -o yaml > service.yaml
   ```
   This generates the 100% syntactically correct official skeleton. From there, you simply add app-specific fields (`envFrom`, `resources`, `probes`).

3. **Official Kubernetes Documentation & Cloud Guides:**
   - [Kubernetes Concepts](https://kubernetes.io/docs/concepts/): Search any resource (e.g. "Kubernetes Job", "Kubernetes ConfigMap") and copy the official minimal template from the documentation.
   - Cloud Provider Guides: For cloud-specific integrations like AWS ALB Ingress, AWS provides standard copy-paste annotation templates in the [AWS Load Balancer Controller Documentation](https://kubernetes-sigs.github.io/aws-load-balancer-controller/).

4. **IDE Snippets & JSON Schema Validation:**
   In modern editors (VS Code, Cursor, Antigravity):
   - Typing snippets like `k-deploy` only works if the 3rd-party "Kubernetes Snippets" extension is installed and the language mode is set to YAML.
   - The `--dry-run=client` CLI generator remains the universal, extension-free standard.

---

### Q19: Does Kubernetes require specific file names or folder structures?
* **No.** Kubernetes has **zero** file naming requirements.
* You can name a file `configmap.yaml`, `infra-setup.yml`, or `potato.yaml`. 
* When you run `kubectl apply -f <file>`, Kubernetes ignores the file name and looks solely at the internal YAML fields: `kind:` (e.g. `Deployment`) and `metadata.name:` (e.g. `gateway`).
* Objects are stored in the cluster etcd database by `/<kind>/<namespace>/<name>`, never by filename.
* Descriptive filenames like `gateway.yaml` and `secret.yaml` are purely a best practice for human developers and Git maintenance.

---

### Q20: Why didn't typing `k-deploy` or `k-service` work in my editor?
1. **Missing Snippet Extension:** Default VS Code / Cursor installations do not have Kubernetes snippets out of the box. They require installing a community extension like **"Kubernetes Snippets"** (by Juan Blanco) or **"Kubernetes Tools"** (by Microsoft).
2. **File Language Detection:** If the editor detects the newly created file as "Plain Text" instead of "YAML", snippets will not trigger.
3. **The Professional Solution:** Use `kubectl create <resource> ... --dry-run=client -o yaml > file.yaml`. It is 100% reliable, works across all operating systems without any IDE plugins, and guarantees the YAML matches the exact version of your Kubernetes client!

---

### Q21: How do pods communicate if Pod IP addresses are temporary and change constantly?
* Every time a Pod restarts, crashes, or scales up, Kubernetes assigns it a new random private IP address (e.g. `10.244.1.42`).
* If microservices attempted to connect directly to Pod IPs, the network would break every time a pod restarted.
* **The Solution: Kubernetes Services.**
  - A `Service` receives a permanent, unchanging virtual IP (**ClusterIP**) and a permanent DNS name (e.g. `http://orchestrator:8002`).
  - Kubernetes CoreDNS maps `orchestrator` to that ClusterIP.
  - When traffic hits the ClusterIP, `kube-proxy` distributes the packets across whatever Pod IPs are currently healthy. Microservices never need to track Pod IP changes!

---

### Q22: How was `.agents/skills/gravitas` installed, and how do I reinstall it for another project?
* **Origin Repository:** `udaysharmadev/Gravitas` (verified from [`skills-lock.json`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/skills-lock.json))
* **Package Manager:** Installed via the Agent Skills CLI (`skills.sh`).

#### Method 1: The One-Line Official Skills CLI (Recommended)
Open a terminal in the root of your new project and run:
```bash
npx skills add udaysharmadev/Gravitas --all
```
*(This automatically creates `.agents/skills/gravitas/` and registers `skills-lock.json`).*

#### Method 2: Git Clone (No Node.js / npm required)
If you are on a machine without Node.js, clone the repository directly and copy the skill folder:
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

#### Method 3: Direct Local Copy (Instant, 0 Network Traffic)
If you are starting another project on this same computer, you can copy the existing installed directory directly:
```powershell
Copy-Item -Recurse -Force c:\Users\DELL\Desktop\git_hub_code_reviewer\.agents <path-to-new-project>\
Copy-Item -Force c:\Users\DELL\Desktop\git_hub_code_reviewer\skills-lock.json <path-to-new-project>\
```

---

### Q23: Why did we create our own Webhook service instead of using only GitHub Webhooks?
1. **Webhook Push vs. Polling:** Webhook services are used for real-time, event-driven communication between applications. Instead of our servers constantly polling GitHub asking *"has anything changed?"* (wasteful polling), GitHub's webhook automatically pushes an HTTP POST payload to our server the moment a PR is opened or updated.
2. **GitHub is Only the Sender (You Need a Receiver):** GitHub does not host or run your AI reviewer. GitHub's webhook only emits the event—your own `webhook` service must exist to **receive, validate, deduplicate, and enqueue** that event!
3. **Why Split Gateway + Webhook + Webhook-Worker?**
   - **Gateway (:8000)** checks HMAC signatures so attackers can't fake PR reviews.
   - **Webhook (:8001)** answers GitHub in `< 200ms` (GitHub forces a **10-second timeout**, while LLM reviews take 30–60s) by storing the PR state in Postgres and queuing a Celery task in Redis.
   - **Webhook-Worker** pulls the task asynchronously from Redis and invokes the heavy Orchestrator AI graph without blocking GitHub.

---

### Q24: Why is `GATEWAY_SERVICE_URL` NOT inside `configmap.yaml`?
* Nothing inside the Kubernetes cluster ever calls `gateway`.
* `gateway` is the **public front door** (traffic flows *outward-to-inward*: `GitHub -> AWS ALB Ingress -> Gateway -> Webhook -> Orchestrator -> Reviewer`).
* Because internal microservices (`webhook`, `orchestrator`, `reviewer`, `learner`) never call back up to `gateway`, none of them need a `GATEWAY_SERVICE_URL` environment variable.

---

### Q25: Why does `COPY db/ /db/` mention `db` twice, and what do the parts of the ECR `--image` URI mean?
1. **`COPY db/ /db/` (`<source> <destination>`):**
   - The first **`db/`** (no leading slash) is the **source folder on your laptop / Git repository** (`git_hub_code_reviewer/db/`).
   - The second **`/db/`** (with leading slash `/`) is the **destination path inside the Docker container's Linux root directory** (`/db/`).
   - So `COPY db/ /db/` copies your repository's database folder into `/db/` inside the container image, enabling `migration-job.yaml` to set `workingDir: /db`.
2. **AWS ECR `--image` URI Anatomy (`789438508565.dkr.ecr.us-east-1.amazonaws.com/webhook:latest`):**
   - **`789438508565`**: Your specific 12-digit **AWS Account ID**.
   - **`.dkr.ecr.us-east-1.amazonaws.com`**: The **AWS Elastic Container Registry (ECR)** server in North Virginia (`us-east-1`).
   - **`/webhook`**: The **repository name** where your `webhook` container image was pushed.
   - **`:latest`**: The **version tag** (best practice in production: replace with a fixed Git commit SHA tag).

---

### Q26: What is the difference between `livenessProbe` and `readinessProbe`?
* **`readinessProbe` ("Are you ready to take traffic yet?"):**
  - Checks every few seconds (`periodSeconds: 10`) after `initialDelaySeconds: 5`.
  - If it fails, Kubernetes **keeps the Pod running** (so it can finish booting or recovering), but **removes the Pod's IP from the Service** so zero user requests are sent to it until it passes again.
* **`livenessProbe` ("Are you deadlocked or frozen?"):**
  - Checks less frequently (`periodSeconds: 30`) after `initialDelaySeconds: 10`.
  - If it fails repeatedly, Kubernetes assumes the application has crashed internally or hung in an infinite loop, and **kills & restarts the container**.

---

### Q27: What is the difference between `ClusterIP`, `LoadBalancer`, and `Ingress` (AWS ALB)?
1. **`ClusterIP` (Internal Only):** Gives Pods a permanent private IP and DNS name (`http://webhook:8001`) reachable **only inside** the Kubernetes cluster. Nothing on the public internet can touch it.
2. **`LoadBalancer` (Dedicated Layer-4 Network LB):** Asks AWS to spin up a dedicated Load Balancer pointing directly to one single Service (`gateway-lb`). If you had 5 public services, you would pay for 5 separate AWS Load Balancers.
3. **`Ingress` (Layer-7 Smart HTTP Router / AWS ALB):** Connects to the **AWS Load Balancer Controller** to create ONE smart Application Load Balancer that inspects HTTP URLs, paths (`/webhook`, `/api`), TLS certificates, and health checks—routing traffic cleanly to internal `ClusterIP` services. In production, prefer `Ingress` over multiple `LoadBalancer` services.

---

### Q28: Who builds and hosts the webhook endpoint, and why is it called a "GitHub Webhook"?
* **You build and host the webhook endpoint:** You create an HTTP route on your server/cluster (e.g., `https://api.yourdomain.com/webhook` or `http://gateway:8000`). It sits waiting ready to catch incoming HTTP POST requests.
* **Roles Breakdown:**
  - **Your Server (Receiver):** Runs the webhook receiver app, listens on a port, and processes incoming event payloads.
  - **GitHub (Client / Sender):** GitHub does **not** host the webhook. GitHub simply stores your URL in its repository settings and runs an automated script that issues an outbound HTTP POST request to your URL whenever an event occurs (e.g. PR opened, commits pushed).
* **Why People Call It a "GitHub Webhook":**
  - It is named after the **data source triggering the event**, even though the actual webhook URL lives on your server.
  - The exact same pattern applies to Stripe webhooks, Shopify webhooks, or Slack webhooks. The 3rd-party provider is the sender; your application is the receiver.

---

### Q29: Does using an Ingress with the AWS Load Balancer Controller create two load balancers?
* **No, it creates only ONE actual load balancer in AWS:** The AWS Application Load Balancer (ALB).
* Confusion arises because the word "Controller" is in the name. In reality, each component has a distinct role:
  1. **Ingress (The Blueprint):** A standard Kubernetes YAML file defining routing rules (e.g., send `/` to service `gateway:8000`). It handles zero network traffic on its own.
  2. **AWS Load Balancer Controller (The In-Cluster Worker):** A software pod running inside your EKS cluster. It watches for Ingress resources and calls the AWS API to provision and update the real ALB.
  3. **AWS Application Load Balancer (The Actual Infrastructure):** The physical/virtual Layer-7 AWS component sitting outside your cluster with a public DNS name that distributes internet traffic directly to Pod IPs.
* **Traffic Flow:**
  $$\text{Internet User} \longrightarrow \text{AWS ALB (Single Load Balancer)} \longrightarrow \text{EKS Pods}$$
* **Ingress Sharing:** By default, each Ingress file creates 1 ALB. You can group multiple Ingress manifests to share a single AWS ALB using the annotation:
  `alb.ingress.kubernetes.io/group.name: "shared-alb"`

---

### Q30: What does "Public entrance", "Accepts internet HTTP/HTTPS traffic", and "Forwards / to internal Service gateway on port 8000" mean?
This describes the front door of your Kubernetes application:
1. **"Public entrance":** Refers to the AWS Application Load Balancer provisioned by `ingress.yaml`. Unlike internal microservices that have private VPC IPs, this has a public IP and public DNS URL accessible from anywhere on the internet.
2. **"Accepts internet HTTP/HTTPS traffic":** Listens on port 80 (HTTP) and port 443 (HTTPS) from external clients. In production, the ALB terminates TLS (decrypts HTTPS traffic using an AWS ACM certificate) before forwarding requests into the private cluster.
3. **"Forwards / to internal Service gateway on port 8000":**
   - **Path Routing (`/`):** Matches the root path and acts as a prefix catch-all for all incoming URLs.
   - **Internal Destination (`gateway`):** Forwards the request across the private VPC network to the Kubernetes `ClusterIP` Service named `gateway`.
   - **Port Translation (`8000`):** Even though clients connect on port 80 or 443, the ALB forwards the request to port 8000 where your FastAPI application is listening.

---

### Q31: Why did `gateway.yaml` have both a ClusterIP and a LoadBalancer Service (`gateway-lb`), and why does that cause "Two Bills"?
* In `infra/k8s/gateway.yaml`, three objects are combined:
  1. **`Deployment` (`gateway`):** Manages the 2 replica FastAPI pods.
  2. **`Service` (`gateway`, `ClusterIP`):** The internal cluster address (`gateway:8000`) that `ingress.yaml` routes traffic to.
  3. **`Service` (`gateway-lb`, `LoadBalancer`):** Direct AWS Load Balancer exposing port 80 to port 8000.
* **The "Two Bills" Warning:**
  - `ingress.yaml` tells the AWS Load Balancer Controller to create 1 AWS Application Load Balancer (ALB).
  - `gateway-lb` tells AWS to create 1 separate AWS Network Load Balancer (NLB) or Classic Load Balancer.
  - Deploying both at the same time creates **two separate AWS load balancers** for the same application, doubling AWS load balancer costs!
  - **Rule of Thumb:** Use `gateway-lb` only for quick initial connectivity testing before the ALB controller is configured; delete `gateway-lb` in production so you pay for only one ALB.

---

### Q32: What is the difference between an AWS Internet Gateway and the `gateway` microservice?
* **AWS Internet Gateway (VPC Networking Component):**
  - Sits at the outer perimeter of your AWS Virtual Private Cloud (VPC).
  - A managed AWS routing component that enables communication between resources in your VPC and the internet.
* **`gateway` (FastAPI Microservice & Kubernetes Service):**
  - Custom Python code (`services/gateway/main.py`) running inside Kubernetes Pods.
  - Acts as an application security gateway: receives GitHub webhooks, verifies the `X-Hub-Signature-256` HMAC signature, and forwards verified events to `webhook:8001`.
* **Complete Traffic Journey:**
  $$\text{GitHub} \longrightarrow \text{AWS Internet Gateway (VPC Edge)} \longrightarrow \text{AWS ALB} \longrightarrow \text{Service gateway (ClusterIP)} \longrightarrow \text{FastAPI Pods}$$

---

### Q33: What is the 7-Concept "Shipping Harbor" Mental Model of Kubernetes?
* **1. Cluster = The Entire Shipping Harbor:** All pooled physical/virtual servers, networking fabric, and storage in the facility.
* **2. Node = Cargo Ship:** A single virtual server (e.g. AWS EC2 instance). Nodes provide CPU cores and RAM to host workloads.
* **3. Pod = Container Box:** The smallest deployable unit wrapping your Docker container. Each Pod receives its own private IP address.
* **4. Deployment = Harbor Master:** Controller that enforces desired state (e.g. "always keep 2 copies running"). If a pod crashes, it replaces it instantly.
* **5. Service = Radio Call Sign (ClusterIP):** Because pods die and restart with new random IPs, a Service provides a stable, permanent internal DNS name (`http://gateway:8000`) and load-balances across healthy pods.
* **6. Ingress = Customs Gate:** Connects private internal services to external internet load balancers (AWS ALB) so outside traffic can enter.
* **7. Job = One-Time Crane Operation:** Runs a batch task to completion (`alembic upgrade head`) and terminates gracefully.

---

### Q34: What do `ingressClassName: alb`, `path: /`, and `pathType: Prefix` mean?
* **`ingressClassName: alb` (Hiring the Right Provider):** A cluster can have multiple Ingress controllers (e.g. NGINX, Traefik, ALB). Specifying `alb` tells Kubernetes: *"Only let the AWS Load Balancer Controller manage this routing rule."*
* **`path: /` (The Front Door):** Specifies the root path matching the base domain (`https://api.yourdomain.com/`).
* **`pathType: Prefix` (Catch-All Matching):** Instructs the load balancer to route every URL starting with `/` to the target service (matches `/`, `/webhook`, `/health`, etc.).

---

### Q35: What does `kubectl create ingress` generate vs. what MUST be added for AWS ALB?
* Running `kubectl create ingress gateway-ingress --class=alb --rule='/*=gateway:8000' --dry-run=client -o yaml` generates a clean base specification, but lacks AWS-specific annotations.
* **Mandatory Annotations for AWS ALB:**
  - `alb.ingress.kubernetes.io/scheme: internet-facing`: Required to create a public ALB (defaults to private VPC internal).
  - `alb.ingress.kubernetes.io/target-type: ip`: Required for EKS to route directly to Pod IPs.
  - `alb.ingress.kubernetes.io/healthcheck-path: /health`: Tells ALB Target Groups to ping `/health` instead of `/`.
* **Testing (Plan A) vs Production (Plan B):**
  - **Plan A (HTTP Testing):** `listen-ports: '[{"HTTP": 80}]'`
  - **Plan B (Production HTTPS):** `listen-ports: '[{"HTTP": 80}, {"HTTPS": 443}]'`, plus ACM certificate ARN and `ssl-redirect: "443"`.
* **PowerShell One-Liner Generator with Annotations:**
  ```powershell
  kubectl create ingress gateway-ingress `
    --class=alb `
    --rule='/*=gateway:8000' `
    --dry-run=client -o yaml | `
  kubectl annotate --local -f - `
    alb.ingress.kubernetes.io/scheme=internet-facing `
    alb.ingress.kubernetes.io/target-type=ip `
    alb.ingress.kubernetes.io/healthcheck-path=/health `
    alb.ingress.kubernetes.io/listen-ports='[{"HTTP": 80}]' `
    -o yaml | Out-File -Encoding utf8 infra/k8s/ingress.yaml
  ```

---

### Q36: How do cloud providers differ in Kubernetes manifests, and how do you prompt AI for exact manifests?
* **Cloud Provider Differences:**
  - **AWS (EKS):** Uses AWS Load Balancer Controller with `alb.ingress.kubernetes.io/*` annotations.
  - **Google Cloud (GKE):** Uses Google Cloud HTTP(S) Load Balancer with `kubernetes.io/ingress.class: "gce"` and `cloud.google.com/backend-config`.
  - **Azure (AKS):** Uses Application Gateway Ingress Controller (AGIC) with `appgw.ingress.kubernetes.io/*` annotations.
  - **On-Prem / Minikube:** Uses NGINX Ingress Controller with `ingressClassName: nginx`.
* **How to Prompt an AI to Generate 100% Accurate Kubernetes YAML:**
  > *"Generate Kubernetes manifests for [AppName] running on [AWS EKS / GKE / AKS]. Use `kubectl` CLI generator commands with `--dry-run=client -o yaml` for Windows PowerShell (`Out-File -Encoding utf8`). Include resource requests/limits, liveness/readiness probes on `/health`, ConfigMap/Secret `envFrom` references, and cloud-specific Ingress annotations for [AWS ALB / NGINX]."*
* **Which Files Support Direct CLI Boilerplate:**
  - `Deployment`: `kubectl create deployment <name> --image=... --port=... --replicas=... --dry-run=client -o yaml`
  - `Service`: `kubectl create service clusterip <name> --tcp=... --dry-run=client -o yaml`
  - `Job`: `kubectl create job <name> --image=... --dry-run=client -o yaml`
  - `Autoscaler`: `kubectl autoscale deployment <name> --min=... --max=... --cpu-percent=... --dry-run=client -o yaml`
  - `Ingress`: `kubectl create ingress <name> --class=... --rule=... --dry-run=client -o yaml` (requires manual annotations).

---

### Q37: How does `--tcp=8000:8000` work, and why do we need BOTH a label (`app: gateway`) AND a port (`8000`)?
* **Syntax:** `--tcp=<Service-Port>:<Target-Port>`
  - First `8000` (`port`): The virtual port the Service exposes inside the Kubernetes cluster.
  - Second `8000` (`targetPort`): The port the containerized application (Uvicorn/FastAPI) is listening on.
* **The Apartment Building Analogy:**
  - **Label (`app: gateway`) = Apartment Number on the Mailbox:** Tells the Service *WHICH* pods to deliver packets to, ignoring all other pods.
  - **Port (`8000`) = Door Number on that Apartment:** Tells the packet *WHICH DOOR* to knock on once inside that specific pod.
* **Port Decoupling Advantage:**
  - You can write `--tcp=80:8000`. Callers talk to the service on standard HTTP port `80`, while the Service silently forwards traffic to port `8000` inside your container without changing any Python code.

---

### Q38: Did we actually use a VPC, and what is the difference between our Staging VPC setup and an Enterprise 3-Tier VPC?
* **Local vs. Cloud:**
  - **Local development (Docker Compose):** No AWS VPC is used—everything runs on `localhost` via Docker's bridge network.
  - **AWS Cloud (`infra/terraform/main.tf`):** A VPC (`10.0.0.0/16`) **is** created and mandatory; EKS, RDS, and ElastiCache cannot exist without one.
* **What We Actually Used (Cost-Optimized Staging Setup in `infra/terraform/main.tf`):**
  - Only `public_subnets` (`10.0.1.0/24`, `10.0.2.0/24`) are defined; there is no `private_subnets` block.
  - `enable_nat_gateway = false` (saves ~\$35–\$70/month in AWS NAT Gateway fees).
  - EKS nodes, RDS PostgreSQL, and ElastiCache Redis all attach to `module.vpc.public_subnets`.
  - **How the database stays protected without private subnets:**
    1. `publicly_accessible = false` on RDS (no public internet IP is assigned).
    2. Security Groups (`aws_security_group.rds` on port `5432` and `aws_security_group.elasticache` on port `6379`) accept traffic **strictly** from VPC CIDR `10.0.0.0/16`.
* **How Enterprises Do It (Enterprise 3-Tier Production Setup):**
  - **Tier 1 (Public Subnets):** Hosts *only* the AWS ALB and Internet Gateway.
  - **Tier 2 (Private App Subnets):** Hosts EKS worker nodes (no public IPs; outbound internet goes through NAT Gateways).
  - **Tier 3 (Isolated Database Subnets):** Hosts RDS & Redis with zero route to the internet (strict compliance / defense-in-depth).

---

### Q39: Does `force_delete = true` on ECR auto-delete images when Kubernetes pulls them, and can Kubernetes still scale up if an ECR image is deleted?
* **No — `force_delete = true` NEVER deletes images during normal operation.**
  - Pulling an image in Kubernetes only downloads a copy onto the worker node; the original image remains safely in ECR.
  - `force_delete = true` **only** activates when you explicitly run `terraform destroy` to shut down the entire AWS stack (stopping ~\$100–\$150/month in cloud charges). Without it, AWS blocks deletion with `RepositoryNotEmptyException` until you manually empty all 6 ECR repos in the AWS Console.
* **Why You Must NEVER Delete ECR Images While the Cluster Is Running:**
  1. **The `:latest` Tag Rule (`imagePullPolicy: Always`):** Our manifests use `:latest` (e.g., `orchestrator:latest`), which makes Kubernetes default to `imagePullPolicy: Always`. On every pod restart or HPA scale-up, Kubernetes contacts ECR first—if the image is missing, new pods fail with **`ImagePullBackOff`**.
  2. **Local Caches Are Node-Specific:** A pulled image copy only exists on the specific EC2 worker node that pulled it. If a new EC2 node joins or replaces a crashed node, its disk is empty and it *must* pull from ECR—if missing, it fails with **`ImagePullBackOff`**.

---

### Q40: Which inter-service communication patterns are we using (API Calls vs. Message Brokers vs. Service Mesh)?
* **Summary:** Our project uses a **Hybrid of #1 (Synchronous API Calls) and #2 (Asynchronous Message Broker)**. We deliberately **do NOT use #3 (Service Mesh)**.
* **1. Synchronous API Calls (HTTP REST via FastAPI & `httpx`):**
  - Used when an immediate request/response cycle or low-latency handoff is needed:
    - `GitHub` ➔ `gateway` (:8000) via HTTP POST.
    - `gateway` ➔ `webhook` (:8001) via HTTP POST (`f"{WEBHOOK_SERVICE_URL}/webhook"`).
    - `webhook-worker` ➔ `orchestrator` (:8002) via HTTP POST (`f"{ORCHESTRATOR_SERVICE_URL}/analyze"`).
    - `orchestrator` ➔ `reviewer` (:8003) via HTTP POST (`f"{REVIEWER_SERVICE_URL}/post-review"`).
    - `reviewer` ➔ `GitHub REST API` via HTTPS POST to post comments.
* **2. Asynchronous Message Broker (Redis + Celery):**
  - Used to decouple heavy, long-running background tasks and prevent timeout failures:
    - `webhook` pushes the PR analysis task to **Redis** (queue: `webhook`) in `< 5ms` so it can reply `200 OK` to GitHub before GitHub's strict 10-second timeout.
    - `webhook-worker` (Celery) asynchronously pulls the task from Redis and starts the 30–60 second LangGraph AI graph.
    - `learner-worker` pulls style extraction tasks from Redis queue `learning`.
* **3. Service Mesh (Istio / Linkerd): NOT USED.**
  - Why? A Service Mesh injects sidecar Envoy proxy containers into every pod to handle mTLS encryption, complex canary traffic splitting, and circuit breaking. For a 5-service application, it adds massive configuration complexity, extra latency, and unnecessary RAM/CPU costs. Native Kubernetes `ClusterIP` Services + CoreDNS are completely sufficient.

---

## Phase 10: Terraform Infrastructure Code (AWS Cloud Foundation)

Before running any Kubernetes workloads in the cloud, you must provision the underlying cloud infrastructure (networking, managed databases, cache, and container registries). Terraform is our **Infrastructure as Code (IaC)** tool that automates this entire foundation.

```mermaid
flowchart TD
    subgraph TF["Terraform Cloud Foundation (infra/terraform/)"]
        VPC["🌐 AWS VPC (10.0.0.0/16)<br/>Public Subnets & Internet Gateway"]
        EKS["☸️ AWS EKS Cluster v1.32<br/>Node Group: 3x t3.small"]
        RDS["🗄️ AWS RDS PostgreSQL 15<br/>db.t3.micro (codereviewer)"]
        REDIS["⚡ AWS ElastiCache Redis 7.0<br/>cache.t3.micro"]
        ECR["📦 AWS ECR Repositories<br/>gateway, webhook, orchestrator, reviewer, learner, evaluate"]
        IAM["🔐 IAM Policies & Roles<br/>AWS Load Balancer Controller Policy"]
        S3["🪣 AWS S3 Bucket<br/>ai-code-reviewer-reports-<AWS_ACCOUNT_ID>"]
        
        VPC --> EKS
        VPC --> RDS
        VPC --> REDIS
        EKS --> IAM
    end
    
    subgraph K8S["Kubernetes Workloads (infra/k8s/)"]
        APPS["Pods, Deployments & Services<br/>Consume RDS, Redis & ECR from Terraform"]
    end
    
    TF -->|Outputs Endpoints & URLs| K8S
```

---

### 10.1 The Developer Mindset: How to Think About Terraform

1. **Why Terraform Before Kubernetes?**
   - Kubernetes manifests (`Deployment`, `Service`, `Ingress`) only declare *workload intent* inside a cluster. They cannot create physical AWS networks, provision an EKS cluster, or spin up a managed PostgreSQL database.
   - Terraform is the **construction crew** pouring the concrete foundation and installing plumbing (VPC, EKS, RDS, Redis, ECR).
   - Kubernetes is the **interior decorator** placing furniture and workers inside the building (Pods, Services, Ingress).
2. **The 4-Tier Infrastructure Stack:**
   - **Tier 1 (Networking):** AWS VPC, CIDR `10.0.0.0/16`, Subnets (`10.0.1.0/24`, `10.0.2.0/24`), Route Tables, Internet Gateway.
   - **Tier 2 (Managed Data & Storage):** RDS PostgreSQL (`5432`), ElastiCache Redis (`6379`), S3 Bucket for PR reports, and Security Groups restricting access to VPC traffic.
   - **Tier 3 (Compute & Container Registry):** EKS Managed Kubernetes (`v1.32`), EC2 Node Groups (`3x t3.small`, AWS Free Plan eligible), 6 AWS ECR Private Repositories.
   - **Tier 4 (Security & Permissions):** IAM Policy for AWS Load Balancer Controller (`lbc`), EKS Access Entries for CI/CD GitHub Actions.

---

### 10.2 What Files to Build First & Why

A clean Terraform project is structured in 3 distinct files:

| Order | File | Purpose | Why This Order? |
|---|---|---|---|
| **1st** | [`infra/terraform/variables.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/variables.tf) | Configurable Inputs | Define parameters (`region`, `cluster_name`, `db_password`, `environment`) first so your resources never have hardcoded values. |
| **2nd** | [`infra/terraform/main.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf) | Cloud Resources | The core engine declaring the VPC, EKS cluster, databases, security groups, IAM roles, and ECR repositories. |
| **3rd** | [`infra/terraform/outputs.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/outputs.tf) | Dynamic Exported Endpoints | Exposes the created EKS endpoint, RDS host, Redis endpoint, and ECR URLs needed by Kubernetes `configmap.yaml` and `secret.yaml`. |

---

### 10.3 How to Prompt an AI to Generate Clean Terraform Code

When prompting an AI to generate Terraform code for modern cloud architectures, follow this structured prompt pattern:

> *"Write clean, modular Terraform code for AWS in 3 files (`variables.tf`, `main.tf`, `outputs.tf`).*
> * *Use AWS provider `~> 5.0` with configurable `region`, `cluster_name`, and sensitive `db_password`.*
> * *Use official terraform-aws-modules for VPC (`~> 5.0`) with CIDR `10.0.0.0/16`, 2 AZs, public subnets tagged for EKS (`kubernetes.io/role/elb = 1`).*
> * *Use terraform-aws-modules for EKS (`~> 20.0`) with Kubernetes 1.32, public endpoint access, `t3.small` managed node group (min 2, max 5, desired 3 — AWS Free Plan eligible).*
> * *Include RDS PostgreSQL 15 (`db.t3.micro`) and ElastiCache Redis 7 (`cache.t3.micro`) with security groups locked to VPC CIDR.*
> * *Include an IAM policy for AWS Load Balancer Controller attached to the node group role.*
> * *Include 6 ECR repositories (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`, `evaluate`) with `force_delete = true`.*
> * *Export cluster endpoint, RDS endpoint, Redis endpoint, and ECR URLs in `outputs.tf`."*

---

### 10.4 File-by-File Reference Manifests

#### 1. [`infra/terraform/variables.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/variables.tf)
```hcl
variable "region" {
  description = "AWS region"
  type        = string
  default     = "us-east-1"
}

variable "cluster_name" {
  description = "EKS cluster name"
  type        = string
}

variable "db_password" {
  description = "RDS master password"
  type        = string
  sensitive   = true
}

variable "environment" {
  description = "Deployment environment"
  type        = string
  default     = "staging"
}
```

#### 2. [`infra/terraform/outputs.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/outputs.tf)
```hcl
output "eks_cluster_endpoint" {
  description = "EKS cluster endpoint"
  value       = module.eks.cluster_endpoint
}

output "rds_endpoint" {
  description = "RDS instance endpoint"
  value       = aws_db_instance.postgres.endpoint
}

output "redis_endpoint" {
  description = "ElastiCache Redis endpoint"
  value       = "${aws_elasticache_cluster.redis.cache_nodes[0].address}:${aws_elasticache_cluster.redis.cache_nodes[0].port}"
}

output "ecr_gateway_url" {
  description = "ECR repository URL for gateway"
  value       = aws_ecr_repository.gateway.repository_url
}

output "ecr_webhook_url" {
  description = "ECR repository URL for webhook"
  value       = aws_ecr_repository.webhook.repository_url
}

output "ecr_orchestrator_url" {
  description = "ECR repository URL for orchestrator"
  value       = aws_ecr_repository.orchestrator.repository_url
}

output "ecr_reviewer_url" {
  description = "ECR repository URL for reviewer"
  value       = aws_ecr_repository.reviewer.repository_url
}

output "ecr_learner_url" {
  description = "ECR repository URL for learner"
  value       = aws_ecr_repository.learner.repository_url
}
```

#### 3. [`infra/terraform/main.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf)
```hcl
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.region
}

data "aws_caller_identity" "current" {}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.0"

  name = "${var.cluster_name}-vpc"
  cidr = "10.0.0.0/16"

  azs            = ["${var.region}a", "${var.region}b"]
  public_subnets = ["10.0.1.0/24", "10.0.2.0/24"]

  enable_nat_gateway      = false
  enable_dns_hostnames    = true
  enable_dns_support      = true
  map_public_ip_on_launch = true

  manage_default_security_group  = true
  default_security_group_ingress = []
  default_security_group_egress  = []

  public_subnet_tags = {
    "kubernetes.io/cluster/${var.cluster_name}" = "shared"
    "kubernetes.io/role/elb"                    = "1"
  }

  tags = {
    Environment = var.environment
  }
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 20.0"

  cluster_name    = var.cluster_name
  cluster_version = "1.32"

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.public_subnets

  cluster_endpoint_public_access = true

  enable_cluster_creator_admin_permissions = true

  access_entries = {
    github-actions = {
      principal_arn = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/github-actions-ai-reviewer"
      policy_associations = {
        admin = {
          policy_arn   = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = {
            type = "cluster"
          }
        }
      }
    }
  }

  node_security_group_additional_rules = {
    ingress_nlb_grafana = {
      description = "Allow NLB to reach Grafana pod"
      protocol    = "tcp"
      from_port   = 3000
      to_port     = 3000
      type        = "ingress"
      cidr_blocks = ["0.0.0.0/0"]
    }
    ingress_nlb_http = {
      description = "Allow NLB health checks and HTTP traffic"
      protocol    = "tcp"
      from_port   = 80
      to_port     = 80
      type        = "ingress"
      cidr_blocks = ["0.0.0.0/0"]
    }
  }

  eks_managed_node_groups = {
    default = {
      instance_types = ["t3.small"]

      min_size     = 2
      max_size     = 5
      desired_size = 3
    }
  }

  tags = {
    Environment = var.environment
  }
}

resource "aws_security_group" "rds" {
  name        = "${var.cluster_name}-rds-sg"
  description = "Allow PostgreSQL access from within VPC"
  vpc_id      = module.vpc.vpc_id

  lifecycle {
    create_before_destroy = true
  }

  ingress {
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = ["10.0.0.0/16"]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Environment = var.environment
  }
}

resource "aws_security_group" "elasticache" {
  name        = "${var.cluster_name}-redis-sg"
  description = "Allow Redis access from within VPC"
  vpc_id      = module.vpc.vpc_id

  lifecycle {
    create_before_destroy = true
  }

  ingress {
    from_port   = 6379
    to_port     = 6379
    protocol    = "tcp"
    cidr_blocks = ["10.0.0.0/16"]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Environment = var.environment
  }
}

resource "aws_db_subnet_group" "main" {
  name       = "${var.cluster_name}-db-subnet"
  subnet_ids = module.vpc.public_subnets
}

resource "aws_db_instance" "postgres" {
  identifier          = "${var.cluster_name}-postgres"
  engine              = "postgres"
  engine_version      = "15"
  instance_class      = "db.t3.micro"
  allocated_storage   = 20
  db_name             = "codereviewer"
  username            = "dbadmin"
  password            = var.db_password
  multi_az            = false
  publicly_accessible = false
  skip_final_snapshot = true

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.rds.id]

  tags = {
    Environment = var.environment
  }
}

resource "aws_elasticache_subnet_group" "main" {
  name       = "${var.cluster_name}-cache-subnet"
  subnet_ids = module.vpc.public_subnets
}

resource "aws_elasticache_cluster" "redis" {
  cluster_id           = "${var.cluster_name}-redis"
  engine               = "redis"
  engine_version       = "7.0"
  node_type            = "cache.t3.micro"
  num_cache_nodes      = 1
  parameter_group_name = "default.redis7"

  subnet_group_name  = aws_elasticache_subnet_group.main.name
  security_group_ids = [aws_security_group.elasticache.id]

  tags = {
    Environment = var.environment
  }
}

resource "aws_iam_policy" "lbc" {
  name        = "${var.cluster_name}-lbc-policy"
  description = "IAM policy for AWS Load Balancer Controller"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "elasticloadbalancing:*",
          "ec2:CreateSecurityGroup",
          "ec2:DeleteSecurityGroup",
          "ec2:AuthorizeSecurityGroupIngress",
          "ec2:RevokeSecurityGroupIngress",
          "ec2:AuthorizeSecurityGroupEgress",
          "ec2:RevokeSecurityGroupEgress",
          "ec2:Describe*",
          "ec2:CreateTags",
          "ec2:DeleteTags",
          "iam:CreateServiceLinkedRole",
          "cognito-idp:DescribeUserPoolClient",
          "acm:ListCertificates",
          "acm:DescribeCertificate",
          "wafv2:GetWebACL",
          "wafv2:GetWebACLForResource",
          "wafv2:AssociateWebACL",
          "wafv2:DisassociateWebACL",
          "shield:GetSubscriptionState",
          "shield:DescribeProtection",
          "shield:CreateProtection",
          "shield:DeleteProtection"
        ]
        Resource = "*"
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "lbc" {
  policy_arn = aws_iam_policy.lbc.arn
  role       = module.eks.eks_managed_node_groups["default"].iam_role_name
}

resource "aws_s3_bucket" "reports" {
  bucket = "ai-code-reviewer-reports-${data.aws_caller_identity.current.account_id}"

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "gateway" {
  name                 = "gateway"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "webhook" {
  name                 = "webhook"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "orchestrator" {
  name                 = "orchestrator"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "reviewer" {
  name                 = "reviewer"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "learner" {
  name                 = "learner"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "evaluate" {
  name                 = "evaluate"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}
```

---

### 10.5 Resource-by-Resource Blueprint (WHAT, WHY, WHEN, HOW)

| Resource / Block | WHAT It Is | WHY We Need It | WHEN It Is Used | HOW It Works |
|---|---|---|---|---|
| **`terraform` + `provider "aws"` + `data.aws_caller_identity`** | AWS provider plugin (`~> 5.0`), region config, dynamic AWS Account ID lookup | Enables Terraform to call AWS APIs and avoids hardcoding your 12-digit Account ID in IAM ARNs | At `terraform init` & every `plan`/`apply` | Downloads AWS provider binary into `.terraform/` and signs API calls with local AWS CLI credentials |
| **`module "vpc"`** | Isolated `10.0.0.0/16` network with 2 public subnets across 2 AZs (`us-east-1a`, `us-east-1b`) | AWS ALB requires at least 2 AZs; isolates internal VPC traffic from raw public access | Provisioned first; EKS, RDS, and Redis plug into it | Creates VPC, subnets, route tables, and Internet Gateway (`IGW`), tagging subnets for ALB discovery |
| **`module "eks"`** | Managed Kubernetes v1.32 control plane + `3x t3.small` managed EC2 nodes (scales 2–5, AWS Free Plan eligible) | Eliminates manual `etcd`/master management; `3x t3.small` (~1.37 GiB allocatable RAM each, max 11 pods/node) fits all 13 app Pods + system Pods on AWS Free Plan (~$46/mo). Bump to 4+ nodes or `2x m7i-flex.large` for monitoring/HPA headroom | Runs 24/7 hosting all microservices and workers | Provisions redundant control plane + `access_entries` granting GitHub Actions cluster admin permissions |
| **`aws_security_group` (`rds`, `elasticache`)** | Stateful hypervisor firewalls for Postgres (`5432`) and Redis (`6379`) | Blocks all public internet connection attempts even if credentials leaked | Evaluated on every incoming TCP packet | Allows ingress **only** from VPC CIDR `10.0.0.0/16`; silently drops external IPs |
| **`aws_db_instance.postgres`** | Managed PostgreSQL 15 (`db.t3.micro`, 20GB, `codereviewer`) | Pod disks are ephemeral; RDS provides persistent storage, backups, and patching | Migrations (`db-migrate`), PR logs (`webhook`), findings/rules (`orchestrator`, `learner`) | Deployed with `publicly_accessible = false` and `rds` SG; outputs private DNS hostname for `secret.yaml` |
| **`aws_elasticache_cluster.redis`** | Managed in-memory Redis 7 (`cache.t3.micro`, 1 node) | GitHub enforces a 10s webhook timeout while AI reviews take 30–60s; decouples intake from processing | Continuously as Celery broker (`webhook` & `learning` queues) | Runs in RAM on port `6379`; outputs endpoint for `REDIS_URL` in `configmap.yaml` |
| **`aws_iam_policy.lbc` + attachment** | IAM policy for AWS Load Balancer Controller attached to EKS node IAM role | Pods have zero AWS API access by default; without this, applying `ingress.yaml` fails with `AccessDenied` | Whenever Kubernetes `Ingress` resources are created/updated | Grants controller permissions (`elasticloadbalancing:*`, `ec2:*SecurityGroup*`, `acm:*`) to provision ALBs |
| **`aws_s3_bucket.reports`** | S3 bucket `ai-code-reviewer-reports-${data.aws_caller_identity.current.account_id}` | Durable object storage for PR review reports and evaluation artifacts; Account ID suffix avoids global `409 BucketAlreadyExists` | When storing/archiving review reports | Standard AWS S3 bucket tagged by `var.environment` |
| **`aws_ecr_repository` (×6)** | Private Docker registries (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`, `evaluate`) | Avoids public Docker Hub rate limits and keeps proprietary code private inside AWS | CI/CD pushes images; EKS pulls images on pod start | `force_delete = true` ensures `terraform destroy` cleanly removes repos even if images exist |
| **`variables.tf` & `outputs.tf`** | Parameterized inputs (`sensitive = true` on `db_password`) and exported endpoints | Reuses one codebase for staging/prod without hardcoding; hands AWS endpoints to Kubernetes | Inputs before `apply`; outputs printed after `apply` | `outputs.tf` exports `rds_endpoint`, `redis_endpoint`, `eks_cluster_endpoint`, and ECR URLs for `infra/k8s/` |

---

### 10.6 VPC Networking Deep Dive: ALB Subnet Tags, No NAT Gateway Decision & Security

#### 1. Why `public_subnet_tags` Are Mandatory for AWS ALB
```hcl
public_subnet_tags = {
  "kubernetes.io/cluster/${var.cluster_name}" = "shared"
  "kubernetes.io/role/elb"                    = "1"
}
```
* When `infra/k8s/ingress.yaml` is applied, the **AWS Load Balancer Controller** searches the VPC for subnets where it can bind the public Application Load Balancer (ALB).
* It **does not guess**—it specifically filters for subnets tagged with `"kubernetes.io/role/elb" = "1"`.
* **If omitted:** ALB provisioning fails with `could not find subnets for ALB`, and your Ingress never gets a public DNS address.

#### 2. Why `enable_nat_gateway = false` (Matching `CODE/infra/terraform/main.tf`)
* Both our [`infra/terraform/main.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/infra/terraform/main.tf#L23-L30) and the reference [`CODE/infra/terraform/main.tf`](file:///c:/Users/DELL/Desktop/git_hub_code_reviewer/CODE/infra/terraform/main.tf#L23-L30) explicitly set `enable_nat_gateway = false` and define **only `public_subnets`** (`10.0.1.0/24`, `10.0.2.0/24`)—with **no private subnets**.
* **Cost Reason:** AWS charges ~\$0.045/hour (~\$32.40/month) **per NAT Gateway** plus data processing fees. Across 2 Availability Zones, NAT Gateways add **~\$65–\$70/month** even when idle. Skipping them reduces VPC networking overhead to **\$0/month** (AWS Internet Gateways have no hourly charge).

#### 3. How Internet Access & Database Security Work Without a NAT Gateway
* **In a Traditional Enterprise VPC (With Private Subnets + NAT Gateway):**
  - Private subnets have **no direct route** to the Internet Gateway (IGW).
  - Outbound calls from private app servers travel: `Private Subnet ➔ NAT Gateway (in Public Subnet) ➔ Internet Gateway ➔ Internet`.
  - Inbound internet connections to private subnets are impossible.
* **In This Project (Cost-Optimized Staging VPC — No NAT Gateway):**
  1. **How EKS Pods reach OpenAI, GitHub, and Langfuse:** EKS worker nodes sit in the public subnets with `map_public_ip_on_launch = true` and route outbound HTTPS requests **directly through the free Internet Gateway (IGW)**.
  2. **How RDS PostgreSQL & ElastiCache Redis stay hidden from the public internet:**
     - **No Public IP:** `aws_db_instance.postgres` sets `publicly_accessible = false`, so AWS never assigns an external public IP.
     - **VPC-Only Firewall:** `aws_security_group.rds` (port `5432`) and `aws_security_group.elasticache` (port `6379`) strictly allow ingress **only from `cidr_blocks = ["10.0.0.0/16"]`**. Any packet originating outside the VPC is dropped at the AWS hypervisor level.

#### 4. Project VPC Traffic Flow Diagram (No NAT Gateway)

```text
                                     Internet
                                         │
                                         ▼
┌── VPC 10.0.0.0/16 ─────────────────────────────────────────────────────────────┐
│                                                                                │
│                             Internet Gateway (IGW)                             │
│                                 │            ▲                                 │
│                 Inbound Traffic │            │ Outbound Calls (OpenAI / GitHub)│
│                 (Webhooks)      │            │ ($0 NAT cost!)                  │
│                                 ▼            │                                 │
│  ┌── Public Subnets (10.0.1.0/24 & 10.0.2.0/24) ────────────────────────────┐  │
│  │                                                                          │  │
│  │   ┌─────────────────────┐                  ┌──────────────────────────┐  │  │
│  │   │ AWS App Load        │                  │ EKS Worker Nodes (EC2)   │  │  │
│  │   │ Balancer (ALB)      │─────────────────►│   [Gateway Pod] :8000    │──┘  │
│  │   │ (ingress.yaml)      │  Forwards to Pod │   [Webhook Pod] :8001    │     │
│  │   │ Tag: role/elb = 1   │                  │   [Orchestrator]:8002    │     │
│  │   └─────────────────────┘                  │   [Reviewer/Learner]     │     │
│  │                                            └─────────────┬────────────┘     │
│  │                                                          │                  │
│  │                                     VPC Private Traffic  │ (10.0.0.0/16)    │
│  │                                                          ▼                  │
│  │                                            ┌──────────────────────────┐     │
│  │                                            │ RDS Postgres (:5432)     │     │
│  │                                            │ ElastiCache Redis (:6379)│     │
│  │                                            │ publicly_accessible=false│     │
│  │                                            │ Security Group: 10.0/16  │     │
│  │                                            └──────────────────────────┘     │
│  │                                                                          │  │
│  └──────────────────────────────────────────────────────────────────────────┘  │
│                                                                                │
└────────────────────────────────────────────────────────────────────────────────┘
```

#### 5. Enterprise VPC vs. Project VPC Comparison

| Architecture | Outbound Internet Mechanism | Monthly NAT Cost | Where EKS Nodes Live | Where DB / Redis Live |
|---|---|---|---|---|
| **Traditional Enterprise VPC** | Private Subnet ➔ **NAT Gateway** ➔ Internet Gateway | **+\$65 to \$70/mo** (2 AZs) | Private Subnets | Private Subnets (Isolated) |
| **This Project (Staging / Cost-Optimized)** | Direct via **Internet Gateway** | **\$0/mo** (Free IGW) | Public Subnets | Public Subnets (Protected by Security Groups `10.0.0.0/16` + `publicly_accessible = false`) |

---

### 10.7 ECR `force_delete = true` & Kubernetes Image Scaling Rules

> [!IMPORTANT]
> **`force_delete = true` means "force-delete on teardown (`terraform destroy`)", NOT "auto-delete when Kubernetes pulls an image"!**

#### 1. What `force_delete = true` Actually Does (The Storage Locker Model)
* **During Normal Operation:** When Kubernetes pulls a Docker image from ECR, it downloads a copy onto the EC2 worker node. The original image stays safely stored in ECR—**nothing is ever deleted automatically while your app is running**.
* **During Teardown (`terraform destroy`):** AWS charges ~\$100–\$150/month if EKS, EC2, RDS, Redis, and ECR stay running. When you are done testing and run `terraform destroy` to shut everything down and stop billing:
  - **Without `force_delete = true` (AWS default):** AWS blocks teardown with `RepositoryNotEmptyException` on all 6 ECR repos until you manually log into the AWS Console and delete every image by hand.
  - **With `force_delete = true`:** Terraform is permitted to wipe the non-empty ECR repos and their stored images cleanly in one shot so you reach a \$0 bill immediately.

#### 2. Why You Must NEVER Delete ECR Images While Your Cluster Is Running
Even though an EC2 worker node caches a local copy when it pulls an image, deleting the image from ECR breaks future scaling and recovery for two reasons:
1. **The `:latest` Tag Rule (`imagePullPolicy: Always`):** All our Kubernetes manifests use the `:latest` tag (e.g., `orchestrator:latest`), which causes Kubernetes to default to `imagePullPolicy: Always`. On every pod restart or HPA scale-up (`2 ➔ 6` pods), Kubernetes checks ECR first. If the image is gone from ECR, AWS returns `404 Not Found` and the new pod fails with **`ImagePullBackOff`**.
2. **Local Copies Only Live on One Specific EC2 Node:** A cached image copy only sits on the hard drive of the specific EC2 worker node that pulled it. If that node fills up or crashes and AWS spins up a fresh replacement EC2 node, the new node has an empty disk, tries to download from ECR, and fails with **`ImagePullBackOff`**.

---

## Upcoming Modules in Syllabus

```text
├── Kubernetes Infrastructure Code (4 lectures • 44 min 35 s)
│   ├── ConfigMap, Secret & Migration Job
│   ├── Ingress, Gateway & Webhook Service
│   ├── Webhook Worker, Orchestrator, Reviewer & Learner Service
│   └── Learner Worker, HPA & LLM Evaluation CronJob
├── Terraform Infrastructure Code (3 lectures • 48 min 22 s)
│   ├── How Terraform Works (AWS VPC, Subnets, Security Groups)
│   ├── Terraform Variables & Outputs
│   └── Terraform Main Code (EKS Cluster, RDS Postgres, ElastiCache Redis)
├── GitHub Actions Pipeline Code (1 lecture • 19 min 42 s)
│   └── Multi-service CI/CD workflows and automated ECR builds
├── Push Code to GitHub (1 lecture • 5 min 18 s)
└── Deployment Phase (5 lectures • 1 hr 11 min 57 s)
    ├── GitHub App Creation & Secrets Setup
    ├── Terraform AWS Provisioning
    ├── EKS Kubernetes Manifest Deployment & ALB Controller
    └── Prometheus & Grafana Live Setup
```