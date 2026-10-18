# AI Code Reviewer — Building Phase Documentation & Knowledge Base

This document contains the step-by-step architecture, implementation details, decisions, and conceptual Q&As recorded throughout building the system from scratch.

---

## Table of Contents
1. [System Architecture & Workflow](#1-system-architecture--workflow)
2. [Module 1: Database Layer & Migrations (PostgreSQL + Alembic)](#2-module-1-database-layer--migrations-postgresql--alembic)
3. [Module 2: Gateway Microservice (Port 8000)](#3-module-2-gateway-microservice-port-8000)
4. [Module 3: Webhook Microservice & Celery Worker (Port 8001)](#4-module-3-webhook-microservice--celery-worker-port-8001)
5. [Module 4: Orchestrator Microservice & LangGraph AI Agents (Port 8002)](#5-module-4-orchestrator-microservice--langgraph-ai-agents-port-8002)
6. [Code Evolution: Modern Standards (SQLAlchemy 2.0, Pydantic v2, LangGraph 0.2)](#6-code-evolution-modern-standards)
7. [Comprehensive Q&A Knowledge Bank](#7-comprehensive-qa-knowledge-bank)
8. [Next Up in Syllabus](#8-next-up-in-syllabus)

---

## 1. System Architecture & Workflow

```text
[Developer opens PR on GitHub]
          │
          ▼
   [GitHub Webhook]
          │
          ▼
┌──────────────────────┐
│ 1. Gateway Service   │ (Port 8000) Validates HMAC SHA-256 signature
└──────────┬───────────┘
           ▼ HTTP POST /events
┌──────────────────────┐
│ 2. Webhook Service   │ (Port 8001) Deduplicates & writes PR metadata to Postgres
└──────────┬───────────┘
           │
           ▼ Enqueue task
      [Redis Queue] ── Celery Worker ──┐
                                        ▼ HTTP POST /analyze
                             ┌─────────────────────────┐
                             │ 3. Orchestrator Service │ (Port 8002)
                             └──────────┬──────────────┘
                                        ├── Fetches raw PR unified diff via GitHub App JWT
                                        ├── Loads past repository patterns from Postgres
                                        ├── Runs 4 LangGraph agents in parallel:
                                        │    • Static Analysis Agent
                                        │    • Security Scanner Agent
                                        │    • Style Agent (+ past patterns)
                                        │    • Architecture Review Agent
                                        ├── Merges & deduplicates findings
                                        ├── Persists findings to PostgreSQL
                                        └── Forwards findings to Reviewer Service
                                                │
                                                ▼ HTTP POST /post-review
                             ┌─────────────────────────┐
                             │ 4. Reviewer Service     │ (Port 8003)
                             └──────────┬──────────────┘ Posts inline & summary comments to PR
                                        │
                                        ▼ (When PR is Merged)
                             ┌─────────────────────────┐
                             │ 5. Learner Service      │ (Port 8004)
                             └─────────────────────────┘ Extracts frequent patterns to DB
```

---

## 2. Module 1: Database Layer & Migrations (PostgreSQL + Alembic)

All microservices share a single PostgreSQL database with three core tables.

### Database Tables Schema

#### Table: `pull_requests`
*Used by Webhook & Reviewer to track PR lifecycle and prevent duplicate reviews.*

| Column | Type | Nullable | Description |
|---|---|---|---|
| `id` | `UUID` (PK) | No | Generated via `uuid.uuid4` |
| `repo_full_name` | `Text` | No | Full repository name (`owner/repo`) |
| `pr_number` | `Integer` | No | Pull request number |
| `head_sha` | `Text` | No | Git commit hash |
| `installation_id` | `BigInteger` | No | GitHub App installation ID |
| `status` | `Text` | No | Review status: `pending`, `reviewed` |
| `created_at` | `TIMESTAMP(tz)` | No | Timestamp (`now()`) |

#### Table: `findings`
*Used by Orchestrator, Reviewer, and RAGAS Evaluation to store detected issues.*

| Column | Type | Nullable | Description |
|---|---|---|---|
| `id` | `UUID` (PK) | No | Primary key |
| `pr_id` | `UUID` (FK) | Yes | Foreign key to `pull_requests.id` |
| `file` | `Text` | Yes | Target file path |
| `line` | `Integer` | Yes | Specific line number |
| `severity` | `Text` | Yes | Severity: `info`, `warning`, `error` |
| `message` | `Text` | Yes | Explanation of the detected issue |
| `agent` | `Text` | Yes | AI agent name (`security`, `style`, etc.) |
| `created_at` | `TIMESTAMP(tz)` | No | Timestamp |

#### Table: `patterns`
*Used by Learner and Orchestrator to store recurring team patterns.*

| Column | Type | Nullable | Description |
|---|---|---|---|
| `id` | `UUID` (PK) | No | Primary key |
| `repo_full_name` | `Text` | No | Repository name |
| `pattern_text` | `Text` | No | Signature of recurring code issue |
| `agent` | `Text` | No | Agent category |
| `frequency` | `Integer` | No | Counter incremented on PR merge (default 1) |
| `updated_at` | `TIMESTAMP(tz)` | No | Last updated timestamp |
| *Constraint* | `UniqueConstraint` | — | `uq_repo_pattern` on `(repo_full_name, pattern_text)` |

---

### Step-by-Step Database Migration Setup

1. **Write SQLAlchemy Models (`db/models.py`)**:
   Models are defined using SQLAlchemy 2.0+ `DeclarativeBase`, `Mapped`, and `mapped_column`.
2. **Initialize Alembic for Async (`uvx alembic init -t async migrations`)**:
   Generates `alembic.ini`, `migrations/env.py`, `script.py.mako`, and `versions/`.
3. **Configure `db/migrations/env.py`**:
   - Add project root to `sys.path` so models can be imported:
     ```python
     sys.path.append(str(Path(__file__).resolve().parents[2]))
     from db.models import Base
     ```
   - Connect dynamic `DATABASE_URL`:
     ```python
     database_url = os.environ.get("DATABASE_URL", config.get_main_option("sqlalchemy.url"))
     config.set_main_option("sqlalchemy.url", database_url)
     ```
   - Set metadata target for autogenerate:
     ```python
     target_metadata = Base.metadata
     ```
4. **Start PostgreSQL Container**:
   ```powershell
   docker run -d --name codereviewer-db -e POSTGRES_USER=user -e POSTGRES_PASSWORD=password -e POSTGRES_DB=codereviewer -p 5433:5432 postgres:15-alpine
   ```
5. **Autogenerate and Apply Migration**:
   ```powershell
   cd db
   uv run alembic revision --autogenerate -m "initial_schema"
   uv run alembic upgrade head
   uv run alembic current
   ```

---

## 3. Module 2: Gateway Microservice (Port 8000)

* **Location:** `services/gateway/`
* **Purpose:** Public security border that validates GitHub webhook authenticity and rejects spoofed requests.

### Core Responsibilities
1. **HMAC SHA-256 Signature Verification**:
   - Reads `X-Hub-Signature-256` header sent by GitHub.
   - Computes expected signature using `settings.github_webhook_secret` and request body bytes:
     ```python
     expected = "sha256=" + hmac.new(settings.github_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
     ```
   - Performs constant-time comparison via `hmac.compare_digest(expected, received_signature)` to prevent timing attacks.
2. **Forwarding Valid Requests**:
   - Forwards request body with headers (`X-GitHub-Event`, `X-GitHub-Delivery`) to internal Webhook Service at `http://webhook:8001/events`.
3. **Prometheus Metrics**:
   - Instruments endpoints and exposes `/metrics` for scraping.

---

## 4. Module 3: Webhook Microservice & Celery Worker (Port 8001)

* **Location:** `services/webhook/`
* **Purpose:** Fast ingestion, commit deduplication, and asynchronous queue dispatching.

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

### Core Responsibilities
1. **Fast Response (< 50ms)**:
   - GitHub times out after 10 seconds. Webhook service offloads analysis to Celery/Redis and returns `202 Accepted` immediately.
2. **Deduplication**:
   - Queries `pull_requests` by `(repo_full_name, pr_number, head_sha)`. Skips already-processed commits.
3. **Celery Worker Routing (`worker.py`)**:
   - `analyze_pr` ──► routed to `webhook` queue (handled by Orchestrator).
   - `trigger_learning` ──► routed to `learning` queue (handled by Learner).

---

## 5. Module 4: Orchestrator Microservice & LangGraph AI Agents (Port 8002)

* **Location:** `services/orchestrator/`
* **Purpose:** The central AI Brain. Runs parallel multi-agent static, security, style, and architectural reviews.

### Execution Pipeline (`main.py`)
1. **GitHub App Authentication**:
   - Generates RS256 JWT using `github_app_id` and `github_app_private_key`.
   - Exchanges JWT for a temporary installation access token via GitHub API.
2. **Unified Raw Diff Retrieval**:
   - Calls GitHub API with header `Accept: application/vnd.github.v3.diff` to fetch the complete PR changeset in one shot.
3. **Historical Pattern Injection**:
   - Queries top 10 recurring issues for the repo from `patterns` table.
4. **LangGraph Parallel Multi-Agent Execution (`graph.py`)**:
   - **Static Analysis Agent**: Inspects for complexity, unused variables, bad naming.
   - **Security Agent**: Scans for OWASP Top 10, hardcoded secrets, SQL injection.
   - **Style Agent**: Enforces formatting, readability, and injects past repository patterns.
   - **Architecture Agent**: Checks separation of concerns, error handling, improper dependencies.
   - **Merge Node**: Combines findings from all agents and removes duplicate comments.
5. **Database Storage & Forwarding**:
   - Inserts findings into `findings` table in PostgreSQL.
   - Forwards findings to Reviewer Service (`http://reviewer:8003/post-review`).

---

## 6. Code Evolution: Modern Standards

During development, older conventions from the reference repository were upgraded to modern standards:

| Component | Legacy Code (SQLAlchemy 1.4 / Pydantic v1) | Modern Standard (2025/2026) | Reason |
|---|---|---|---|
| **SQLAlchemy Base** | `from sqlalchemy.orm import declarative_base; Base = declarative_base()` | `from sqlalchemy.orm import DeclarativeBase; class Base(DeclarativeBase): pass` | SQLAlchemy 2.0+ official declarative class standard. |
| **Model Columns** | `id = Column(UUID(as_uuid=True), primary_key=True)` | `id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)` | Full IDE type-checking and Python type safety. |
| **Session Factory** | `sessionmaker(engine, class_=AsyncSession)` | `async_sessionmaker(bind=engine, expire_on_commit=False)` | Native async session factory in SQLAlchemy 2.0. |
| **Pydantic Settings** | `class Config: env_file = ".env"` | `model_config = SettingsConfigDict(env_file=".env")` | Pydantic v2 modern configuration pattern. |
| **LangGraph Entry Point** | `builder.set_conditional_entry_point(fan_out)` | `builder.add_conditional_edges(START, fan_out)` | `set_conditional_entry_point` was deprecated in LangGraph 0.2+. |
| **LangGraph Invocation** | Synchronous `.invoke(...)` | Asynchronous `await graph.ainvoke(...)` | Avoids blocking the FastAPI async event loop. |

---

## 7. Comprehensive Q&A Knowledge Bank

### Q1: Why did we use port `5433` instead of the default `5432`?
* **Problem:** Windows was rejecting the password (`password authentication failed for user "user"`).
* **Cause:** A native Windows service (`postgresql-x64-18`) was already running on the PC and occupying port `5432`. Windows routed traffic to the local Windows database rather than the Docker container.
* **Solution:** Mapped the container to port `5433:5432` (`-p 5433:5432`). Inside Docker, Postgres still uses `5432`, but from Windows development tools connect to `localhost:5433` with zero port conflicts.

---

### Q2: What is `deploy.txt` doing in each service folder?
* **Purpose:** It is a dummy trigger file for GitHub Actions CI/CD.
* **Mechanism:** Workflows use path filters (`paths: ["services/gateway/**"]`). If you want to force a redeployment without changing production Python code, you simply update the number inside `deploy.txt` (`echo 2 > services\gateway\deploy.txt`) and push to Git.

---

### Q3: Why didn't we use `add_messages` as the reducer in `graph.py`?
* **`add_messages`** is built for **chatbots** passing conversational history (`HumanMessage`, `AIMessage`, `ToolMessage`) with message IDs and tool call tracking.
* **Our AI agents produce structured data records** (`list[dict]`), not conversations.
* **`operator.add`** is standard Python list concatenation: `[finding_1] + [finding_2] = [finding_1, finding_2]`. It is clean, fast, and does not require wrapping data into chat messages.

---

### Q4: What are the types in `GraphState` and why are they used?
```python
class GraphState(TypedDict):
    diff: str
    patterns: list[str]
    findings: Annotated[list[dict], operator.add]
```
1. **`diff: str`**: The raw unified Git diff string from GitHub API. Read-only input for all agents.
2. **`patterns: list[str]`**: List of learned team patterns retrieved from Postgres for the Style Agent.
3. **`findings: Annotated[list[dict], operator.add]`**: Because 4 agents run in parallel, `operator.add` acts as the reducer. Without it, whichever agent finishes last would overwrite the others (last-write-wins). With it, LangGraph appends all findings together.

---

### Q5: What is `parse_json_response` doing (with vs. without)?
LLMs frequently wrap JSON in markdown backticks (```` ```json ... ``` ````) or include conversational preambles.
* **Without `parse_json_response`:** Running `json.loads(response)` crashes with `json.decoder.JSONDecodeError` because of markdown tags.
* **With `parse_json_response`:** Regex `r"```(?:json)?\s*([\s\S]*?)```"` extracts the clean JSON array. The `try...except` block safely returns `[]` if the LLM hallucinates, preventing server crashes.

---

### Q6: What does OpenAI return, and why is a loop needed for a single agent?
When OpenAI returns `response.choices[0].message.content`, it is a JSON array string containing **all issues found by that agent** in the PR.
* Even though it is one agent running, that agent can find **multiple issues** (e.g. 3 security vulnerabilities in 1 PR).
* `items` is therefore a `list[dict]`.
* We loop over `items` to stamp every single finding with that agent's name:
  ```python
  for item in items:
      item["agent"] = agent_name
  ```

---

### Q7: What are `Mapped` and `mapped_column`, and why are many fields `Optional[...]`?
* **`Mapped[...]`**: Informs Python and your IDE what type the attribute has at runtime (e.g., `Mapped[int]` gives autocomplete for integer methods).
* **`mapped_column(...)`**: Informs PostgreSQL of table schema rules (`primary_key`, `nullable`, `server_default`).
* **Why `Optional[...]`?**:
  In PostgreSQL, if a column has `nullable=True`, it can be `NULL`. In Python, `NULL` is `None`. Marking it `Mapped[Optional[str]]` tells the type system the value can be a string or `None`. For instance, high-level architecture findings apply to the whole PR and may not have a specific `file` or `line` number.

---

### Q8: Why use Full Unified Raw Diff (`Accept: application/vnd.github.v3.diff`) instead of REST API `/files`?
1. **Single Request**: One HTTP GET fetches the entire PR changeset across all files in one round-trip (no pagination loops).
2. **Cross-File Context**: The AI can see changes across multiple files simultaneously (e.g. a renamed function in `models.py` and its call in `api.py`).
3. **Token Efficiency**: Raw diffs contain only code changes without bloated JSON metadata (`blob_url`, `contents_url`, `patch`), saving 30–50% in LLM token costs.
4. **No Truncation**: Avoids GitHub's silent omission of `patch` on large files.

---

## 8. Next Up in Syllabus

1. **Microservice 4: Reviewer Service (`services/reviewer`)** (13 min 56s):
   - Authenticates with GitHub App using RS256 JWT.
   - Formats findings into inline comments and markdown summary review.
   - Posts comments via GitHub Pull Request Reviews API.
   - Updates `pull_requests.status = 'reviewed'`.
2. **Microservice 5: Learner Service (`services/learner`)** (12 min 32s):
   - Listens for merged PRs and extracts recurrent warning/error findings into `patterns` table.
3. **Prometheus & Grafana Monitoring**: Scrapes metrics from `/metrics`.
4. **RAGAS LLM Evaluation (`scripts/evaluate.py`)**: Tests review comment faithfulness and relevancy.
5. **Kubernetes & Terraform Deployment**: Infrastructure as Code on AWS EKS.