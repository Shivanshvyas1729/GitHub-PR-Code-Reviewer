# System Components Guide: How Everything Fits Together

Welcome! If this is your first time reading this repository, this guide is designed to walk you through **every piece of the AI Code Reviewer platform** in plain, everyday English—while still giving you the exact code, network ports, database schemas, and failure modes underneath.

Instead of burying you in jargon, each component is explained in simple steps:
1. **What It Does (In Plain English)** + **A Real-World Analogy**
2. **Where It Lives in the Repo** (exact files, ports, and settings)
3. **How Data Flows Inside It** (what comes in, what happens, and what goes out)
4. **Why We Need It & What Breaks Without It**
5. **Current Code vs. Production Hardening** (clearly separating what is already active in code from recommended next-step upgrades)

---

## The Big Picture (How a Pull Request Gets Reviewed)

Before diving into individual parts, trace what happens the moment a developer opens a Pull Request on GitHub:

```mermaid
flowchart TD
    subgraph Public["1. Public Front Door (Metadata Only — No Code Diff)"]
        GH["GitHub Webhook<br/>(PR metadata JSON only)"] -->|HTTPS POST /webhook/github| ALB["AWS Application Load Balancer<br/>(ingress.yaml :80)"]
        ALB -->|Port 8000| GW["1. gateway Service & Pods<br/>(gateway.yaml :8000)"]
    end

    subgraph Intake["2. Fast Intake & Queueing (< 150ms)"]
        GW -->|Verified HMAC -> POST /events| WH["2. webhook Service & Pods<br/>(webhook.yaml :8001)"]
        WH -->|Save PR & Check Duplicates| PG[("AWS RDS PostgreSQL 15<br/>(:5432)")]
        WH -->|"Push tiny IDs ONLY (no diff!)<br/>'webhook' / 'learning' lists"| RD[("AWS ElastiCache Redis 7<br/>(:6379)")]
    end

    subgraph Workers["3. Background Workers (No Timeouts)"]
        WW["3a. webhook-worker Pods<br/>(-Q webhook)"] -->|BRPOP 5 IDs from 'webhook'| RD
        WW -->|POST /analyze :8002| ORC["4. orchestrator Pods<br/>(orchestrator.yaml :8002)"]
        HPA["orchestrator-hpa<br/>(2-6 pods at 70% CPU)"] -.->|Autoscales| ORC
    end

    subgraph AI["4. 4-Agent AI Brain (LangGraph + GPT-4o-mini)"]
        GHAPI["GitHub REST API"] -->|fetch_diff: Downloads actual code diff| ORC
        ORC <-->|Read Top 10 'patterns' by frequency| PG
        ORC --> SA["Static Analysis Agent"]
        ORC --> SEC["Security Agent"]
        ORC --> STY["Style Agent"]
        ORC --> ARC["Architecture Agent"]
        SA & SEC & STY & ARC -->|operator.add + merge_node| MRG["Deduplicated Findings List"]
        MRG -->|Save raw 'findings' rows| PG
    end

    subgraph Output["5. Posting Reviews & Learning Loop (Merged PRs)"]
        MRG -->|POST /post-review :8003| REV["5. reviewer Pods<br/>(reviewer.yaml :8003)"]
        REV -->|GitHub App JWT -> PR Reviews API| GHAPI
        REV -->|Mark PR status = 'reviewed'| PG
        LW["3b. learner-worker Pod<br/>(-Q learning)"] -->|BRPOP repo & pr_id from 'learning'| RD
        LW -->|POST /learn :8004| LRN["6. learner Pods<br/>(learner.yaml :8004)"]
        LRN -->|Read warning/error 'findings'<br/>Upsert 'patterns' frequency + 1| PG
    end
```

### Does Redis Store GitHub's Code Changes? How Data Actually Travels

**No—Redis never stores the code changes (the Git diff)!** GitHub's webhook doesn't even include the code diff; it only sends metadata (`repo_full_name`, `pr_number`, `head_sha`, `action`, `installation_id`).

#### Journey A: New / Updated PR (`opened`, `reopened`, or `synchronize`)
1. **`GitHub` $\rightarrow$ `gateway` $\rightarrow$ `webhook` (`POST /events`):** GitHub sends only PR metadata JSON (not the code).
2. **`webhook` $\rightarrow$ PostgreSQL (`pull_requests` table):** Saves a row (`repo_full_name`, `pr_number`, `head_sha`, `installation_id`, `status="pending"`) and gets back UUID `pr_id`.
3. **`webhook` $\rightarrow$ Redis (`"webhook"` list):** `analyze_pr.apply_async(args=[pr_id, pr_number, repo_full_name, head_sha, installation_id], queue="webhook")` pushes **only those 5 tiny IDs/strings** into Redis (~500 bytes, no code diff).
4. **Redis $\rightarrow$ `webhook-worker` $\rightarrow$ `orchestrator` (`POST /analyze`):** `webhook-worker` pops those 5 fields from Redis and HTTP-POSTs them to `orchestrator:8002/analyze`.
5. **Where the actual code changes enter ([`services/orchestrator/main.py`](../services/orchestrator/main.py#L45-L55)):** `orchestrator` uses `installation_id` + `repo_full_name` + `pr_number` to call the **GitHub API directly (`fetch_diff(...)`)** and download the actual code diff, runs the 4 AI agents on it, saves `findings` to PostgreSQL, and sends them to `reviewer`.

#### Journey B: Merged PR (`closed` + `merged == True`)
1. **`webhook` $\rightarrow$ Redis (`"learning"` list):** Pushes **only** `[repo_full_name, pr_id]` into Redis list `"learning"`.
2. **Redis $\rightarrow$ `learner-worker` $\rightarrow$ `learner` (`POST /learn`):** `learner-worker` pops `[repo_full_name, pr_id]` and HTTP-POSTs them to `http://learner:8004/learn`.
3. **`learner` $\rightarrow$ PostgreSQL:** Queries past `findings` (`severity IN ('warning', 'error')`) using `pr_id` and upserts recurring patterns into the `patterns` table (`frequency + 1`).

---

## 1. Application Microservices & Background Workers

### 1.1 `gateway` Microservice (The Security Guard)
* **Files:** Code: [`services/gateway/main.py`](../services/gateway/main.py) | K8s: [`infra/k8s/gateway.yaml`](../infra/k8s/gateway.yaml)
* **Specs:** Port `8000` | FastAPI + Uvicorn | `2` Replicas | CPU `200m–500m`, RAM `256Mi–512Mi`.
* **In Plain English:** `gateway` is the only microservice that faces the outside internet (behind the AWS Load Balancer). Its **only job** is to check that every incoming message truly came from GitHub and not a random attacker, then pass the message safely inside the cluster.
* **Real-World Analogy:** Think of an armed security guard at the front gate of an office building. The guard doesn't open or read your mail—they just check your tamper-proof ID badge at the door. If the badge is fake, you are turned away immediately; if it's real, they wave you straight to the reception desk.
* **How It Works Step-by-Step:**
  1. **Receives the request:** Listens on `POST /webhook/github`.
  2. **Reads raw bytes (`await request.body()`):** Reads the exact, untouched bytes GitHub sent (even a single extra space would break the math check).
  3. **Checks the cryptographic signature:** Computes an `HMAC-SHA256` hash using your secret (`GITHUB_WEBHOOK_SECRET`), prefixes it with `sha256=`, and compares it against the `X-hub-Signature-256` header using `hmac.compare_digest(...)`.
  4. **Forwards inside the cluster:** If valid, copies the GitHub headers (`Content-Type`, `X-GitHub-Event`, `X-GitHub-Delivery`) and forwards the raw body via `httpx.AsyncClient` to `http://webhook:8001/events` (with a 10s timeout), then returns `HTTP 200 {"status": "ok"}`.
  5. **Blocks bad traffic:** If the header is missing or wrong, immediately rejects it with `HTTP 401 Unauthorized`.
* **Why We Need It:** Keeping security checking in its own tiny, dedicated service means your AI workers and database services don't have to sit on the public internet.
* **What Happens If We Don't Use It?** Anyone who finds your public URL could send thousands of fake PR requests—running up huge OpenAI API bills, filling Redis memory, and posting spam comments on your repos.
* **Smart Details in the Code:**
  * **Why `hmac.compare_digest` instead of `==`?** Normal string `==` stops comparing at the very first wrong character. Clever attackers can measure microsecond response time differences ("timing attacks") to guess your secret one character at a time. `compare_digest` always takes the exact same time regardless of where a mismatch happens.
  * **Clean downstream error handling:** If `webhook` is unreachable, `gateway` cleanly returns `502 Bad Gateway` (for 4xx/5xx downstream errors) or `503 Service Unavailable` (for network drops).

---

### 1.2 `webhook` Microservice (The Fast Receptionist)
* **Files:** Code: [`services/webhook/main.py`](../services/webhook/main.py) | K8s: [`infra/k8s/webhook.yaml`](../infra/k8s/webhook.yaml)
* **Specs:** Port `8001` | FastAPI | SQLAlchemy 2.0 (`asyncpg`) | Celery Client | `2` Replicas.
* **In Plain English:** `webhook` receives verified GitHub events from `gateway`, ignores noise, saves a quick record in PostgreSQL, drops a job ticket into Redis, and replies to GitHub in under 150 milliseconds so GitHub never times out.
* **Real-World Analogy:** A front-desk receptionist receiving an urgent parcel. Instead of opening the box and reading 50 pages of paperwork while the delivery driver waits at the counter, the receptionist writes the tracking number in the logbook, drops the box down the internal mail chute, hands the driver a receipt, and says "We've got it!" in 2 seconds.
* **How It Works Step-by-Step (`POST /events`, returns `202 Accepted`):**
  1. **Checks if a PR was merged (`action == "closed"` and `merged == True`):**
     Looks up the PR in PostgreSQL. If found, pushes a `trigger_learning` job onto the `learning` Redis queue (`trigger_learning.apply_async(args=[repo_full_name, str(pr.id)], queue="learning")`) and returns `{"status": "accepted"}`.
  2. **Filters out noise:** If the action is not `"opened"`, `"reopened"`, or `"synchronize"` (new commits pushed), it immediately returns `{"status": "skipped"}` without touching Redis or OpenAI.
  3. **Deduplicates commits:** Queries PostgreSQL for `(repo_full_name, pr_number, head_sha)`. If this exact commit hash was already saved, it returns `{"status": "already_processing"}` so you don't pay twice to review the same commit.
  4. **Inserts the PR row:** Saves a new `PullRequest` row with `status="pending"`, commits it, and reads the generated UUID (`pr_id`).
  5. **Queues the review job:** Calls `analyze_pr.apply_async(args=[pr_id, pr_number, repo_full_name, head_sha, installation_id], queue="webhook")` and returns `{"status": "accepted"}`.

#### Exactly What `webhook` Passes to PostgreSQL vs. Redis (and Why)

| Destination | Operation / Queue | Exact Data Passed | Purpose (Why We Pass It) |
|---|---|---|---|
| **PostgreSQL** (`pull_requests`) | `SELECT` (Merged PR check) | `repo_full_name`, `pr_number` | Looks up whether we tracked this PR earlier and grabs its `pr.id` UUID for `learner`. |
| **PostgreSQL** (`pull_requests`) | `SELECT` (Deduplication check) | `repo_full_name`, `pr_number`, `head_sha` | Prevents re-reviewing the exact same commit twice (`already_processing`) if GitHub redelivers a webhook. |
| **PostgreSQL** (`pull_requests`) | `INSERT` (New/updated PR) | `repo_full_name`, `pr_number`, `head_sha`, `installation_id`, `status="pending"` *(plus auto-generated `id` UUID & `created_at`)* | Creates a permanent audit record, tracks review state (`pending` $\rightarrow$ `reviewed`), and generates `pr_id` so future `findings` can link to it via foreign key. |
| **Redis** (`"webhook"` list) | `LPUSH` via `analyze_pr.apply_async(..., queue="webhook")` | `[pr_id, pr_number, repo_full_name, head_sha, installation_id]` + task `name="analyze_pr"` | Sends a tiny ~500-byte job ticket (**no code diff!**) so `webhook-worker` $\rightarrow$ `orchestrator` has all IDs needed to mint a GitHub token, download the diff, query repo `patterns`, save `findings`, and post comments. |
| **Redis** (`"learning"` list) | `LPUSH` via `trigger_learning.apply_async(..., queue="learning")` | `[repo_full_name, str(pr.id)]` + task `name="trigger_learning"` | Tells `learner-worker` $\rightarrow$ `learner` which `pr_id`'s `warning`/`error` findings to query and which `repo_full_name` to credit when upserting into `patterns`. |

* **Why We Need It:** GitHub enforces a strict **10-second timeout** on webhooks. Our 4-agent AI review takes **15–45 seconds**. Without an async queue intake layer, every single review would time out.
* **What Happens If We Don't Use It?**
  * GitHub marks deliveries as `504 Gateway Timeout` and eventually **auto-disables** your webhook.
  * When 5 developers push code at once, web server threads block waiting on OpenAI and drop incoming events.
* **Plain-English Explanation of `expire_on_commit=False`:**
  Normally, after `await session.commit()`, SQLAlchemy clears the attributes on your Python object (`pr_record`) in RAM, assuming someone else might change the DB row. If you immediately read `pr_record.id` on the next line, SQLAlchemy tries to silently fire a hidden synchronous query—which **crashes async FastAPI** with a `MissingGreenlet` error. Setting `expire_on_commit=False` keeps `pr_record.id` safely readable in memory with zero extra queries.

---

### 1.3 `webhook-worker` Background Daemon (The Heavy Lifter)
* **Files:** Code: [`services/webhook/worker.py`](../services/webhook/worker.py) | K8s: [`infra/k8s/webhook-worker.yaml`](../infra/k8s/webhook-worker.yaml)
* **Specs:** No HTTP Port | Celery worker | Queue: `-Q webhook` | `2` Replicas.
* **Startup Command:** `celery -A worker worker --loglevel=info -Q webhook`
* **In Plain English:** `webhook-worker` sits quietly in the background watching Redis. Every time a new PR review ticket arrives in the `webhook` list, a worker grabs it and tells the AI brain (`orchestrator`) to start reviewing—waiting patiently up to 120 seconds without blocking any website traffic.
* **Real-World Analogy:** Warehouse staff in the back room standing next to the mail chute. Customers at the front counter never wait on them. If 30 boxes drop down the chute at once, the staff simply pick them up one by one at a steady pace until the chute is empty.
* **How It Works Step-by-Step:**
  1. Reuses the exact same Docker image as `webhook` (`ECR/webhook:latest`), just swapping the start command from Uvicorn to `celery worker`.
  2. Listens on the `webhook` queue in Redis (`BRPOP` over TCP port `6379`).
  3. Runs the `analyze_pr` task: makes a synchronous `httpx.Client(timeout=120)` `POST` call to `http://orchestrator:8002/analyze` with `{pr_id, pr_number, repo_full_name, head_sha, installation_id}`.
  4. Because there is no HTTP server inside this pod, Kubernetes checks if it's alive by running `celery -A worker inspect ping --timeout=10` every 120 seconds.
* **Why We Need It:** It separates slow, unpredictable AI calls from your fast web endpoints.
* **What Happens If We Don't Use It?** Slow OpenAI responses would lock up web server workers, causing Kubernetes `/health` checks to fail and sending your pods into a restart loop.

---

### 1.4 `orchestrator` Microservice (The 4-Agent AI Brain)
* **Files:** Code: [`services/orchestrator/main.py`](../services/orchestrator/main.py) & [`services/orchestrator/graph.py`](../services/orchestrator/graph.py) | K8s: [`infra/k8s/orchestrator.yaml`](../infra/k8s/orchestrator.yaml)
* **Specs:** Port `8002` | FastAPI | LangGraph | Langfuse OpenAI Wrapper (`gpt-4o-mini`) | `2 to 6` Replicas (Autoscaled by HPA).
* **In Plain English:** `orchestrator` is the heart of the AI review. It grabs the PR code diff from GitHub, looks up your team's past coding habits from PostgreSQL, sends the diff to **4 specialist AI reviewers in parallel**, merges and deduplicates their findings, saves them to PostgreSQL, and hands them to `reviewer` to post on GitHub.
* **Real-World Analogy:** Instead of asking one tired developer to read 500 lines of code and spot security bugs, architecture flaws, messy naming, and formatting all at once, you hand copies of the diff to **4 specialists sitting around a table**:
  1. **Static Analysis Agent** — hunts for unused variables, high complexity, and confusing names.
  2. **Security Agent** — hunts for OWASP Top 10 flaws, SQL injection, and hardcoded secrets.
  3. **Style Agent** — checks formatting and **injects your team's learned patterns** from PostgreSQL.
  4. **Architecture Agent** — looks for bad separation of concerns, missing error handling, and tangled dependencies.
* **How It Works Step-by-Step (`POST /analyze`, `202`):**
  1. **Authenticates with GitHub:** Signs an RS256 JWT with the GitHub App private key and exchanges it for a short-lived installation token.
  2. **Fetches the code diff:** Downloads the raw unified diff (`Accept: application/vnd.github.v3.diff`) from GitHub.
  3. **Loads team memory from PostgreSQL:** Queries `patterns` directly in RDS (`SELECT pattern_text FROM patterns WHERE repo_full_name = ... ORDER BY frequency DESC LIMIT 10`).
  4. **Runs the LangGraph workflow (`graph.py`):**
     ```python
     class GraphState(TypedDict):
         diff: str
         patterns: list[str]
         findings: Annotated[list[dict], operator.add]
     ```
     * `fan_out` uses LangGraph's `Send(...)` API from `START` to launch `static_analysis`, `security`, `style`, and `architecture` **in parallel** using OpenAI `gpt-4o-mini` (wrapped with `langfuse.openai.OpenAI` for tracing).
     * **Why `operator.add`?** Normally in Python dictionaries, if 4 parallel branches return a key called `findings`, the last branch to finish overwrites the other 3! `operator.add` tells LangGraph to **append/combine** all 4 lists instead of overwriting them.
     * **`merge_node`:** All 4 agents flow into `merge_node`, which deduplicates findings using `(file, line, agent, message)` before finishing at `END`.
  5. **Saves to PostgreSQL:** Inserts every `Finding` (`pr_id`, `file`, `line`, `code_snippet`, `severity`, `message`, `agent`) into RDS.
  6. **Forwards to `reviewer`:** Calls `POST http://reviewer:8003/post-review` with the findings (timeout 60s).
* **Why We Need It:** Asking one giant LLM prompt to check everything causes "lost in the middle" attention decay—missing subtle bugs. Splitting into 4 focused agents improves accuracy **and** cuts wait time because all 4 run simultaneously instead of back-to-back.
* **Edge Cases Handled:**
  * **Markdown-wrapped JSON (`parse_json_response`):** LLMs frequently wrap JSON in ```` ```json ... ``` ```` fences. Regex strips the markdown fence safely; if the LLM still outputs invalid JSON, it returns `[]` instead of crashing the pipeline.

---

### 1.5 `reviewer` Microservice (The Official GitHub Publisher)
* **Files:** Code: [`services/reviewer/main.py`](../services/reviewer/main.py) | K8s: [`infra/k8s/reviewer.yaml`](../infra/k8s/reviewer.yaml)
* **Specs:** Port `8003` | FastAPI | PyJWT (`cryptography`) | SQLAlchemy 2.0 | `2` Replicas.
* **In Plain English:** `reviewer` takes the list of AI findings, builds clean markdown comments, signs into GitHub as your official GitHub App bot, posts inline comments right on the exact changed lines of the PR, and marks the PR as `"reviewed"` in PostgreSQL.
* **Real-World Analogy:** The corporate communications officer who holds the company's official stamp. The engineers write the review notes, then hand them to this one officer to sign, format, and publish onto GitHub.
* **How It Works Step-by-Step (`POST /post-review`):**
  1. **Skips empty reviews:** If `findings` is empty, returns `{"status": "ok", "message": "No findings to post"}`.
  2. **Gets a GitHub App Token:** Uses `GITHUB_APP_ID` and the RSA Private Key (`GITHUB_APP_PRIVATE_KEY`) to sign an RS256 JWT (valid 10 minutes), then exchanges it at `POST /app/installations/{id}/access_tokens` for a scoped installation token.
  3. **Builds the review payload:**
     * `_build_summary` + `_finding_summary_line` builds one top-level Markdown summary string (`"body": summary`, including `` `file:line` `` in text).
     * `inline_comments.append(...)` builds a list of line-pinned comment objects (`path`, `line`, `side: "RIGHT"`, `body`) for every finding with a valid file and `line > 0`.
  4. **Posts to GitHub PR Reviews API:** Sends `POST https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews` with `event: "COMMENT"`, `body`, and `comments`.
  5. **Updates PostgreSQL:** Sets `PullRequest.status = "reviewed"`.
* **Does It Edit Your Code Files?**
  * **No—your `.py` files stay 100% untouched.** `reviewer` never commits `# comments` into your source code.
  * GitHub stores the review in **GitHub's own database** and draws a **floating UI comment card right underneath that line** on the **Files changed** tab (just like a human reviewer clicking `+` on a line).
  * **How GitHub knows `"body"` is a review comment:** Calling `/pulls/{pr_number}/reviews` with `"event": "COMMENT"` and `"comments": [...]` follows GitHub's Reviews API contract—where `"path"` selects the file, `"line"` + `"side": "RIGHT"` picks the row on the new (`+`) side of the diff, and `"body"` is the comment text inside that box.
* **Why We Need It:** It isolates the publishing step cleanly, formats GitHub-ready markdown, and updates the PR status only after GitHub confirms receipt.
* **Smart Fallback (`HTTP 422` Handling):**
  * GitHub strictly rejects inline comments with `HTTP 422 Unprocessable Entity` if the AI picked a line number outside the PR diff hunk (or if someone pushed a new commit mid-review).
  * Instead of crashing and losing the whole review, `reviewer` catches the `422` and immediately retries the **same `/reviews` endpoint** without `comments`—posting the full summary review directly on the PR!

---

### 1.6 `learner` Microservice & `learner-worker` (The Team Memory)
* **Files:** Code: [`services/learner/main.py`](../services/learner/main.py) & [`services/learner/worker.py`](../services/learner/worker.py) | K8s: [`infra/k8s/learner.yaml`](../infra/k8s/learner.yaml) & [`infra/k8s/learner-worker.yaml`](../infra/k8s/learner-worker.yaml)
* **Specs:** Port `8004` (`2` Replicas) | Background Celery Worker `-Q learning` (`1` Replica).
* **In Plain English:** Whenever a PR gets **merged**, `learner` looks back at the serious warnings and errors flagged on that PR and saves them as recurring "patterns" in PostgreSQL. On future PRs, `orchestrator` reads the top 10 most frequent patterns straight from PostgreSQL so the Style Agent learns your repo's specific habits.
* **Real-World Analogy:** A senior developer keeping a "Team Style Notebook." Every time a mistake shows up in merged PRs, they put another tally mark next to it so everyone remembers to watch out for it next time—without having to retrain an expensive AI model.
* **How It Works Step-by-Step:**
  1. Developer merges a PR on GitHub (`action == "closed"` and `merged == True`).
  2. `webhook` pushes `trigger_learning` onto the `learning` Redis queue.
  3. `learner-worker` pops the job and calls `POST http://learner:8004/learn` (timeout 60s).
  4. `learner` queries PostgreSQL for all `Finding` rows on that PR where `severity IN ('warning', 'error')`.
  5. For each finding, it runs a PostgreSQL **atomic upsert** into the `patterns` table:
     ```sql
     INSERT INTO patterns (id, repo_full_name, pattern_text, agent, frequency, updated_at)
     VALUES (..., :repo, :message, :agent, 1, NOW())
     ON CONFLICT (repo_full_name, pattern_text)
     DO UPDATE SET frequency = patterns.frequency + 1;
     ```
  *(Note: `orchestrator` reads these saved patterns directly from the `patterns` PostgreSQL table—`learner` itself only exposes `/health` and `POST /learn`.)*
* **Why We Need It:** Gives the reviewer repository-specific memory dynamically via prompt injection instead of costly LLM fine-tuning.
* **What Happens If We Don't Use It?** Every PR review stays generic and forgets repeated issues your team keeps running into.

---

### 1.7 `evaluate` Batch Job (The Quality Grader / RAGAS)
* **Files:** Script: [`scripts/evaluate.py`](../scripts/evaluate.py) | K8s Job: [`infra/k8s/evaluate-job.yaml`](../infra/k8s/evaluate-job.yaml)
* **Specs:** Kubernetes `Job` (`batch/v1`) | `restartPolicy: Never` | `backoffLimit: 0` | Synchronous `psycopg2`.
* **In Plain English:** A periodic quality-check script that grabs the last 50 AI review comments + code snippets from PostgreSQL and uses **RAGAS** to mathematically score whether the AI is telling the truth or making things up (hallucinating).
* **Real-World Analogy:** A quality inspector pulling 50 finished products off the factory floor once a week to verify they still meet safety standards.
* **How It Works Step-by-Step:**
  1. Converts the `postgresql+asyncpg://` URL to synchronous `postgresql://` for `psycopg2`.
  2. Fetches the latest 50 rows (`message`, `file`, `code_snippet`) by joining `findings` with `pull_requests`. If the table is empty, exits cleanly (`sys.exit(0)`).
  3. Builds a Hugging Face `Dataset` (`question`, `answer`, `contexts`) and runs RAGAS with two metrics:
     * **Faithfulness:** Is the AI's comment actually backed up by the `code_snippet` context, or did it hallucinate?
     * **Answer Relevancy:** Does the review answer the actual issue in the code?
  4. Checks the **quality gate**: prints `Mean Faithfulness` and fails the CI/CD job (`sys.exit(1)`) if the score drops below **`0.7`**.
* **Current Code vs. Future Upgrades:**
  * *Current state:* Runs `faithfulness` and `answer_relevancy` and enforces the `< 0.7` exit gate. [`infra/k8s/evaluate-job.yaml`](../infra/k8s/evaluate-job.yaml#L12) currently uses `image: IMAGE_PLACEHOLDER` (replaced during CI/CD builds).
  * *Future upgrade:* Uploading evaluation reports to the `ai-code-reviewer-reports` S3 bucket and logging scores directly to Langfuse can be wired into `scripts/evaluate.py` as a next enhancement.

---

### 1.8 Celery Distributed Task Engine (How Background Jobs Actually Run)
* **Files:** [`services/webhook/worker.py`](../services/webhook/worker.py) & [`services/learner/worker.py`](../services/learner/worker.py)
* **K8s Manifests:** [`infra/k8s/webhook-worker.yaml`](../infra/k8s/webhook-worker.yaml) (`-Q webhook`) & [`infra/k8s/learner-worker.yaml`](../infra/k8s/learner-worker.yaml) (`-Q learning`)
* **In Plain English:** Celery is the engine that lets a fast web server hand off slow work to completely separate background pods via Redis. If a web pod restarts, jobs waiting in Redis don't get wiped out.
* **Real-World Analogy:** A restaurant order-ticket system. Waiters (`webhook`) write the order ticket and clip it to the kitchen wheel (`Redis`). Line cooks (`Celery workers`) pull tickets off the wheel one by one and cook the food (`orchestrator`). Even if a waiter goes home for the night, the orders on the wheel still get cooked.

```
+---------------------------------------------------------------------------------------------------+
|                             CELERY DISTRIBUTED TASK ARCHITECTURE                                  |
|                                                                                                   |
|   [ 1. Producer: webhook FastAPI Pod ]                                                            |
|   Calls: analyze_pr.apply_async(args=[...], queue="webhook")                                      |
|             |                                                                                     |
|             v  Serialized to JSON by Kombu                                                        |
|   +---------------------------------------------------------------------------------------+       |
|   | [ 2. Broker: AWS ElastiCache Redis 7.0 ] (Port 6379)                                  |       |
|   |   List "webhook"   ---> Holds PR review jobs (popped by webhook-worker)               |       |
|   |   List "learning"  ---> Holds PR merge learning jobs (popped by learner-worker)       |       |
|   +---------------------------------------------------------------------------------------+       |
|             |                                                                                     |
|             v  Polled via BRPOP                                                                  |
|   [ 3. Consumer: Celery Worker Pod ]                                                              |
|   Runs: celery -A worker worker --loglevel=info -Q webhook                                        |
|   Executes analyze_pr() -> HTTP POST http://orchestrator:8002/analyze                             |
|             |                                                                                     |
|             v  Result Backend                                                                     |
|   Writes task status ("SUCCESS") to Redis key: celery-task-meta-<task_id>                         |
+---------------------------------------------------------------------------------------------------+
```

#### The 4 Key Ideas Behind Celery
1. **Multi-Queue Routing (`task_routes`):**
   Both `worker.py` files map `"analyze_pr"` $\rightarrow$ `"webhook"` and `"trigger_learning"` $\rightarrow$ `"learning"`. Splitting into two queues guarantees that a flood of merged-PR learning jobs can never delay urgent code reviews on open PRs.
2. **Why Celery Beats FastAPI `BackgroundTasks`:**
   FastAPI's built-in `BackgroundTasks` runs inside the web server pod's memory. If Kubernetes restarts that pod during a deployment or memory spike, every running review disappears forever. With Celery + Redis, tasks live safely outside the web pod and can be scaled across multiple worker pods independently.
3. **Health Checks Without HTTP (`celery inspect ping`):**
   Because Celery workers don't open an HTTP web port, Kubernetes checks their health by running `celery -A worker inspect ping --timeout=10` inside the container every 120 seconds. If a worker freezes, Kubernetes restarts it automatically.
4. **Why JSON Serialization Instead of Pickle:**
   Python's `pickle` format can execute arbitrary Python code if someone injects bad data into Redis. JSON keeps payloads as plain text data only.
5. **Cross-Container Matching Without Sharing Source Files (`name` + `queue`):**
   [`services/webhook/Dockerfile`](../services/webhook/Dockerfile) only copies `services/webhook/`, and [`services/learner/Dockerfile`](../services/learner/Dockerfile) only copies `services/learner/`—the containers share **no Python files**. Instead, `webhook` sends a JSON envelope stamped with `name="trigger_learning"` into Redis list `queue="learning"`, and `learner-worker` (started with `-Q learning`) matches that same string `name="trigger_learning"` inside [`services/learner/worker.py`](../services/learner/worker.py).

#### Current Code vs. Recommended Production Hardening (Celery)
* **Currently in code:** Both `worker.py` files configure `broker=redis_url`, `backend=redis_url`, and `task_routes` using default Celery settings.
* **Recommended Production Hardening (Not Yet Enabled in `worker.py`):**
  * **`app.conf.worker_prefetch_multiplier = 1`:** By default, Celery grabs 4 tasks per worker process ahead of time (`prefetch`). Because AI reviews take 30–45s, one worker could hoard several PRs in memory while another worker pod sits idle. Setting `= 1` ensures fair one-task-at-a-time distribution.
  * **`app.conf.task_acks_late = True`:** By default, Celery marks a job "done/acknowledged" the moment a worker pops it. If an EC2 node dies mid-review, that job is lost. Setting `task_acks_late = True` tells Celery to only acknowledge after `analyze_pr` finishes—so if a pod crashes, Redis re-delivers the task after `visibility_timeout`.
  * **Automatic Retries (`autoretry_for` + `retry_backoff=True`):** Helps automatically survive temporary OpenAI `429` rate limits or brief network blips.

---

## 2. Database, Queue, Migrations & Object Storage

### 2.1 AWS RDS PostgreSQL 15 (Permanent System of Record)
* **Files:** Terraform: [`infra/terraform/main.tf`](../infra/terraform/main.tf#L168-L187) | Secret: [`infra/k8s/secret.yaml`](../infra/k8s/secret.yaml#L17) | Models: [`db/models.py`](../db/models.py)
* **Specs:** `db.t3.micro` | 20GB Storage | PostgreSQL 15 | Port `5432` | DB Name: `codereviewer` | `publicly_accessible = false` | `multi_az = false`.
* **In Plain English:** This is our permanent hard-drive storage. Every Pull Request, every bug the AI finds, and every team coding pattern is stored safely in structured tables here so nothing vanishes when pods restart.
* **Real-World Analogy:** The company's locked steel filing vault. Unlike a whiteboard (Redis), anything written into the vault stays there permanently even if the power goes out.

#### Exact Database Tables ([`db/models.py`](../db/models.py))

```
┌──────────────────────────────────────────────┐
│                 pull_requests                │
├──────────────────┬──────────────┬────────────┤
│ id (PK)          │ UUID         │ Auto-gen   │
│ repo_full_name   │ Text         │ NOT NULL   │
│ pr_number        │ Integer      │ NOT NULL   │
│ head_sha         │ Text         │ NOT NULL   │
│ installation_id  │ BigInteger   │ NOT NULL   │
│ status           │ Text         │ 'pending'  │  --> 'reviewed'
│ created_at       │ TIMESTAMP TZ │ NOW()      │
└──────────────────┴──────────────┴────────────┘
                       │
                       │ Foreign Key (findings.pr_id -> pull_requests.id)
                       ▼
┌──────────────────────────────────────────────┐
│                   findings                   │
├──────────────────┬──────────────┬────────────┤
│ id (PK)          │ UUID         │ Auto-gen   │
│ pr_id (FK)       │ UUID         │ Nullable   │
│ file             │ Text         │ Nullable   │
│ line             │ Integer      │ Nullable   │
│ code_snippet     │ Text         │ Nullable   │
│ severity         │ Text         │ Nullable   │
│ message          │ Text         │ Nullable   │
│ agent            │ Text         │ Nullable   │
│ created_at       │ TIMESTAMP TZ │ NOW()      │
└──────────────────┴──────────────┴────────────┘

┌──────────────────────────────────────────────┐
│                   patterns                   │
├──────────────────┬──────────────┬────────────┤
│ id (PK)          │ UUID         │ Auto-gen   │
│ repo_full_name   │ Text         │ NOT NULL   │
│ pattern_text     │ Text         │ NOT NULL   │
│ agent            │ Text         │ NOT NULL   │
│ frequency        │ Integer      │ Default 1  │
│ updated_at       │ TIMESTAMP TZ │ NOW()      │
├──────────────────┴──────────────┴────────────┤
│ UNIQUE: uq_repo_pattern (repo, pattern_text) │
└──────────────────────────────────────────────┘
```

#### Dummy Example Data (What Rows Actually Look Like After Reviewing PR #42)

**1. `pull_requests`** *(1 row created by `webhook` when commit `6dcb09b5` arrives, updated by `reviewer`)*

| Column            | Example Row (PR #42)                  |
| :---              | :---                                  |
| `id` (PK)         | `c1f7b538-...-8b3401`                 |
| `repo_full_name`  | `octocat/Hello-World`                 |
| `pr_number`       | `42`                                  |
| `head_sha`        | `6dcb09b5...`                         |
| `installation_id` | `9876543`                             |
| `status`          | `reviewed` *(starts as `pending`)*    |
| `created_at`      | `2026-12-02 18:00:01+00`              |

**2. `findings`** *(3 rows saved by `orchestrator`, all linked back to PR #42 via `pr_id`)*

| Column         | Finding #1 (Saved to `patterns`)               | Finding #2 (Saved to `patterns`)          | Finding #3 (Skipped on merge)         |
| :---           | :---                                           | :---                                      | :---                                  |
| `id` (PK)      | `a910e211-...`                                 | `b442c890-...`                            | `d773f104-...`                        |
| `pr_id` (FK)   | `c1f7b538-...-8b3401`                          | `c1f7b538-...-8b3401`                     | `c1f7b538-...-8b3401`                 |
| `file`         | `auth.py`                                      | `api.py`                                  | `utils.py`                            |
| `line`         | `42`                                           | `18`                                      | `7`                                   |
| `code_snippet` | `cursor.execute(f"...{uid}")`                  | `requests.get(url)`                       | `def f(x):`                           |
| `severity`     | `error`                                        | `warning`                                 | `info`                                |
| `message`      | Use parameterized SQL queries to prevent SQLi. | Always pass a `timeout` to HTTP requests. | Rename `f` to a clear snake_case name.|
| `agent`        | `security`                                     | `architecture`                            | `style`                               |
| `created_at`   | `2026-12-02 18:00:19+00`                       | `2026-12-02 18:00:19+00`                  | `2026-12-02 18:00:19+00`              |

**3. `patterns`** *(updated by `learner` **after PR #42 merges** — `info` Finding #3 is skipped, `timeout` frequency bumps `2 -> 3`)*

| Column           | Pattern #1 (New from PR #42)                   | Pattern #2 (Repeat issue: `2 -> 3`)       |
| :---             | :---                                           | :---                                      |
| `id` (PK)        | `e512a001-...`                                 | `f804b322-...`                            |
| `repo_full_name` | `octocat/Hello-World`                          | `octocat/Hello-World`                     |
| `pattern_text`   | Use parameterized SQL queries to prevent SQLi. | Always pass a `timeout` to HTTP requests. |
| `agent`          | `security`                                     | `architecture`                            |
| `frequency`      | `1`                                            | `3`                                       |
| `updated_at`     | `2026-12-02 18:10:05+00`                       | `2026-12-02 18:10:05+00`                  |

**4. `alembic_version`** *(system table tracking the latest applied migration)*

| Column        | Value          |
| :---          | :---           |
| `version_num` | `4acff7d52c5d` |

* **Note on `status` lifecycle in code:** Created as `"pending"` by `webhook`, then updated to `"reviewed"` by `reviewer` once comments are posted to GitHub.

#### Short Purpose of Each Table

| Table | Short Purpose (In Plain English) | Who Writes It? | Who Reads It? |
| :--- | :--- | :--- | :--- |
| **`pull_requests`** | **PR Tracker & Duplicate Blocker.** Stores every incoming GitHub PR (`repo_full_name`, `pr_number`, `head_sha`, `installation_id`) and tracks `status` (`pending` $\rightarrow$ `reviewed`) so the same commit isn't reviewed twice. | • [`webhook`](../services/webhook/main.py) (inserts `pending`)<br>• [`reviewer`](../services/reviewer/main.py) (updates to `reviewed`) | • `webhook` (checks duplicates on `head_sha` & looks up merged PRs)<br>• [`evaluate.py`](../scripts/evaluate.py) (joins for RAGAS eval) |
| **`findings`** | **Raw Bug & AI Comment Log.** Stores every issue spotted by the 4 AI agents (`file`, `line`, `code_snippet`, `severity`, `message`, `agent`) linked to its PR via `pr_id`. | • [`orchestrator`](../services/orchestrator/main.py) (saves all LangGraph findings) | • [`learner`](../services/learner/main.py) (pulls `warning`/`error` findings after merge)<br>• [`evaluate.py`](../scripts/evaluate.py) (grades `code_snippet` vs `message` with RAGAS) |
| **`patterns`** | **Team Memory / Style Handbook.** Stores deduplicated recurring mistakes per repo (`uq_repo_pattern`) with a `frequency` counter, so the Style Agent learns your repo's habits over time. | • [`learner`](../services/learner/main.py) (upserts `frequency + 1` when PRs merge) | • [`orchestrator`](../services/orchestrator/main.py) (reads top 10 patterns into the Style Agent prompt) |
| **`alembic_version`** *(system)* | **Schema Version Bookmark.** Automatically created by Alembic to remember which migration (`fd60e0b17b18` $\rightarrow$ `4acff7d52c5d`) has already been applied. | • [`db-migrate`](../infra/k8s/migration-job.yaml) Job | • Alembic (to avoid re-running old table changes) |

**In 1 Sentence Each:**
* **`pull_requests`** = *"Which PRs/commits came in, and did we finish reviewing them?"*
* **`findings`** = *"Every exact bug and code snippet the AI spotted on each PR."*
* **`patterns`** = *"Which mistakes keep repeating in this repo, so the AI remembers them next time?"*

#### Why Two Separate Tables (`findings` vs. `patterns`)?
Even though both tables store code-review issues, they serve two distinct roles:
1. **Per-PR Raw Log vs. Cross-PR Repo Summary:** `findings` stores every single bug tied to a specific `pr_id`, `file`, `line`, and `code_snippet`. `patterns` has **no** `pr_id`, `file`, or `line`—it stores one deduplicated rule per `(repo_full_name, pattern_text)` (`uq_repo_pattern`) with a `frequency` counter.
2. **Signal vs. Noise:** `orchestrator` writes *all* findings (including `"info"` suggestions and PRs that never get merged) into `findings`. `learner` ([`services/learner/main.py`](../services/learner/main.py#L27-L30)) only promotes `"warning"` and `"error"` findings from **actually merged** PRs into `patterns`.
3. **Fast Prompt Reads:** Every new PR review runs `SELECT pattern_text FROM patterns WHERE repo_full_name = ... ORDER BY frequency DESC LIMIT 10` ([`services/orchestrator/main.py`](../services/orchestrator/main.py#L63-L68))—an instant lookup instead of joining and grouping across all historical `findings` on every request.
4. **RAGAS Auditability:** [`scripts/evaluate.py`](../scripts/evaluate.py#L28-L32) needs raw `findings` rows (`message`, `file`, `code_snippet`) to evaluate faithfulness against the original code.
* **Async Driver (`asyncpg`):** Python services use `postgresql+asyncpg://...` with `create_async_engine(..., pool_pre_ping=True)` (testing connections before reuse so stale sockets don't crash queries).
* **Why Managed RDS Instead of Running Postgres Inside a Pod?** Kubernetes pods are disposable. Running a database inside EKS means dealing with disk mounts, manual backups, and pod rescheduling risks. RDS gives us managed storage, backups, and isolation away from AI worker CPU spikes.
* **Current Code vs. Recommended Production Hardening:**
  * *Current:* Single-AZ `db.t3.micro` (`multi_az = false`, `skip_final_snapshot = true`) placed in VPC subnets with `publicly_accessible = false` and protected by `rds-sg`—ideal for keeping staging/dev costs low. Default SQLAlchemy pool sizes are used (`pool_pre_ping=True`).
  * *Production Hardening:* Enable `multi_az = true`, `skip_final_snapshot = false`, and explicit `pool_size`/`max_overflow` tuning under heavy concurrency.

---

### 2.2 AWS ElastiCache Redis 7.0 (The Fast Waiting Room)
* **Files:** Terraform: [`infra/terraform/main.tf`](../infra/terraform/main.tf#L194-L208) | ConfigMap: [`infra/k8s/configmap.yaml`](../infra/k8s/configmap.yaml#L7)
* **Specs:** `cache.t3.micro` | Single Node (`num_cache_nodes = 1`) | Redis 7.0 | Port `6379` | `default.redis7` parameter group.
* **In Plain English:** Redis is an ultra-fast, in-memory waiting room sitting between `webhook` and the background Celery workers. When 10 webhooks arrive at once, `webhook` scribbles 10 small JSON job tickets into Redis in less than a millisecond each and replies to GitHub right away.
* **Real-World Analogy:** A dry-erase whiteboard hanging between the front desk and the back room. Writing a quick note takes half a second, and workers wipe notes off the board as they finish them—way faster than unlocking the steel filing vault (PostgreSQL) just to pass a temporary sticky note.

```
+---------------------------------------------------------------------------------------------------+
|                                  AWS ELASTICACHE REDIS 7.0 (PORT 6379)                            |
|                                                                                                   |
|   [ Producer: webhook:8001 ]                                          [ Consumer: webhook-worker ]|
|   FastAPI POST /events                                                Celery Worker Daemon        |
|   Calls: analyze_pr.apply_async(...)                                  Issues: BRPOP webhook       |
|             |                                                                      ^              |
|      LPUSH  | (< 1ms TCP Push)                                         Atomic Pop  |              |
|             v                                                                      |              |
|   +---------------------------------------------------------------------------------------+       |
|   | Redis List Key: "webhook"                                                             |       |
|   | [ {"task": "analyze_pr", "id": "uuid-1", "args": [pr_id, 42, "octo/app", ...]} ]      |       |
|   +---------------------------------------------------------------------------------------+       |
|                                                                                                   |
|   [ Producer: webhook:8001 ]                                          [ Consumer: learner-worker ]|
|   PR Merged Handler                                                   Celery Worker Daemon        |
|   Calls: trigger_learning.apply_async(...)                            Issues: BRPOP learning      |
|             |                                                                      ^              |
|      LPUSH  | (< 1ms TCP Push)                                         Atomic Pop  |              |
|             v                                                                      |              |
|   +---------------------------------------------------------------------------------------+       |
|   | Redis List Key: "learning"                                                            |       |
|   | [ {"task": "trigger_learning", "id": "uuid-2", "args": ["octo/app", "pr-uuid"]} ]     |       |
|   +---------------------------------------------------------------------------------------+       |
|                                                                                                   |
|   +---------------------------------------------------------------------------------------+       |
|   | Redis String Keys: "celery-task-meta-<uuid>"                                          |       |
|   | Stores task execution state ("SUCCESS", "FAILURE", result, timestamp)                 |       |
|   +---------------------------------------------------------------------------------------+       |
+---------------------------------------------------------------------------------------------------+
```

#### A. What Redis Actually Stores
1. **Two FIFO Task Queues (Redis `List` keys):**
   * **`webhook`:** Holds pending PR code reviews (`analyze_pr`).
   * **`learning`:** Holds post-merge learning jobs (`trigger_learning`).
2. **The JSON Message Inside the List:**
   Kombu (Celery's messaging library) wraps your Python arguments into a JSON envelope with headers (`task`, `id`, `retries`), routing info (`routing_key: "webhook"`), and the encoded `body` (`[pr_id, pr_number, repo_full_name, head_sha, installation_id]`).
3. **Result Metadata (`celery-task-meta-<task_id>`):**
   Because `backend=redis_url` is set in both `worker.py` files, Celery stores completion status (`SUCCESS` / `FAILURE` and date) in Redis String keys.

#### B. Why Need Both Redis and PostgreSQL? (In Plain English)

They solve **two completely different problems**: **Redis** is a fast temporary **to-do list in RAM** (`< 1ms`), while **PostgreSQL** is a permanent **record book on SSD disk**.

##### 1. Why Not Use ONLY PostgreSQL? (What "Constantly Poll (`SELECT ... FOR UPDATE`)" Means)
Imagine you deleted Redis and instead made a `jobs` table in PostgreSQL (`status = 'queued'`):
* **Polling:** PostgreSQL doesn't automatically call your Python workers when a new row is added. So your workers have to keep asking over and over: *"Hey Postgres, any new jobs yet?"* (1 second later) *"Any now?"*
* **Row Locks:** Because `webhook-worker` runs **2 replicas**, two workers might ask at the exact same millisecond and see the same PR. To avoid reviewing one PR twice, a worker must run `SELECT ... FOR UPDATE` to lock the row while claiming it—making workers wait behind each other.
* **Disk Writes & Table Bloat ("Dead Rows"):** Every background job forces 3 disk steps (`INSERT` queued $\rightarrow$ lock & `UPDATE` processing $\rightarrow$ `UPDATE`/`DELETE` done). In PostgreSQL, updating or deleting a row doesn't erase the old copy immediately—it marks it as a **"dead row"** and writes a new copy beside it. A busy queue table fills up with dead rows, slowing scans and forcing Postgres's `Autovacuum` cleaner to burn CPU on the exact same `db.t3.micro` database that `webhook`, `orchestrator`, and `reviewer` need for live requests.

##### 2. How Redis `BRPOP` Fixes All of That (Like a Quiet Doorbell)
1. A Celery worker sends **`BRPOP webhook`** once and goes quiet—no spam polling, no wasted CPU.
2. The exact millisecond [`services/webhook/main.py`](../services/webhook/main.py#L116-L119) pushes a ticket (`LPUSH`), Redis **wakes up one waiting worker** and hands it the ticket in **< 1ms** straight from **RAM**.
3. Redis runs commands one-by-one in order and automatically pops the item off the list—two workers can **never** grab the same PR, with **zero** row locks and **zero** dead rows left behind. *(Plus Celery supports Redis natively out of the box, not PostgreSQL.)*

##### 3. Why Not Use ONLY Redis (Skip PostgreSQL)?
* **Memory limit (`0.5 GB` vs `20 GB`):** `cache.t3.micro` only gives `0.5 GB` RAM (vs `20 GB` SSD on RDS). Months of PRs, findings, and code snippets would fill Redis RAM fast.
* **Relational queries & durability:** Single-node Redis in RAM isn't meant as a permanent system of record, and Redis can't cleanly run SQL joins ([`scripts/evaluate.py`](../scripts/evaluate.py#L27-L33)), foreign keys (`findings.pr_id -> pull_requests.id`), or atomic upserts (`ON CONFLICT DO UPDATE` in [`services/learner/main.py`](../services/learner/main.py#L47-L50)).

##### 4. Other Key Redis Benefits
* **Traffic Burst Buffer ("Shock Absorber"):** If 20 developers push commits simultaneously, 20 tiny job tickets (~20 KB total) wait cleanly in Redis while workers drain them steadily without overwhelming OpenAI rate limits.
* **Survives Pod Restarts:** Unlike an in-memory `asyncio.Queue` or FastAPI `BackgroundTasks` inside a pod's RAM, tasks in ElastiCache stay safe even when Kubernetes restarts or replaces your `webhook` pods right after returning `200 OK` to GitHub.

#### C. How Microservices Connect to Redis
* **Connection URI ([`infra/k8s/configmap.yaml`](../infra/k8s/configmap.yaml#L7)):**
  `redis://ai-code-reviewer-redis.khmhzg.0001.use1.cache.amazonaws.com:6379/0`
  *(TCP scheme `redis://`, private ElastiCache DNS endpoint, port `6379`, database index `0`).*
* **Wire Protocol & Driver Stack:** Python uses `celery` $\rightarrow$ `kombu` $\rightarrow$ `redis-py` speaking **RESP** (REdis Serialization Protocol) over TCP.
* **Blocking Pop (`BRPOP`) Instead of Busy Polling:** Workers don't spam Redis thousands of times a second asking "any jobs yet?". With `BRPOP`, Redis holds the socket quietly open and pushes the task to the worker the microsecond it arrives.

#### D. Current Code vs. Recommended Production Hardening (Redis)
* **Currently in code:** Uses AWS `default.redis7` parameter group on `cache.t3.micro` locked down inside VPC CIDR `10.0.0.0/16` via `redis-sg`.
* **Recommended Production Hardening (Not Yet Enabled):**
  * **Set `maxmemory-policy: noeviction`:** Cache eviction policies like `allkeys-lru` can silently delete queued PR jobs if RAM ever fills up; `noeviction` fails loudly instead of silently dropping tasks.
  * **TCP Keepalives & Queue Monitoring:** Enable explicit `socket_keepalive` options to prevent idle NAT/firewall socket drops, and alert if `LLEN webhook` backs up past threshold.

---

### 2.3 Alembic Schema Migrations (Safe Database Upgrades)
* **Files:** Config: [`db/alembic.ini`](../db/alembic.ini) | Runner: [`db/migrations/env.py`](../db/migrations/env.py) | K8s Job: [`infra/k8s/migration-job.yaml`](../infra/k8s/migration-job.yaml)
* **Migration History:** [`fd60e0b17b18_initial_schema.py`](../db/migrations/versions/fd60e0b17b18_initial_schema.py) $\rightarrow$ [`4acff7d52c5d_add_code_snippet_to_findings.py`](../db/migrations/versions/4acff7d52c5d_add_code_snippet_to_findings.py)
* **In Plain English:** Alembic is Git version control for your PostgreSQL tables. Every time you add a table or a new column, Alembic records the exact step so your cloud database stays perfectly in sync with your Python code.
* **Real-World Analogy:** Step-by-step architectural remodeling blueprints. Before new tenants move in, the builders follow Blueprint #1, then Blueprint #2, and check off each completed floor on a clipboard (`alembic_version` table).
* **How It Works:**
  1. Migration #1 (`fd60e0b17b18`) creates `patterns`, `pull_requests`, and `findings`.
  2. Migration #2 (`4acff7d52c5d`) adds the `code_snippet` column to `findings` for RAGAS evaluation.
  3. `db/migrations/env.py` reads `DATABASE_URL` from environment variables and runs async SQLAlchemy migrations (`asyncio.run(run_async_migrations())`).
* **What Happens If We Don't Use It?** New Python pods boot up, try to insert into a new column like `code_snippet`, and crash instantly with `UndefinedColumn`.

---

### 2.4 AWS S3 Object Storage (`ai-code-reviewer-reports-<AWS_ACCOUNT_ID>`)
* **Files:** [`infra/terraform/main.tf`](../infra/terraform/main.tf#L324-L331)
* **In Plain English:** A cloud hard-drive bucket reserved for storing large reports and files (like future evaluation summaries or HTML artifacts) so you don't clog up your relational PostgreSQL database.
* **Real-World Analogy:** An off-site warehouse for bulky boxes so your office filing cabinet stays fast and tidy.
* **Current Code vs. Recommended Production Hardening:**
  * *Current:* Terraform provisions the `ai-code-reviewer-reports-${data.aws_caller_identity.current.account_id}` S3 bucket (`aws_s3_bucket.reports`), suffixed with the 12-digit AWS Account ID because S3 bucket names are globally unique across all AWS accounts (prevents `409 BucketAlreadyExists`).
  * *Production Hardening (Not Yet Added):* Add an explicit `aws_s3_bucket_public_access_block` resource, server-side encryption config, and lifecycle expiration rules in Terraform before storing sensitive production artifacts.

---

## 3. Kubernetes Orchestration Layer (`infra/k8s/`)

#### How Do These 13 `.yaml` Files Actually Execute on AWS EKS?
`.yaml` files are blueprints, not runnable scripts—**Kubernetes executes them** when sent via `kubectl apply`:
1. **`kubectl apply`** sends the YAML to the **EKS Control Plane** (`etcd` + Scheduler).
2. **`kubelet` on each EC2 node** pulls the Docker images from ECR, injects `app-config`/`app-secrets`, and starts containers via `containerd`.

**Startup Order (Initial Setup from CLI):**
1. **Settings & Secrets first:** `kubectl apply -f infra/k8s/configmap.yaml` and `secret.yaml` (stores env vars in `etcd`; no Pods start yet).
2. **Database tables once:** `kubectl apply -f infra/k8s/migration-job.yaml` (runs `alembic upgrade head` in 1 temporary container and stops).
3. **Services, Workers, Ingress & HPA:** Apply `gateway.yaml`, `webhook.yaml`, `webhook-worker.yaml`, `orchestrator.yaml`, `reviewer.yaml`, `learner.yaml`, `learner-worker.yaml`, `ingress.yaml`, and `hpa.yaml` (launches **13 always-running Pods** across your EC2 nodes).
4. **Skip raw `evaluate-job.yaml` during bulk apply:** Because [`evaluate-job.yaml`](../infra/k8s/evaluate-job.yaml#L12) uses `image: IMAGE_PLACEHOLDER`, it is executed on demand/weekly by [`.github/workflows/evaluate.yml`](../.github/workflows/evaluate.yml) via `sed ... | kubectl apply -f -`.

**Ongoing Code Updates (GitHub Actions):** Once running, [`.github/workflows/service-ci.yml`](../.github/workflows/service-ci.yml) logs into EKS using OIDC (`aws eks update-kubeconfig`), pushes a new image to ECR, and runs `kubectl set image deployment/$SERVICE ...` to roll out new code without touching YAML files manually.

#### How `.github/workflows/service-ci.yml` Actually Works Under the Hood
* **No `import` Statements Needed:** GitHub Actions is a declarative YAML specification executed by GitHub's runner engine:
  * **`- uses: actions/checkout@v4`:** Downloads GitHub's official checkout plugin onto a fresh `ubuntu-latest` VM and clones your repository at the triggering commit using built-in runner context (`github.repository`, `github.ref`, `$GITHUB_SHA`) and a temporary automatic `GITHUB_TOKEN` (scoped by `permissions: contents: read`).
  * **`inputs` & `required: true`:** Thin per-service callers ([`gateway.yml`](../.github/workflows/gateway.yml), [`webhook.yml`](../.github/workflows/webhook.yml), [`orchestrator.yml`](../.github/workflows/orchestrator.yml), [`reviewer.yml`](../.github/workflows/reviewer.yml), [`learner.yml`](../.github/workflows/learner.yml)) call `service-ci.yml` via `on: workflow_call`. Marking `service` as `required: true` blocks callers that omit `with: service: ...`, whereas optional `extra_deployment` (`default: ""`) updates companion Celery workers (`webhook-worker`, `learner-worker`).
  * **`secrets` & `secrets: inherit`:** `AWS_ROLE_ARN`, `AWS_ACCOUNT_ID`, and `EKS_CLUSTER_NAME` live encrypted in **Repo Settings $\rightarrow$ Secrets and variables $\rightarrow$ Actions** and are forwarded down by `secrets: inherit`.
* **Three Sequential Jobs (`test` $\rightarrow$ `build-and-push` $\rightarrow$ `deploy`):**
  1. **`test` (PRs + Pushes):** Checks out code, sets up Python `3.11`, installs `requirements.txt`, and runs `pytest` if `services/<service>/tests` exists.
  2. **`build-and-push` (`main` pushes only):** Logs AWS CLI/SDK in via short-lived OIDC (`aws-actions/configure-aws-credentials@v4`), then runs **`aws-actions/amazon-ecr-login@v2`** to fetch a temporary 12-hour Docker registry password and execute `docker login` against `<AWS_ACCOUNT_ID>.dkr.ecr.us-east-1.amazonaws.com` (needed because IAM credentials alone do not log in the `docker` daemon). Builds 1 image from repo root `.` (`-f ./services/$SERVICE/Dockerfile .`) tagged `$GITHUB_SHA`, runs `docker tag` to attach `:latest` without rebuilding, and runs `docker push` twice (layers upload once; `:latest` updates the pointer).
  3. **`deploy` (`main` pushes only — repeats `if:` guard):** Because each job starts a fresh VM (and GitHub skips upstream dependencies without automatically skipping downstream `needs:` jobs), `deploy` repeats the `push` + `main` condition, re-authenticates via OIDC, runs **`aws eks update-kubeconfig`** (writing EKS's API HTTPS endpoint, TLS CA cert, and `aws eks get-token` helper into `~/.kube/config`, authorized in AWS by Terraform's EKS `access_entries`), and runs `kubectl set image` on `deployment/$SERVICE` (plus `deployment/$EXTRA_DEPLOYMENT` if set).

---

### 3.1 `ConfigMap` (`app-config`) & `Secret` (`app-secrets`)
* **Files:** [`infra/k8s/configmap.yaml`](../infra/k8s/configmap.yaml) | [`infra/k8s/secret.yaml`](../infra/k8s/secret.yaml)
* **In Plain English:** Separates settings (`ConfigMap`: Redis URL, Langfuse host, internal service URLs) and passwords/keys (`Secret`: `DATABASE_URL`, `OPENAI_API_KEY`, `GITHUB_WEBHOOK_SECRET`, `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, Langfuse keys) out of your Python code so they get injected cleanly as environment variables at runtime.
* **Real-World Analogy:** An office phone directory (`ConfigMap`) vs. your private security keycard (`Secret`).
* **What Happens If We Don't Use It?** Secrets get accidentally committed to GitHub or baked into Docker images, and changing one URL requires rebuilding every container image.

---

### 3.2 Database Migration `Job` (`db-migrate`)
* **Files:** [`infra/k8s/migration-job.yaml`](../infra/k8s/migration-job.yaml)
* **Specs:** `batch/v1` Job | `restartPolicy: Never` | `backoffLimit: 3` | Reuses `webhook:latest` image with `workingDir: /db`.
* **Command:** `alembic -c /db/alembic.ini upgrade head`
* **In Plain English:** A one-time Kubernetes task that updates the PostgreSQL tables **before** your app pods roll out—then shuts down cleanly once finished.
* **Why a Separate Job Instead of App Startup?** If 2 or 4 app pods all tried to run `alembic upgrade head` at the exact same millisecond on startup, they would fight over table locks in PostgreSQL and crash-loop.

---

### 3.3 AWS ALB Ingress (`gateway-ingress`)
* **Files:** [`infra/k8s/ingress.yaml`](../infra/k8s/ingress.yaml)
* **Specs:** `ingressClassName: alb` | `scheme: internet-facing` | `target-type: ip` | Port `80` $\rightarrow$ `gateway:8000` | Health Check: `/health`.
* **In Plain English:** This tells AWS to create one public-facing Application Load Balancer (ALB) on the internet and send all incoming traffic straight to your `gateway` pods.
* **Why `target-type: ip`?** Instead of sending traffic to an EC2 node first and bouncing it across nodes (`instance` mode), AWS sends packets **directly to the Pod's own VPC IP address**, cutting out an extra network hop.
* **Why ALB Alone (No NGINX Controller)?** We use the AWS Load Balancer Controller directly (`ingressClassName: alb`) rather than stacking an NGINX Ingress inside the cluster—saving RAM/CPU on our `t3.small` nodes and simplifying debugging.

---

### 3.4 Internal `ClusterIP` Services (and Commented-Out `gateway-lb`)
* **Files:** [`gateway.yaml`](../infra/k8s/gateway.yaml) | [`webhook.yaml`](../infra/k8s/webhook.yaml) | [`orchestrator.yaml`](../infra/k8s/orchestrator.yaml) | [`reviewer.yaml`](../infra/k8s/reviewer.yaml) | [`learner.yaml`](../infra/k8s/learner.yaml)
* **In Plain English:** Pods die and get new IP addresses all the time. A `ClusterIP` Service gives each microservice a **permanent internal phone number (DNS name)** like `http://orchestrator:8002` or `http://webhook:8001` that never changes inside the cluster.
* **About `gateway-lb` in [`infra/k8s/gateway.yaml`](../infra/k8s/gateway.yaml#L172-L198):** `gateway.yaml` originally included a `type: LoadBalancer` testing service (`gateway-lb`) alongside the `ClusterIP` service. Running both alongside `gateway-ingress` provisions **two AWS load balancers (double billing)**, so `gateway-lb` is now safely **commented out** for testing-only use.

---

### 3.5 Horizontal Pod Autoscaler (`orchestrator-hpa`)
* **Files:** [`infra/k8s/hpa.yaml`](../infra/k8s/hpa.yaml)
* **Specs:** Targets `Deployment/orchestrator` | Min: `2` | Max: `6` | Trigger: `70%` average CPU utilization.
* **In Plain English:** Automatically adds more `orchestrator` pods (up to 6) when heavy PR traffic spikes CPU past 70% of requested capacity, then scales back down to 2 when things quiet down so you don't waste money.
* **Pods vs. EC2 Machines (Important Distinction):**
  * **One `t3.small` EC2 node (`2 vCPU / 2 GiB RAM`, ~`1.37 GiB` allocatable) holds ~4–5 microservice Pods** (at `200m CPU / 256Mi RAM` requests, max 11 pods/node including DaemonSets).
  * `hpa.yaml` **only scales Pods**, not EC2 machines—the Kubernetes Scheduler places new Pods onto existing EC2 nodes if space is free. If all nodes fill up, extra Pods stay `Pending` unless an in-cluster Node Autoscaler (**Cluster Autoscaler** or **Karpenter**) is installed (see [Section 4.2](#42-aws-eks-cluster-v132--managed-node-group)).
* **How Kubernetes Computes Desired Replicas:**
  $$\text{Desired Replicas} = \left\lceil \text{Current Replicas} \times \left( \frac{\text{Current CPU}}{\text{Target CPU (70\%)}} \right) \right\rceil$$

---

### 3.6 Liveness & Readiness Probes (Self-Healing Health Checks)
* **Where:** Every Deployment manifest in [`infra/k8s/`](../infra/k8s/).
* **In Plain English:**
  * **Readiness Probe (`/health`, starts after 5s, runs every 10s):** *"Is this pod finished booting and ready for traffic?"* While Python is loading libraries, Kubernetes holds traffic back so users never hit half-booted pods (`502 Bad Gateway`).
  * **Liveness Probe (`/health` every 30s, or `celery inspect ping` every 120s):** *"Is this pod frozen or deadlocked?"* If a pod stops answering, Kubernetes kills and replaces it automatically.

---

### 3.7 Resource Requests & Limits
* **Where:** Every container spec in [`infra/k8s/`](../infra/k8s/) (`requests`: `200m` CPU / `256Mi` RAM; `limits`: `500m` CPU / `512Mi` RAM).
* **In Plain English:**
  * **`requests` (Reserved Floor):** Tells Kubernetes not to squeeze a pod onto an EC2 server unless that server genuinely has `200m` CPU and `256Mi` RAM free. (Also used by HPA to calculate `% CPU`).
  * **`limits` (Hard Ceiling):** Protects neighboring pods. If one buggy container leaks memory past `512Mi`, Linux kills (`OOMKilled`, Exit 137) just that container instead of crashing the whole EC2 node.

---

## 4. AWS Cloud Infrastructure Layer (`infra/terraform/`)

### 4.1 AWS VPC (`10.0.0.0/16`) & Subnets
* **Files:** [`infra/terraform/main.tf`](../infra/terraform/main.tf#L16-L43)
* **Specs:** CIDR `10.0.0.0/16` | 2 Availability Zones (`us-east-1a`, `us-east-1b`) | Public Subnets: `10.0.1.0/24`, `10.0.2.0/24` (tagged `kubernetes.io/role/elb = "1"`).
* **In Plain English:** Your private, fenced-off slice of the AWS network spanning two separate datacenters (AZs) so an outage in one datacenter won't kill your cluster—and required by AWS before creating an ALB.
* **Smart Budget Trade-off (`enable_nat_gateway = false`):** Instead of creating NAT Gateways (which cost ~$35/month per AZ = ~$70/month even when idle), Terraform uses public subnets for nodes + tight Security Groups, while setting `publicly_accessible = false` on RDS.
* **Production Hardening Note:** For strict enterprise production later, you can enable private subnets + NAT Gateways so worker nodes and databases sit on non-routable private subnets (`10.0.10.0/24`, `10.0.20.0/24`).

---

### 4.2 AWS EKS Cluster (v1.32) & Managed Node Group
* **Files:** [`infra/terraform/main.tf`](../infra/terraform/main.tf#L45-L105)
* **Specs:** Kubernetes `1.32` | Managed Node Group: `t3.small` (min `2`, desired `3`, max `5` — AWS Free Plan eligible) | Access Entry for GitHub Actions CI/CD IAM role (`AmazonEKSClusterAdminPolicy`).
* **In Plain English:** AWS runs the Kubernetes brain (control plane) for you, while 3 EC2 `t3.small` servers (2 vCPUs, 2 GiB RAM each, ~1.37 GiB allocatable) run `kubelet` and register themselves with EKS as your worker nodes. (RAM headroom is tight on 3 nodes; bump `desired_size = 4` or switch to `2x m7i-flex.large` if adding Prometheus/Grafana or heavy HPA scaling.)
* **How `min_size` / `max_size` Works (Terraform Never Runs at Runtime):**
  * Terraform creates an AWS Auto Scaling Group (ASG) with limits `2–5` (starting at `3`), then goes to sleep—**Kubernetes never talks to Terraform**.
  * Setting `max_size = 5` alone does *not* auto-scale EC2 nodes by itself. To scale EC2 nodes automatically when HPA creates `Pending` Pods, you install **Cluster Autoscaler** (or **Karpenter**) inside EKS with IAM permissions so Kubernetes talks **directly to AWS Auto Scaling APIs** (the exact same pattern `aws_iam_policy.lbc` uses for ALBs).
* **Why Managed EKS?** Running Kubernetes manually on raw EC2 means managing `etcd`, TLS certificates, control-plane upgrades, and node bootstrapping yourself.

---

### 4.3 Security Groups (`rds-sg`, `redis-sg`)
* **Files:** [`infra/terraform/main.tf`](../infra/terraform/main.tf#L107-L161)
* **In Plain English:** Virtual firewalls wrapped directly around your database and Redis cache.
  * **`ingress` (Who can call IN):** `rds-sg` opens **only port `5432`** and `redis-sg` opens **only port `6379`**, strictly from VPC CIDR `10.0.0.0/16` (your EKS Pods and Jobs). Public internet callers are blocked.
  * **`egress` (`0.0.0.0/0`, protocol `"-1"`):** Allows all outbound traffic (standard Terraform boilerplate since Terraform removes AWS's default outbound rule if omitted).
* **Why RDS Doesn't Actually Need Public Egress:**
  * AWS Security Groups are **stateful**: when an EKS Pod opens an allowed `ingress` connection to port `5432`, AWS automatically allows the SQL reply packets back to that Pod even without an `egress` rule.
  * Because RDS also has `publicly_accessible = false` and no NAT Gateway, it couldn't reach the public internet anyway—only **EKS Worker Nodes / Pods** genuinely need `0.0.0.0/0` outbound egress to call OpenAI, GitHub, and Langfuse.
  * *Production Hardening:* In strict compliance audits, you can remove `egress` on `rds-sg`/`redis-sg` or restrict its `cidr_blocks` to `["10.0.0.0/16"]`.
* **What Happens If We Don't Use It?** Publicly open databases get scanned and brute-forced by bots within minutes.

---

### 4.4 AWS ECR (6 Private Container Registries)
* **Files:** [`infra/terraform/main.tf`](../infra/terraform/main.tf#L262-L320)
* **Specs:** 6 private Docker registries (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`, `evaluate`) with `image_tag_mutability = "MUTABLE"` and `force_delete = true`.
* **In Plain English:** Private AWS warehouses storing your custom Docker images right inside `us-east-1` so EKS pods can pull them fast without hitting public Docker Hub rate limits (`ImagePullBackOff`).
* **Production Hardening Note:** Add `aws_ecr_lifecycle_policy` to auto-delete old untagged images and enable `scan_on_push = true` for vulnerability scanning.

---

### 4.5 IAM Policy for AWS Load Balancer Controller
* **Files:** [`infra/terraform/main.tf`](../infra/terraform/main.tf#L210-L252)
* **In Plain English:** Kubernetes pods inside EKS can't automatically talk to the AWS API to create real Load Balancers unless AWS IAM gives them permission. `aws_iam_policy.lbc` grants `elasticloadbalancing:*`, `ec2:*` (Security Groups/Tags), `acm:*`, `wafv2:*`, and `shield:*` permissions.
* **Current Code vs. Production Hardening:**
  * *Current:* Attaches `aws_iam_policy.lbc` directly to the EKS Managed Node Group's IAM role (`module.eks.eks_managed_node_groups["default"].iam_role_name`).
  * *Production Hardening:* Switch to **IRSA (IAM Roles for Service Accounts)** via OIDC so *only* the `aws-load-balancer-controller` pod gets ALB permissions instead of every pod running on that EC2 node.

---

## 5. Monitoring, Tracing & Security

### 5.1 Prometheus & `prometheus-fastapi-instrumentator`
* **Where:** Enabled in `gateway`, `webhook`, `orchestrator`, `reviewer`, and `learner` FastAPI apps, paired with `prometheus.io/scrape: "true"` pod annotations.
* **In Plain English:** Automatically adds a `/metrics` page to every web microservice tracking request counts, error rates (4xx/5xx), and response speeds—so you spot slowdowns or outages before users complain.

### 5.2 Langfuse LLM Observability
* **Files:** [`services/orchestrator/graph.py`](../services/orchestrator/graph.py#L5-L8) | [`infra/k8s/configmap.yaml`](../infra/k8s/configmap.yaml#L6)
* **In Plain English:** `orchestrator` uses `from langfuse.openai import OpenAI` instead of the standard OpenAI client. Every AI call is automatically traced—showing exact prompts, token counts, latency per agent, and OpenAI spend per PR.

### 5.3 GitHub App & Webhook Security
* **In Plain English:** Combines two protections:
  1. **Incoming Security (`gateway`):** Verifies `X-hub-Signature-256` with `GITHUB_WEBHOOK_SECRET` before accepting any event.
  2. **Outgoing Security (`orchestrator` & `reviewer`):** Uses short-lived 1-hour GitHub App tokens signed by an RSA 2048-bit private key instead of long-lived personal access tokens (PATs).

---

## 6. Quick Reference Cheat Sheet

| # | Component | Layer | Plain-English Mission | What Breaks Without It |
|---|---|---|---|---|
| 1 | **`gateway`** | App | Verifies GitHub HMAC-SHA256 signature (`:8000`) | Anyone can spam fake PRs & burn your OpenAI budget. |
| 2 | **`webhook`** | App | Deduplicates PR, saves to RDS, queues to Redis (`:8001`) | GitHub times out after 10s (`504`) & disables webhook. |
| 3 | **`webhook-worker`** | App | Pulls `webhook` jobs from Redis, calls Orchestrator | Web API threads freeze waiting 30–45s on OpenAI. |
| 4 | **`orchestrator`** | App | Runs 4 parallel agents (`gpt-4o-mini`) + saves findings (`:8002`) | One giant prompt loses focus & runs 4x slower. |
| 5 | **`reviewer`** | App | Posts PR review comments on GitHub + marks `reviewed` (`:8003`) | Findings sit in DB; nothing ever gets posted on GitHub. |
| 6 | **`learner` + worker** | App | Turns merged PR findings into reusable `patterns` (`:8004`) | Bot never adapts to your team's real codebase habits. |
| 7 | **`evaluate` Job** | App | Checks faithfulness & relevancy via RAGAS (gate `>= 0.7`) | Prompt changes silently increase hallucinations. |
| 8 | **Celery Engine** | Queue | Routes `analyze_pr` & `trigger_learning` to worker pods | In-process background tasks get wiped on pod restarts. |
| 9 | **PostgreSQL 15** | Data | Stores `pull_requests`, `findings`, `patterns` (`:5432`) | Pod restarts wipe all PR history & learned patterns. |
| 10 | **Redis 7.0** | Broker | Sub-millisecond RAM queues (`webhook`, `learning`) (`:6379`) | Polling Postgres as a queue locks tables & bloats disk. |
| 11 | **Alembic** | Schema | Version-controls DB tables (`db/alembic.ini`) | Code crashes querying missing columns (`UndefinedColumn`). |
| 12 | **S3 Bucket** | Storage | Dedicated bucket for reports/artifacts | Large evaluation files bloat your relational database. |
| 13 | **ConfigMap & Secret** | K8s | Injects config & secrets as env vars at runtime | Passwords leaked in Git; rebuild required per change. |
| 14 | **Migration `Job`** | K8s | Runs `alembic upgrade head` safely before rollout | Multiple app replicas deadlock migrating at once. |
| 15 | **Ingress (ALB)** | K8s Net | Public AWS ALB routing `/` $\rightarrow$ `gateway:8000` | External GitHub webhooks can't reach private pods. |
| 16 | **ClusterIP Services** | K8s Net | Permanent internal DNS names for pods | Pod restarts change IPs and break service calls. |
| 17 | **HPA** | K8s Scale | Autoscales `orchestrator` 2–6 pods at 70% CPU | Reviews queue up at peak or idle pods waste money. |
| 18 | **Probes** | K8s Health | Delays traffic until boot; restarts hung pods | Users hit unready pods (`502`); deadlocked pods stay stuck. |
| 19 | **Requests & Limits** | K8s Stability | Reserves node space & caps runaway memory | One memory leak crashes the entire EC2 node. |
| 20 | **AWS VPC** | Cloud Net | `10.0.0.0/16` across 2 AZs (no NAT GW to save ~$70/mo) | AWS refuses EKS, RDS, and ALB creation without it. |
| 21 | **AWS EKS (v1.32)** | Cloud Compute | Managed K8s control plane + 3x `t3.small` nodes (Free Plan eligible) | Huge manual burden running K8s masters on raw EC2. |
| 22 | **Security Groups** | Cloud Sec | Locks RDS (`5432`) & Redis (`6379`) inside VPC CIDR | Internet bots scan and attack exposed DB ports. |
| 23 | **AWS ECR (x6)** | Registry | Private in-region Docker repos per service | Docker Hub pull rate limits (`ImagePullBackOff`). |
| 24 | **LBC IAM Policy** | Cloud IAM | Lets EKS create/update AWS ALBs & target groups | Ingress fails with `AccessDenied` creating the ALB. |
| 25 | **Prometheus** | Monitoring | Exposes `/metrics` across all FastAPI services | Flying blind during traffic spikes or `5xx` outages. |
| 26 | **Langfuse** | LLM Trace | Traces prompts, tokens, agent latency, and cost | OpenAI bill spikes with zero clue which agent caused it. |
