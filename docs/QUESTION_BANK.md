# AI Code Reviewer: Complete Interview Question Bank

This file contains **all 144 interview questions** across your entire project—covering end-to-end architecture, microservices, Redis/Celery, PostgreSQL/Alembic, LangGraph AI agents, RAGAS evaluation, Kubernetes, Dockerfiles, Terraform, GitHub Actions CI/CD, production failure scenarios ("Break-It" questions), and System Design.

For **every single question**, you get:
1. **Detailed Explanation:** Plain-English, step-by-step breakdown of **how your repo actually works**, **why it is designed that way**, and **what breaks or changes at scale**.
2. **Lines to Tell the Interviewer:** Natural, conversational sentences you can speak out loud in an interview (100% honest to your codebase).

*(See also: [SYSTEM_COMPONENTS.md](./SYSTEM_COMPONENTS.md) and [INTERVIEW_AND_RESUME_GUIDE.md](./INTERVIEW_AND_RESUME_GUIDE.md).)*

---

# Part 1: Architecture, System Design & Component Questions (Q1–Q70)

## 1. Project Overview & System Design

### Q1. Can you walk me through your AI Code Reviewer project end to end?
* **Detailed Explanation:** Think of the platform as **two asynchronous pipelines** built out of 5 FastAPI microservices and 2 Celery worker deployments inside AWS EKS:
  1. **Pipeline A — PR Review Flow (`opened` / `reopened` / `synchronize`):**
     * A developer opens or pushes to a Pull Request, and GitHub sends a JSON webhook (metadata only, **not** the git diff) to your public **AWS ALB** on port `80` ([`ingress.yaml`](../infra/k8s/ingress.yaml)).
     * The ALB forwards the request straight to [`gateway`](../services/gateway/main.py) (`:8000`), which reads raw bytes, checks the `X-hub-Signature-256` HMAC signature, and forwards the payload to [`webhook`](../services/webhook/main.py) (`:8001`).
     * `webhook` checks PostgreSQL (`pull_requests`) for duplicate `(repo_full_name, pr_number, head_sha)`, inserts a `"pending"` row, pushes 5 tiny IDs (`pr_id`, `pr_number`, `repo_full_name`, `head_sha`, `installation_id`) into the Redis `"webhook"` list, and immediately returns `202 Accepted` (`gateway` returns `200 OK` to GitHub).
     * In the background, `webhook-worker` pulls that job from Redis via `BRPOP` and calls [`orchestrator`](../services/orchestrator/main.py) (`:8002/analyze`). `orchestrator` generates a GitHub App installation token, downloads the real git diff (`fetch_diff`), loads the repo's top 10 past team habits from RDS (`patterns`), runs 4 parallel LangGraph agents (`static_analysis`, `security`, `style`, `architecture`) on `gpt-4o-mini`, deduplicates in `merge_node`, saves rows into `findings`, and forwards the results to [`reviewer`](../services/reviewer/main.py) (`:8003/post-review`).
     * `reviewer` posts the review summary + inline comments to GitHub (`/pulls/{pr_number}/reviews`) and updates `pull_requests.status = "reviewed"`.
  2. **Pipeline B — Merged PR Learning Loop (`closed` + `merged == True`):**
     * When the PR merges, `webhook` looks up the PR's UUID in Postgres and pushes `[repo_full_name, pr_id]` to a separate Redis queue called `"learning"`.
     * `learner-worker` pops it and calls [`learner`](../services/learner/main.py) (`:8004/learn`), which filters only `"warning"` and `"error"` findings and upserts them into `patterns` (`frequency + 1`) so future Style checks adapt to the team.
* **Lines to Tell the Interviewer:**
  > *"When a developer opens or updates a PR, GitHub hits our AWS ALB into `gateway`, which verifies the HMAC-SHA256 signature and passes it to `webhook`. `webhook` deduplicates the commit in PostgreSQL, drops a lightweight task onto Redis, and replies right away so GitHub never times out. Behind the scenes, a Celery worker triggers `orchestrator`, which downloads the git diff from GitHub, queries past team patterns from RDS, runs 4 parallel LangGraph AI agents (`static_analysis`, `security`, `style`, `architecture`) on `gpt-4o-mini`, saves findings, and hands them to `reviewer` to comment on the PR. Later, if the PR merges, a second `learning` queue updates our `patterns` table so reviews learn the codebase over time."*

### Q2. What was the hardest engineering problem in this project, and how did your architecture solve it?
* **Detailed Explanation:** The defining architectural constraint is a **strict timing and reliability mismatch**:
  * **GitHub's hard rule:** Webhook HTTP endpoints must reply within **10 seconds**, or GitHub cancels the request, marks delivery failed, and starts retrying.
  * **LLM reality:** Fetching a diff, reading Postgres patterns, and running 4 LLM agents over hundreds of changed lines reliably takes **15 to 45 seconds**—plus concurrent commits pushed at once would overload synchronous web servers.
  * **How our architecture solves it:** Instead of running AI inside the HTTP request, we split **fast synchronous intake** (`gateway:8000` $\rightarrow$ `webhook:8001` $\rightarrow$ RDS + Redis `202`) from **slow elastic execution** (`webhook-worker` $\rightarrow$ `orchestrator:8002` + HPA `2–6` pods $\rightarrow$ `reviewer:8003`). Redis acts as a fast RAM buffer in the middle, so intake finishes in milliseconds regardless of OpenAI latency.
* **Lines to Tell the Interviewer:**
  > *"The core engineering challenge was a timing mismatch: GitHub times out webhooks after 10 seconds, while multi-agent AI analysis takes 15 to 45 seconds. I solved it by decoupling fast HTTP intake from background processing—`webhook` saves state in PostgreSQL, pushes a tiny job to Redis, and replies in milliseconds while separate Celery workers and auto-scaling `orchestrator` pods run the AI review asynchronously."*

### Q3. Why did you split the system into 5 microservices (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`) instead of building one monolith?
* **Detailed Explanation:** Putting everything into one Python app would work for a small laptop demo, but in cloud/EKS production splitting into 5 focused services gives four huge wins:
  1. **Security & Secret Isolation (Blast Radius):** Only `gateway` faces the public internet (`gateway-ingress`), and it holds **zero** `DATABASE_URL` or `REDIS_URL` access (`services/gateway` just checks HMAC). Meanwhile, only `orchestrator` and `reviewer` hold the GitHub App RSA private key.
  2. **Independent Scaling:** `gateway` checks fast `< 2ms` hashes and stays at `2` replicas, whereas heavy AI work sits inside `orchestrator`, which has its own HPA (`2–6` pods) without duplicating lightweight edge pods.
  3. **Fault Isolation:** If OpenAI hits a latency spike or `reviewer` hits a temporary GitHub API error, `gateway` and `webhook` stay 100% healthy and keep buffering webhooks cleanly in Redis.
  4. **Clean Responsibility Boundaries:** `learner` can evolve its pattern-mining logic or run on its own low-priority worker (`learner-worker`, `1` replica) without ever touching live PR review latency.
* **Lines to Tell the Interviewer:**
  > *"Splitting them isolates blast radius, secrets, and scaling. Only `gateway` is exposed to the internet without any DB credentials, `webhook` stays tiny and fast for instant `202` replies, `orchestrator` scales independently from `2` to `6` pods for heavy LLM work, and `reviewer` and `learner` cleanly separate GitHub API publishing from post-merge learning."*

### Q4. How long does a full PR review take, and why doesn't GitHub time out waiting for it?
* **Detailed Explanation:** There are **two completely separate timers**:
  * **Timer 1 — Webhook HTTP Intake (Milliseconds):** `gateway` (`timeout=10.0`) hashes raw bytes and posts to `webhook:8001/events`, which executes 2 fast SQL statements (`SELECT` + `INSERT`), runs 1 in-memory Redis `LPUSH`, and responds `202 Accepted`. `gateway` returns `200 {"status": "ok"}` to GitHub, and GitHub closes the HTTP connection satisfied.
  * **Timer 2 — Background AI Pipeline (15–45+ Seconds):** Only *after* GitHub's connection is already closed does `webhook-worker` pop the message, call `orchestrator:8002` (`timeout=120s`), download the diff, run 4 parallel GPT calls, write `findings`, and call `reviewer:8003` (`timeout=60s`). Because GitHub isn't waiting on an open socket, even a 60-second huge-PR review never causes a webhook timeout.
* **Lines to Tell the Interviewer:**
  > *"The background AI pipeline typically takes 15 to 45 seconds depending on diff size, but GitHub never waits for it. GitHub's HTTP connection finishes in milliseconds right after `webhook` inserts the `pending` row in Postgres and pushes the task into Redis."*

### Q5. What happens step-by-step from the moment a developer opens a PR until a comment appears on GitHub?
* **Detailed Explanation:** Follow the exact 10-step trace through your code and infra:
  1. **AWS ALB (`gateway-ingress`):** Receives `POST` from GitHub on port `:80` and forwards via `target-type: ip` directly to a healthy `gateway` pod IP on `:8000`.
  2. **`gateway:8000` (`POST /webhook/github`):** Reads raw bytes (`await request.body()`), validates `X-hub-Signature-256` with `hmac.compare_digest`, and forwards `content=body` + GitHub headers to `http://webhook:8001/events`.
  3. **`webhook:8001` (`POST /events`):** Checks `action in ("opened", "reopened", "synchronize")`, queries `pull_requests` by `(repo_full_name, pr_number, head_sha)` for duplicates, inserts `PullRequest(status="pending")`, calls `analyze_pr.apply_async(..., queue="webhook")`, and returns `202 Accepted`. `gateway` returns `200 OK` to GitHub.
  4. **Redis & `webhook-worker`:** Redis stores the tiny ~500-byte Celery JSON envelope in the `"webhook"` list. `webhook-worker` wakes on `BRPOP` and makes a `POST` to `http://orchestrator:8002/analyze` (`timeout=120`).
  5. **`orchestrator:8002` (GitHub Fetch + DB Read):** Signs an RS256 GitHub App JWT, exchanges it for a 1-hour installation token, downloads the real unified diff via `fetch_diff`, and selects the top 10 recurring `patterns` for that repo from RDS.
  6. **LangGraph Parallel Fan-Out (`graph.py`):** `Send(...)` launches `static_analysis`, `security`, `style` (injected with `patterns`), and `architecture` concurrently against `gpt-4o-mini` (traced via Langfuse). `operator.add` merges the lists and `merge_node` deduplicates by `(file, line, agent, message)`.
  7. **Persist Findings & Publish (`reviewer:8003`):** `orchestrator` saves all `Finding` rows (including `code_snippet`) to RDS and posts to `http://reviewer:8003/post-review`.
  8. **Post to GitHub:** `reviewer` builds a summary + inline comments (`side: "RIGHT"`), calls `POST /repos/{repo}/pulls/{pr_number}/reviews` (falling back to summary-only if GitHub returns `422`), and updates `PullRequest.status = "reviewed"`.
* **Lines to Tell the Interviewer:**
  > *"First, `gateway` checks GitHub's HMAC signature on raw bytes and forwards to `webhook`. `webhook` deduplicates the commit SHA in Postgres, creates a `pending` PR row, queues `analyze_pr` on Redis, and answers immediately. Then `webhook-worker` triggers `orchestrator`, which exchanges a GitHub App JWT for an installation token, downloads the diff, reads past patterns from RDS, runs 4 parallel LangGraph agents on `gpt-4o-mini`, deduplicates and saves findings, and sends them to `reviewer` to post inline comments on GitHub and mark the PR `reviewed`."*

### Q6. What happens step-by-step when a developer merges a PR?
* **Detailed Explanation:** Merged PRs trigger the continuous feedback loop (`Journey B`) so your bot doesn't repeat comments your team ignores or learns what mistakes keep happening:
  1. When someone clicks **Merge Pull Request**, GitHub fires a `pull_request` webhook with `action == "closed"` and `pull_request.merged == True`.
  2. `gateway` checks the HMAC signature and forwards the JSON to `webhook:8001/events`.
  3. In [`services/webhook/main.py`](../services/webhook/main.py#L62-L76), `webhook` catches that merged condition, queries `PullRequest` by `(repo_full_name, pr_number)` to find our internal `pr.id` UUID (safely doing nothing if `pr` doesn't exist), and dispatches `trigger_learning.apply_async(args=[repo_full_name, str(pr.id)], queue="learning")`.
  4. Dedicated `learner-worker` pods listening exclusively on `-Q learning` pop the job and call `POST http://learner:8004/learn`.
  5. [`services/learner/main.py`](../services/learner/main.py#L26-L51) queries `Finding` rows for that `pr_id` filtering strictly for `severity.in_(["warning", "error"])` (ignoring low-value `"info"` nits) and runs PostgreSQL `ON CONFLICT DO UPDATE` upserts on `(repo_full_name, pattern_text)`—inserting new patterns at `frequency = 1` or incrementing `frequency + 1` so future Style reviews prioritize frequent issues.
* **Lines to Tell the Interviewer:**
  > *"When a PR merges, `webhook` detects `action == 'closed'` with `merged == true`, looks up our internal `pr.id` UUID in Postgres, and dispatches `trigger_learning` to the separate `learning` Redis queue. `learner-worker` calls `learner`, which filters that PR's `warning` and `error` findings and upserts them into the `patterns` table—incrementing `frequency` on repeats so future `orchestrator` reviews inject your team's top 10 patterns into the Style agent."*

### Q7. What happens if someone pushes 20 commits across multiple PRs at the exact same second?
* **Detailed Explanation:** Each layer handles sudden bursts cleanly without dropping requests:
  1. **Edge & Intake (`gateway` + `webhook`):** Both run 2 replicas of non-blocking async FastAPI. Receiving 20 concurrent JSON webhooks takes milliseconds because neither service calls OpenAI or downloads diffs—they only run fast HMAC checks, Postgres inserts, and tiny ~500-byte `LPUSH` calls into Redis RAM.
  2. **Queue Buffering (`ElastiCache Redis`):** Redis acts as a **shock absorber**, holding all 20 job messages safely in memory with zero backpressure onto GitHub.
  3. **Steady Background Drain (`webhook-worker` + `orchestrator` HPA):** 2 `webhook-worker` pods pull jobs smoothly via `BRPOP` and send `/analyze` requests to `orchestrator`. As CPU rises above `70%` on `orchestrator` (`orchestrator-hpa`), Kubernetes automatically scales `orchestrator` from `2` up to `6` replicas to chew through the backlog cleanly. *(And for duplicate commits within those 20 events, `webhook` filters them before queueing.)*
* **Lines to Tell the Interviewer:**
  > *"Redis acts as a shock absorber. All 20 webhook events are verified by `gateway`, saved in Postgres, and buffered into Redis RAM in milliseconds without stalling intake. Meanwhile, `webhook-worker` pulls jobs cleanly at its own pace while Kubernetes HPA scales `orchestrator` from `2` up to `6` replicas to absorb the burst."*

---

## 2. `gateway` & Security

### Q8. Why have a separate `gateway` service just to forward requests to `webhook`?
* **Detailed Explanation:** On AWS EKS, `gateway` is the **only deployment exposed to the public internet** via `gateway-ingress`. Isolating perimeter security into its own tiny service gives strong defense-in-depth:
  * **Minimal Secrets & Dependencies:** `services/gateway/requirements.txt` doesn't load SQLAlchemy, `asyncpg`, `celery`, or `redis`. Even if someone tried abusing a parser bug or DDoSing the public ingress URL, `gateway` has **zero direct connections** to RDS (`5432`) or Redis (`6379`)—spoofed traffic gets dropped with `401 Unauthorized` right at the perimeter.
  * **Single Responsibility:** Edge routing and HMAC cryptography live cleanly in [`services/gateway/main.py`](../services/gateway/main.py), completely separate from business filtering and database state inside `webhook`.
* **Lines to Tell the Interviewer:**
  > *"`gateway` acts as our security perimeter. It's the only public-facing service behind the AWS ALB, and it holds zero database or Redis credentials—so unauthenticated internet traffic is validated and dropped with `401` right at the door before ever reaching `webhook`, RDS, or Redis."*

### Q9. How do you verify that an incoming webhook actually came from GitHub and not a random attacker?
* **Detailed Explanation:** Because your ALB endpoint URL is reachable from the public internet, anyone who discovers it could send fake JSON claiming *"PR #99 merged!"*. We prevent spoofing with **HMAC-SHA256 symmetric signing**:
  1. You configure the exact same random secret (`GITHUB_WEBHOOK_SECRET`) in your GitHub App settings and inside Kubernetes `app-secrets`.
  2. Before sending each webhook, GitHub computes `HMAC-SHA256(secret, raw_http_body)` and puts it in the `X-hub-Signature-256` HTTP header formatted as `sha256=<64-hex-chars>`.
  3. Inside [`services/gateway/main.py`](../services/gateway/main.py#L30-L47), `gateway` checks that the header exists (`401` if missing), reads the raw request bytes (`await request.body()`), computes the expected `'sha256=' + hmac.new(...).hexdigest()`, and verifies both match via `hmac.compare_digest`. An attacker without the secret cannot forge a valid digest.
* **Lines to Tell the Interviewer:**
  > *"We verify GitHub's HMAC-SHA256 webhook signature on every request. `gateway` takes our shared `GITHUB_WEBHOOK_SECRET`, hashes the raw HTTP body with SHA-256, prepends `'sha256='`, and checks it against `X-hub-Signature-256`—rejecting missing or spoofed signatures with `401 Unauthorized`."*

### Q10. Why do you read `await request.body()` raw bytes instead of `await request.json()` before verifying the HMAC signature?
* **Detailed Explanation:** Cryptographic hash functions like SHA-256 exhibit the **avalanche effect**—changing even **1 single byte** alters the entire 64-character hex digest completely.
  * When GitHub signs a webhook, it hashes the **exact UTF-8 byte stream** it puts on the wire.
  * If you let FastAPI parse that body into a Python `dict` (`await request.json()`) and then re-dump it with `json.dumps()` to compute HMAC, subtle formatting differences break verification: spaces after colons (`:` vs `: `), key ordering (`sort_keys`), Unicode escaping (`\u...`), or trailing newlines all change the bytes!
  * Calling `await request.body()` gives the exact untouched wire bytes so our HMAC digest matches GitHub's byte-for-byte—and conveniently lets `gateway` forward `content=body` downstream without wasting CPU decoding/re-encoding JSON.
* **Lines to Tell the Interviewer:**
  > *"HMAC hashes exact wire bytes, not parsed objects. Parsing JSON and re-serializing it with `json.dumps` can alter spacing, key order, or Unicode escaping, which completely breaks the SHA-256 match. Reading `await request.body()` guarantees we hash the exact bytes GitHub signed—and then forward those same raw bytes downstream."*

### Q11. Why use `hmac.compare_digest()` instead of regular `==`?
* **Detailed Explanation:** Standard Python string equality (`expected == received`) optimizes for speed by **short-circuiting**:
  1. It compares byte 0, then byte 1, and returns `False` **immediately** on the first mismatched character.
  2. Over thousands of carefully timed network probes, an attacker can theoretically measure nanosecond differences between failing on character 1 vs character 10 to guess a valid digest character by character (**timing side-channel attack**).
  3. Python's `hmac.compare_digest(a, b)` scans the entire fixed-length buffer in **constant time** regardless of whether character #1 or character #64 differs, eliminating timing leaks completely.
* **Lines to Tell the Interviewer:**
  > *"Regular `==` exits early on the very first mismatched character, which leaks subtle timing differences that attackers can exploit in timing side-channel attacks. `hmac.compare_digest()` checks the entire string in constant time regardless of where a mismatch occurs."*

### Q12. What HTTP status codes does `gateway` return when the signature is missing, invalid, or when `webhook` is down?
* **Detailed Explanation:** Returning accurate HTTP codes tells both GitHub's retry engine and your Grafana/Prometheus dashboards *where* a failure happened:
  * **Missing `X-hub-Signature-256` header $\rightarrow$ `401 Unauthorized`:** Blocked immediately at perimeter (`detail="Missing signature header"`).
  * **Wrong signature (`compare_digest` fails) $\rightarrow$ `401 Unauthorized`:** Spoofed or misconfigured secret (`detail="Invalid Signature"`).
  * **`webhook` returned 4xx/5xx (`httpx.HTTPStatusError`) $\rightarrow$ `502 Bad Gateway`:** `gateway` reached `webhook`, but the upstream service errored (e.g., DB error inside `webhook`). GitHub recognizes `502` and can retry later.
  * **`webhook` unreachable / timeout (`httpx.RequestError`) $\rightarrow$ `503 Service Unavailable`:** Network/DNS failure or `timeout=10.0` expired connecting to `http://webhook:8001/events`.
* **Lines to Tell the Interviewer:**
  > *"`gateway` returns `401 Unauthorized` for missing or bad HMAC signatures so unauthenticated traffic dies at the edge. If forwarding fails, it catches `httpx.HTTPStatusError` to return `502 Bad Gateway` (meaning `webhook` answered with an error) and `httpx.RequestError` to return `503 Service Unavailable` (meaning `webhook` was unreachable or timed out)."*

### Q13. How does `reviewer` / `orchestrator` authenticate *back* to GitHub—why use a GitHub App (RSA private key + RS256 JWT) instead of a Personal Access Token (PAT)?
* **Detailed Explanation:** Calling the GitHub API requires outbound authentication, and using a human developer's **PAT** creates major operational and security risks: it dies if that engineer leaves the team, shares overly broad account permissions across private repos, and never auto-rotates.
  Instead, both [`orchestrator`](../services/orchestrator/main.py#L120-L141) and [`reviewer`](../services/reviewer/main.py) implement the **2-step GitHub App OAuth flow**:
  1. Load `GITHUB_APP_ID` and your 2048-bit RSA Private Key (`GITHUB_APP_PRIVATE_KEY`, unescaping `\\n` $\rightarrow$ `\n`), and sign an **RS256 JWT** valid for 10 minutes (`iat = now - 60`, `exp = now + 600`).
  2. Call `POST https://api.github.com/app/installations/{installation_id}/access_tokens` using that JWT as `Bearer`.
  3. GitHub verifies the RSA signature and issues a short-lived **Installation Access Token** valid for **1 hour** and scoped strictly to repositories where that App is installed.
* **Lines to Tell the Interviewer:**
  > *"Personal Access Tokens tie automation to a human account, rarely rotate, and often over-grant permissions. With a GitHub App, `orchestrator` and `reviewer` sign a 10-minute RS256 JWT using our private key and exchange it per request for a scoped installation token that automatically expires after an hour."*

### Q14. Are your RDS database and ElastiCache Redis reachable from the public internet? How do you protect them?
* **Detailed Explanation:** No—both data stores are completely dark from the outside internet using layered AWS network controls in [`infra/terraform/main.tf`](../infra/terraform/main.tf):
  1. **No Public IP Assignment:** `aws_db_instance.postgres` explicitly sets `publicly_accessible = false`, and ElastiCache Redis is only created inside private subnet group membership (`aws_elasticache_subnet_group`) with no public DNS endpoint outside the VPC.
  2. **VPC Security Group Whitelists:** `aws_security_group.rds` (`ingress` port `5432`) and `aws_security_group.elasticache` (`ingress` port `6379`) strictly allow TCP connections originating from your VPC CIDR **`10.0.0.0/16`**.
  3. **Tightening Option:** For even tighter defense, you can restrict those Security Groups from VPC CIDR `10.0.0.0/16` down to just the EKS Node Security Group ID (`source_security_group_id`) so only EKS worker nodes can reach ports `5432` and `6379`.
* **Lines to Tell the Interviewer:**
  > *"No—neither RDS nor Redis is exposed to the internet. `postgres` sets `publicly_accessible = false`, ElastiCache runs only inside the VPC, and both are protected by AWS Security Groups allowing TCP `5432` and `6379` strictly from inside our `10.0.0.0/16` VPC."*

---

## 3. `webhook`, Redis & Celery (Async Queueing)

### Q15. Why do you need both Redis and PostgreSQL? Couldn't you use ONLY PostgreSQL (or ONLY Redis)?
* **Detailed Explanation:** They perform two fundamentally different engineering roles—**Redis** is a high-speed temporary to-do list in RAM (`< 1ms`), whereas **PostgreSQL** is a permanent relational system of record on SSD disk (`pull_requests`, `findings`, `patterns`):
  1. **Why NOT use ONLY PostgreSQL (and skip Redis)?**
     * **Constant Polling (`SELECT ... FOR UPDATE`):** Postgres cannot push wake-up signals to Celery workers. Every `webhook-worker` replica would have to continuously run `SELECT ... FOR UPDATE SKIP LOCKED` loops asking *"any new PRs?"*, locking rows so two replicas don't run the same PR twice.
     * **MVCC Dead-Row Table Bloat:** In Postgres, every status update or queue delete leaves behind dead row versions on SSD (`db.t3.micro`), forcing `Autovacuum` to burn CPU/IOPS competing with your live API reads and writes.
     * **How Redis `BRPOP` solves it:** `BRPOP` works like a quiet doorbell—worker connections sleep silently over TCP until `webhook` sends `LPUSH`, waking **exactly one** worker in under a millisecond from RAM with zero disk locks or bloat (and Celery speaks Redis natively).
  2. **Why NOT use ONLY Redis (and skip PostgreSQL)?**
     * Your `cache.t3.micro` node only has **0.5 GB RAM** (vs. **20 GB SSD** on RDS), single-node Redis cache isn't designed as durable audit storage, and Redis lacks foreign keys (`findings.pr_id -> pull_requests.id`), SQL joins (`scripts/evaluate.py`), and atomic `ON CONFLICT DO UPDATE` upserts ([`services/learner/main.py`](../services/learner/main.py#L47-L50)).
* **Lines to Tell the Interviewer:**
  > *"They solve two completely different problems: **Redis** is our sub-millisecond queue in RAM holding temporary job tickets so `webhook` answers GitHub immediately, while **PostgreSQL** is our permanent SSD database storing PR state, foreign-keyed `findings`, and learned `patterns`.*
  >
  > *Using Postgres as a queue causes constant row-locking polling (`SELECT ... FOR UPDATE`) and MVCC dead-row bloat on our small `db.t3.micro`, whereas Redis `BRPOP` wakes one worker instantly from RAM. And we couldn't use only Redis because we need relational joins, unique constraints, and 20 GB of durable storage rather than 0.5 GB of volatile cache RAM."*

### Q16. Why not skip Redis/Celery and just return `200 OK` to GitHub while running the AI review in FastAPI `BackgroundTasks`?
* **Detailed Explanation:** FastAPI `BackgroundTasks` looks tempting in tutorials because it returns an HTTP response right away, **but it fails in Kubernetes production** for three critical reasons:
  1. **Zero Durability on Pod Restarts:** Once `webhook` replies `200 OK`, GitHub marks delivery successful and will **never** retry. With `BackgroundTasks`, the 30-second OpenAI job only exists inside that Python Pod's volatile RAM—if Kubernetes performs a rolling deploy, HPA scales down, or a Pod `OOMKills` 5 seconds later, that PR review vanishes silently forever.
  2. **No Backpressure / Crash Isolation:** If 50 commits arrive at once, FastAPI spawns 50 heavy background tasks inside your web intake Pods, exhausting their `512Mi` RAM limit (`OOMKilled`) and taking down the entire HTTP endpoint.
  3. **Redis + Celery Solves Both:** Pushing a 500-byte message into ElastiCache Redis decouples task storage from web Pod lifetimes and lets dedicated `webhook-worker` pods absorb surges smoothly.
* **Lines to Tell the Interviewer:**
  > *"As soon as you reply `200 OK`, GitHub considers the webhook done and won't retry. `BackgroundTasks` keeps the AI job in the web Pod's local memory, so any Kubernetes rolling deployment or pod crash wipes in-flight reviews—and traffic spikes would OOMKill the web servers. Queueing in Redis isolates web intake from execution completely."*

### Q17. Explain what happens under the hood when `analyze_pr.apply_async(...)` runs.
* **Detailed Explanation:** Calling `analyze_pr.apply_async(args=[...], queue="webhook")` inside `services/webhook/main.py` does **not** execute `analyze_pr()` inside the `webhook` web Pod! Instead, Celery/Kombu runs a quick serialization step:
  1. Assigns a unique UUID `task_id` to the job and wraps the task string name (`"analyze_pr"`), `args` array (`[pr_id, pr_number, repo, head_sha, installation_id]`), and metadata into a **JSON envelope** (~500 bytes).
  2. Opens/reuses a TCP socket to ElastiCache Redis port `6379`.
  3. Issues a Redis **`LPUSH webhook <json_envelope>`** command (pushing onto the Redis list named `"webhook"`).
  4. Returns an `AsyncResult` immediately in `< 2ms` so FastAPI can respond `202 Accepted`, leaving a `webhook-worker` Pod on `-Q webhook` to pick it up later.
* **Lines to Tell the Interviewer:**
  > *"Calling `apply_async` never runs Python review code inside the web Pod. Celery generates a task UUID, serializes the task name (`analyze_pr`) and 5 small arguments into JSON (~500 bytes), and fires an `LPUSH` onto the `webhook` list in Redis in around a millisecond."*

### Q18. Why did you create two separate queues (`webhook` and `learning`) instead of one shared queue?
* **Detailed Explanation:** Putting live developer reviews and background analytics onto a single queue creates **head-of-line blocking**:
  * Suppose a release closes and merges 40 PRs at once, generating 40 `trigger_learning` tasks.
  * If everything shared one queue, someone pushing an urgent hotfix PR would be stuck waiting behind 40 background learning jobs!
  * By routing `analyze_pr` $\rightarrow$ `-Q webhook` (`webhook-worker`, `2` replicas) and `trigger_learning` $\rightarrow$ `-Q learning` (`learner-worker`, `1` replica), live PR reviews stay fast and completely isolated from post-merge learning bursts.
* **Lines to Tell the Interviewer:**
  > *"For workload isolation and priority separation. Live developers wait directly on `analyze_pr`, whereas post-merge learning can run quietly in the background—using separate `webhook` and `learning` queues ensures a burst of merged PRs can never delay active code reviews."*

### Q19. How does `learner-worker` pick up a task sent by `webhook/main.py` when they live in two separate service folders/containers?
* **Detailed Explanation:** Notice [`services/webhook/Dockerfile`](../services/webhook/Dockerfile) only copies `services/webhook/` and `db/`, while [`services/learner/Dockerfile`](../services/learner/Dockerfile) only copies `services/learner/`—the two containers share **zero application Python files**! Yet it works seamlessly because Celery is a message protocol, not Python RPC:
  1. **Producer (`webhook`):** Calls `trigger_learning.apply_async(args=[repo_full_name, str(pr.id)], queue="learning")`. Looking at [`services/webhook/worker.py`](../services/webhook/worker.py#L42), that task stub explicitly registers `name="trigger_learning"`, so Celery stamps `"task": "trigger_learning"` into Redis list `"learning"`.
  2. **Consumer (`learner-worker`):** Boots with `-Q learning` running [`services/learner/worker.py`](../services/learner/worker.py#L14), which declares `@app.task(name="trigger_learning") def trigger_learning(repo_full_name: str, pr_id: str)`.
  3. **The Match:** As long as the **Redis broker URL**, **queue name (`"learning"`)**, **task string name (`"trigger_learning"`)**, and **positional arguments** agree, any container can produce tasks for any other container!
* **Lines to Tell the Interviewer:**
  > *"Even though `webhook` and `learner` have zero shared Python files inside their containers, Celery communicates strictly via JSON messages in Redis—matching on the queue name (`learning`), task string name (`trigger_learning`), and arguments. So `webhook` can dispatch tasks straight to `learner-worker` across service boundaries."*

### Q20. What is the difference between `broker` and `backend` in Celery?
* **Detailed Explanation:** In both `worker.py` files (`Celery(..., broker=redis_url, backend=redis_url)`), Redis serves two optional roles:
  1. **`broker` (Required Queue Transport):** Holds waiting tasks (`LPUSH` / `BRPOP` lists `"webhook"` and `"learning"`) until an available Celery worker picks them up. Without a broker, tasks cannot be queued.
  2. **`backend` (Optional Result Store):** Records task completion metadata (`PENDING`, `STARTED`, `SUCCESS`, `FAILURE`) plus return values or Python tracebacks under keys like `celery-task-meta-<uuid>`.
  * **Nuance in our app:** Because our pipeline persists permanent state in **PostgreSQL** (`status="pending"` $\rightarrow$ `"reviewed"` and `findings`), we don't call `.get()` on Celery `AsyncResult` objects, meaning in production you could disable or add short TTL (`result_expires`) on the Redis `backend` to keep Redis memory tiny!
* **Lines to Tell the Interviewer:**
  > *"The `broker` is the message queue holding waiting jobs until workers pop them, whereas the `backend` is the result store where Celery saves final task statuses (`SUCCESS`/`FAILURE`) and tracebacks. Since our platform tracks permanent state in PostgreSQL, the broker is what drives the pipeline, and we can keep short TTLs on backend keys in Redis."*

### Q21. How does `BRPOP` work, and why is it better than workers polling Redis in a loop?
* **Detailed Explanation:** Naive queues use polling loops (`while True: item = rpop(); sleep(0.5)`), which wastes CPU, creates unnecessary Redis network commands 24/7 even when nobody is coding at 3 AM, and adds artificial 0.5s latency.
  * Redis's **`BRPOP` (Blocking Right Pop)** command holds a silent TCP socket open on Redis.
  * When idle, workers consume nearly **0% CPU** and **zero polling bandwidth**.
  * The exact millisecond `webhook` pushes a job (`LPUSH`), Redis atomically pops the item and hands it over the waiting socket to **one** worker—giving sub-millisecond wakeup latency with zero duplicate grabs between the 2 `webhook-worker` Pods.
* **Lines to Tell the Interviewer:**
  > *"Polling in a `sleep` loop burns CPU all night and still adds wake-up lag. With `BRPOP`, workers wait silently on an open TCP socket, and the millisecond `webhook` sends `LPUSH`, Redis wakes exactly one worker atomically in under a millisecond."*

### Q22. Why would `worker_prefetch_multiplier = 1` and `task_acks_late = True` matter for AI workloads like this?
* **Detailed Explanation:** Celery's default settings are tuned for fast 10-millisecond jobs (like resizing thumbnails), which causes two subtle issues on slow **30–45 second AI calls**:
  1. **Default Prefetch (`4` per thread):** Each worker reserves up to 4 future tasks in its local RAM right away. If PR #1 and #2 land on Worker A and happen to be massive diffs taking 45s each, Worker A hoards PR #3 and #4 too while Worker B sits idle! Setting **`worker_prefetch_multiplier = 1`** guarantees fair load balancing (a worker only grabs 1 task when free).
  2. **Default Early ACK:** By default, Celery deletes the task from Redis the moment the worker *starts* it. If an EC2 Spot/node restarts 20 seconds into an OpenAI call, that PR review disappears forever. Setting **`task_acks_late = True`** makes Redis hold the message until the function actually finishes returning. *(Note: To be 100% honest to our repo, `services/webhook/worker.py` and `services/learner/worker.py` currently use Celery defaults—adding these two lines is one of our highest-priority production hardening steps!)*
* **Lines to Tell the Interviewer:**
  > *"Celery defaults are designed for fast millisecond tasks, whereas AI calls take 30 to 45 seconds. Currently our `worker.py` uses defaults, so for production hardening I'd add `worker_prefetch_multiplier = 1`—stopping one pod from hoarding multiple slow diffs while others sit idle—and `task_acks_late = True` so Redis doesn't delete a job until the review actually finishes."*

### Q23. What happens if a `webhook-worker` pod crashes right in the middle of analyzing a PR?
* **Detailed Explanation:** Let's trace **exact current code behavior vs production target**:
  * **Current behavior in repo:** Because `services/webhook/worker.py` uses Celery's default early acknowledgment, if a Pod suddenly receives `SIGKILL` (`OOMKilled` Exit `137` or node crash) mid-request, that specific in-flight `analyze_pr` task is already popped from Redis and wouldn't automatically re-run—while Kubernetes detects deadlocked workers via the [`webhook-worker.yaml`](../infra/k8s/webhook-worker.yaml#L31-L37) `exec` probe (`celery inspect ping`) and restarts a healthy Pod within a couple minutes.
  * **Production fix:** Combining **`task_acks_late = True`** + **`reject_on_worker_lost = True`** (so `SIGKILL` re-queues immediately rather than waiting for Redis `visibility_timeout`) alongside PostgreSQL's `findings` check ensures another healthy `webhook-worker` picks up the dropped PR automatically with zero lost reviews.
* **Lines to Tell the Interviewer:**
  > *"Right now `worker.py` runs with Celery's default early ACK—so while Kubernetes restarts hung workers via `celery inspect ping`, an unexpected `OOMKill` mid-review would lose that in-flight job. That's why adding `task_acks_late = True` plus `reject_on_worker_lost = True` is a key production upgrade so Redis re-queues crashed tasks automatically."*

### Q24. How do you prevent reviewing the exact same commit twice if GitHub sends a duplicate webhook (Idempotency)?
* **Detailed Explanation:** Webhook delivery over the internet is "at-least-once"—network hiccups or developer clicks can send the exact same event twice. [`services/webhook/main.py`](../services/webhook/main.py#L88-L97) enforces commit-level idempotency:
  1. Before inserting into `pull_requests` or queueing to Redis, `webhook` runs a PostgreSQL `SELECT` matching **`(repo_full_name, pr_number, head_sha)`**.
  2. If a row already exists for that commit hash (`head_sha`), it returns `202 {"status": "already_processing"}` without spending OpenAI tokens again.
  3. Notice why **`head_sha`** is in the key: if a developer pushes a **new** commit (`action == "synchronize"`), `head_sha` changes—so legitimate updates still get reviewed! *(Production upgrade: add a DB `UNIQUE(repo_full_name, pr_number, head_sha)` constraint + `ON CONFLICT DO NOTHING` to eliminate check-then-act races at sub-millisecond concurrency.)*
* **Lines to Tell the Interviewer:**
  > *"In `webhook`, we query PostgreSQL for `(repo_full_name, pr_number, head_sha)` before writing anything or pushing to Redis. Duplicate deliveries for the exact same commit hash return `already_processing` immediately, while new commits (`synchronize`) change `head_sha` and trigger a fresh review—and at high concurrency I'd back that query with a database `UNIQUE` constraint."*

### Q25. What happens if an irrelevant GitHub event arrives (like adding a label to a PR)?
* **Detailed Explanation:** GitHub sends webhooks for dozens of noisy PR actions (`labeled`, `unlabeled`, `assigned`, `review_requested`, `edited`, etc.).
  * After handling valid `closed` + `merged` PRs at the top of `receive_events` in [`services/webhook/main.py`](../services/webhook/main.py), the handler checks **`if action not in ("opened", "reopened", "synchronize"):`**.
  * Anything else (like adding a label or assigning a teammate) exits immediately returning `{"status": "skipped"}`—touching **neither PostgreSQL nor Redis nor OpenAI**, keeping database I/O and token bills near zero on metadata-only PR activity.
* **Lines to Tell the Interviewer:**
  > *"`webhook` filters actions at the top of `/events`. Apart from `opened`, `reopened`, `synchronize`, and merged `closed` PRs, noisy events like `labeled` or `assigned` return `status: skipped` immediately before hitting PostgreSQL, Redis, or OpenAI."*

---

## 4. PostgreSQL, SQLAlchemy & Alembic

### Q26. Walk me through your database schema (`pull_requests`, `findings`, `patterns`) and how the tables relate.
* **Detailed Explanation:** Defined in [`db/models.py`](../db/models.py) and managed by Alembic, your database uses three tightly focused tables:
  1. **`pull_requests` (PR Tracking):** `id` (UUID PK), `repo_full_name`, `pr_number`, `head_sha`, `installation_id` (`BigInteger`), `status` (`"pending"` $\rightarrow$ `"reviewed"`), and timestamps (`created_at`, `updated_at`). Tracks each reviewed commit SHA.
  2. **`findings` (Per-PR Review Comments):** `id` (UUID PK), **`pr_id` (UUID FK $\rightarrow$ `pull_requests.id`)**, `file`, `line`, `code_snippet` (nullable `Text`, added for RAGAS evaluation), `severity` (`"info"`/`"warning"`/`"error"`), `message`, `agent` (`static_analysis`/`security`/`style`/`architecture`), and `created_at`. One PR has many Findings (`1-to-Many`).
  3. **`patterns` (Learned Cross-PR Team Rules):** `id` (UUID PK), `repo_full_name`, `pattern_text`, `agent`, `frequency` (default `1`), `last_seen`, constrained by **`UniqueConstraint("repo_full_name", "pattern_text", name="uq_repo_pattern")`** so `learner` increments frequency instead of creating duplicate pattern rows.
* **Lines to Tell the Interviewer:**
  > *"Our schema has three relational tables: `pull_requests` tracks each PR commit SHA and review status (`pending` to `reviewed`), `findings` stores individual AI comments linked via `pr_id` foreign key (along with `code_snippet` for RAGAS scoring), and `patterns` aggregates recurring `warning`/`error` messages per repository using a unique constraint `uq_repo_pattern` so `learner` can increment `frequency` on repeats."*

### Q27. Why did you use FastAPI + `asyncpg` + SQLAlchemy 2.0 instead of synchronous Flask/Django + `psycopg2`?
* **Detailed Explanation:** Every microservice in your architecture is **heavily I/O-bound** rather than CPU-bound: pods spend ~95% of request time waiting over network sockets for PostgreSQL, Redis, GitHub, and OpenAI.
  * In synchronous WSGI servers (like Flask + `psycopg2`), every active socket request **blocks an entire OS worker thread** until the network replies—eating ~20–50 MB RAM per process/thread to sustain concurrency.
  * FastAPI (ASGI) paired with SQLAlchemy 2.0 `AsyncSession` and **`asyncpg`** (a C-level asynchronous PostgreSQL driver) lets a single non-blocking event loop multiplex dozens of waiting network requests concurrently inside small `256Mi` Kubernetes pods.
* **Lines to Tell the Interviewer:**
  > *"Because our services spend most of their time waiting on PostgreSQL, GitHub, and OpenAI sockets, they are heavily I/O-bound. Async FastAPI with `asyncpg` lets a single event loop juggle many concurrent network requests inside small `256Mi` containers without blocking OS worker threads."*

### Q28. Why do you set `expire_on_commit=False` on `async_sessionmaker`? What error happens without it?
* **Detailed Explanation:** This avoids one of the most common SQLAlchemy + FastAPI runtime crashes:
  1. By default (`expire_on_commit=True`), the instant you run `await session.commit()`, SQLAlchemy assumes database triggers might have changed fields, so it **marks every attribute on `pr_record` as expired** in memory.
  2. When your very next line reads `str(pr_record.id)` to pass into `analyze_pr.apply_async(...)`, SQLAlchemy automatically fires a **hidden synchronous lazy-load `SELECT` query** to re-fetch `id` from Postgres.
  3. Inside an `async def` route, synchronous implicit I/O is illegal and immediately crashes with **`sqlalchemy.exc.MissingGreenlet`**! Setting `expire_on_commit=False` keeps committed attributes readable in RAM with zero extra DB round-trip.
* **Lines to Tell the Interviewer:**
  > *"By default SQLAlchemy expires object attributes right after `commit()`, so reading `pr_record.id` on the next line triggers a hidden synchronous lazy-load query—crashing async FastAPI with `MissingGreenlet`. Setting `expire_on_commit=False` keeps `pr_record.id` safely readable in memory."*

### Q29. What is `pool_pre_ping=True`, and why is it useful in cloud databases?
* **Detailed Explanation:** Opening a fresh TCP + TLS + Postgres authentication handshake takes noticeable milliseconds, so SQLAlchemy keeps warm connections open in a **connection pool**.
  * **The Cloud Trap:** AWS VPC idle NAT/firewall timers or RDS maintenance failovers can silently kill an idle TCP connection sitting in a Pod's pool overnight without telling Python! The next PR arriving in the morning borrows that dead socket and crashes with `ConnectionDoesNotExistError` / broken pipe.
  * **`pool_pre_ping=True`** executes a lightweight ping (`SELECT 1` equivalent in driver protocol) right before lending a connection out—if dead, SQLAlchemy transparently closes it, opens a healthy one, and your PR handler never notices.
* **Lines to Tell the Interviewer:**
  > *"`pool_pre_ping=True` runs a tiny liveness check before reusing a pooled Postgres connection, so if AWS silently dropped an idle socket overnight, SQLAlchemy cleanly reconnects in the background instead of crashing the next webhook with a broken-pipe error."*

### Q30. How does `learner` update the `patterns` table without creating duplicate pattern rows (`ON CONFLICT DO UPDATE`)?
* **Detailed Explanation:** Naive read-then-write code (`SELECT pattern` $\rightarrow$ if found `UPDATE frequency + 1` else `INSERT`) breaks under concurrent merged PRs and makes 2 database round-trips per finding.
  * Instead, [`services/learner/main.py`](../services/learner/main.py#L39-L51) uses PostgreSQL's native **`INSERT ... ON CONFLICT (repo_full_name, pattern_text) DO UPDATE SET frequency = Pattern.frequency + 1`**.
  * Backed by `UniqueConstraint("repo_full_name", "pattern_text", name="uq_repo_pattern")`, PostgreSQL executes either an atomic insert (`frequency = 1`) or atomic counter increment (`frequency + 1`) inside **one single acid-safe database operation**, completely immune to duplicate rows or race conditions.
* **Lines to Tell the Interviewer:**
  > *"Using our `uq_repo_pattern` unique constraint on `(repo_full_name, pattern_text)`, `learner` runs PostgreSQL's atomic `ON CONFLICT DO UPDATE` upsert—inserting brand-new patterns at frequency 1 or incrementing `frequency + 1` in one race-proof query."*

### Q31. Why did `evaluate.py` convert `postgresql+asyncpg://` to `postgresql://` (`psycopg2`)?
* **Detailed Explanation:** Kubernetes mounts the exact same `app-secrets` `DATABASE_URL` (`postgresql+asyncpg://...`) into every microservice Pod and Job so secrets never have to be duplicated per format.
  * FastAPI services need `+asyncpg` for asyncio concurrency, whereas [`scripts/evaluate.py`](../scripts/evaluate.py) is a **standalone synchronous batch script** driving the synchronous **RAGAS** `evaluate()` library inside a one-shot Kubernetes `Job`.
  * Because standard `psycopg2.connect(...)` rejects the `+asyncpg` SQLAlchemy scheme prefix, [`scripts/evaluate.py`](../scripts/evaluate.py) cleanly strips `"+asyncpg"` from the string (`.replace("postgresql+asyncpg://", "postgresql://")`)—reusing the exact same Kubernetes secret without needing an extra secret key!
* **Lines to Tell the Interviewer:**
  > *"`app-secrets` stores one shared `DATABASE_URL` formatted with `+asyncpg` for our async FastAPI services, while `evaluate.py` is a synchronous RAGAS batch script using `psycopg2`. Replacing `+asyncpg://` with `postgresql://` lets the Job connect cleanly using the exact same secret."*

### Q32. Why do you use Alembic instead of running `CREATE TABLE` SQL manually?
* **Detailed Explanation:** Manual SQL breaks quickly across local dev laptops, staging, and production: nobody remembers which developer ran which `ALTER TABLE` manually, causing mysterious `column does not exist` crashes in prod.
  * **Alembic acts like Git for your database schema:** Every schema change is committed as an ordered Python migration script (e.g., `fd60e0b17b18_initial_schema` $\rightarrow$ `4acff7d52c5d_add_code_snippet_to_findings`), while PostgreSQL tracks the exact active version in the `alembic_version` table.
  * Running `alembic upgrade head` automatically applies **only** missing migrations in exact order, keeping every environment 100% identical.
* **Lines to Tell the Interviewer:**
  > *"Alembic versions database schema changes in Git just like application code—for example, cleanly upgrading from the initial schema to adding `code_snippet` on `findings` for RAGAS—and tracks applied state inside `alembic_version` so every environment stays identical."*

### Q33. Why did you run Alembic migrations as a standalone Kubernetes `Job` (`db-migrate`) instead of inside pod startup commands?
* **Detailed Explanation:** Imagine placing `alembic upgrade head && uvicorn main:app` inside your Deployment startup `CMD`:
  1. When `webhook` (`replicas: 2`) or `orchestrator` (`replicas: 2–6`) deploys, Kubernetes boots multiple Pods at the **exact same millisecond**.
  2. Both Pods try running `CREATE TABLE` / `ALTER TABLE` and updating `alembic_version` concurrently on PostgreSQL, which acquires exclusive DDL locks—causing **race conditions, lock contention, failed `alembic_version` writes, and Pods stuck in `CrashLoopBackOff`**.
  3. Moving migrations into a dedicated one-shot Kubernetes `Job` ([`migration-job.yaml`](../infra/k8s/migration-job.yaml), `restartPolicy: Never`) guarantees migrations run **once deterministically** before application traffic touches the new schema.
* **Lines to Tell the Interviewer:**
  > *"With multiple pod replicas starting simultaneously during rolling deployments, putting `alembic upgrade head` inside container boot scripts creates DDL lock races and crash loops. Isolating migrations into a standalone `db-migrate` Kubernetes Job ensures schema updates run once cleanly before pods serve traffic."*

---

## 5. AI / LangGraph / `orchestrator` / `reviewer` / `learner` / RAGAS

### Q34. Why use 4 parallel AI agents (`static_analysis`, `security`, `style`, `architecture`) instead of one big prompt?
* **Detailed Explanation:** Combining unrelated review domains into one mega-prompt degrades both accuracy and speed:
  1. **Eliminates Attention Decay ("Lost in the Middle"):** Asking one model to hunt simultaneously for SQL injection, variable naming style, unused imports, and database schema coupling causes the LLM to emit vague advice (*"consider refactoring this"*) and miss subtle vulnerabilities.
  2. **Parallel Speed via LangGraph `Send`:** Running 4 specialist prompts concurrently finishes roughly in the time of the single slowest call (~15–20s) rather than stacking 4 calls sequentially ($4 \times 15\text{s} = 60\text{s}$).
  3. **Modular Observability & Upgrades:** Because each agent is its own LangGraph node, Langfuse logs per-agent latency/token cost, and you can upgrade just the `security` agent to a heavier model (or pair it with deterministic Semgrep/Gitleaks) without inflating cost across all 4.
* **Lines to Tell the Interviewer:**
  > *"Stuffing security checks, static bugs, formatting, and architecture into one huge prompt causes attention decay—the LLM gives vague advice and misses subtle bugs. Splitting into 4 specialized LangGraph agents improves accuracy, lets us track cost per agent in Langfuse, and running them in parallel keeps latency near a single call."*

### Q35. Why did you choose `gpt-4o-mini` instead of a heavier model?
* **Detailed Explanation:** Because **every single new/updated PR push fans out to 4 parallel LLM calls**, model unit economics directly govern cost and response speed:
  1. **Lower Latency & Token Cost:** `gpt-4o-mini` responds rapidly (~seconds) at a fraction of heavyweight reasoning model pricing, making automatic per-commit AI reviews economically viable even during rapid PR iterations.
  2. **Reliable Structured JSON Output:** With focused single-domain prompts, `gpt-4o-mini` consistently produces valid JSON arrays (`file`, `line`, `severity`, `message`, `code_snippet`) parsed cleanly by `parse_json_response`.
  3. **Per-Agent Swappability:** Because LangGraph abstracts the model client per node in [`services/orchestrator/graph.py`](../services/orchestrator/graph.py), moving only `security` or `architecture` onto a stronger model later is a single-line config change.
* **Lines to Tell the Interviewer:**
  > *"Since every PR triggers 4 parallel LLM calls, `gpt-4o-mini` gives us fast response times, solid structured JSON compliance, and low token cost per commit—and because each agent is isolated in LangGraph, we can swap just Security or Architecture to a frontier model later without rewriting anything."*

### Q36. In LangGraph `GraphState`, why is `findings` defined as `Annotated[list[dict], operator.add]`? What breaks if you remove `operator.add`?
* **Detailed Explanation:** Look at `GraphState` in [`services/orchestrator/graph.py`](../services/orchestrator/graph.py):
  1. When 4 agents (`static_analysis`, `security`, `style`, `architecture`) run in parallel during the same superstep, each node returns `{"findings": [...]}`.
  2. **Without `operator.add` (What breaks):** LangGraph uses **last-write-wins overwrite semantics** by default for regular fields—so whichever parallel agent finishes 4th overwrites `state["findings"]`, silently wiping out all bugs found by the first 3 agents!
  3. **With `Annotated[list[dict], operator.add]`:** `operator.add` acts as a state **reducer**—telling LangGraph to concatenate all 4 returned lists (`list1 + list2 + list3 + list4`) safely before proceeding to `merge_node`.
* **Lines to Tell the Interviewer:**
  > *"Without `operator.add`, LangGraph treats dictionary updates as last-write-wins, so the 4th parallel agent to finish overwrites all findings from the first three. Annotating `findings` with `operator.add` turns it into a reducer that appends all four lists together safely."*

### Q37. Why do you still have a `merge_node` after the 4 agents finish?
* **Detailed Explanation:** Concatenating lists with `operator.add` preserves all output, **but it does not remove duplicates** or prepare a clean payload:
  1. Two runs or overlapping insights could leave duplicate findings in the combined list.
  2. In [`merge_node`](../services/orchestrator/graph.py#L76-L85), LangGraph converges all 4 parallel branches into one node and builds a `seen` set keyed by `(file, line, agent, message)` to strip exact duplicates cleanly before saving rows to RDS (`findings`) and calling `reviewer`.
* **Lines to Tell the Interviewer:**
  > *"`operator.add` combines all 4 agents' lists together, and `merge_node` converges those parallel branches afterward to deduplicate any repeated findings before persisting them to Postgres and calling `reviewer`."*

### Q38. How do you stop the pipeline from crashing when the LLM wraps JSON inside markdown ```` ```json ... ``` ```` blocks or outputs malformed JSON?
* **Detailed Explanation:** Real LLMs routinely wrap JSON arrays in markdown code fences (` ```json [...] ``` `) or occasionally break syntax on tricky quotes inside `code_snippet`:
  1. **Regex Fences Stripping:** [`parse_json_response`](../services/orchestrator/graph.py#L31-L40) matches `r"```(?:json)?\s*([\s\S]*?)```"` to extract only the raw JSON body inside markdown fences.
  2. **Graceful `try/except` Fallback:** `json.loads()` runs inside `try/except Exception:` returning `[]` on failure. Because all 4 agents run independently, malformed output from one agent degrades cleanly to 0 findings for that single agent rather than crashing the entire PR review! *(Production polish: check `isinstance(parsed, list)` so a single JSON object `{...}` never trips list iteration.)*
* **Lines to Tell the Interviewer:**
  > *"LLMs love wrapping JSON in markdown backticks or adding chatter. `parse_json_response` uses regex to extract JSON from inside code fences and wraps `json.loads` in `try/except` returning `[]`—so one badly formatted output degrades cleanly for that single agent instead of crashing the other three."*

### Q39. How does the Style agent know your team's past coding habits (`learner` feedback loop)?
* **Detailed Explanation:** This closes the loop between historical PR reviews and new PRs:
  1. **Recording (`learner` on PR merge):** Whenever a PR is merged, `learner:8004/learn` reads `"warning"` and `"error"` findings from RDS and upserts them into `patterns` (`frequency + 1`).
  2. **Retrieval (`orchestrator` on new PR):** Before running LangGraph, `orchestrator` queries `Pattern` for that `repo_full_name` ordered by `frequency DESC LIMIT 10`.
  3. **Dynamic Injection (`_style_prompt`):** Those top 10 patterns live in `GraphState["patterns"]`, and the `style` node calls `_style_prompt(state)` dynamically so the Style LLM specifically checks for mistakes this exact repo tends to make repeatedly.
* **Lines to Tell the Interviewer:**
  > *"When a PR merges, `learner` upserts recurring `warning` and `error` findings into the PostgreSQL `patterns` table, incrementing `frequency`. When a new PR opens in that repo, `orchestrator` fetches the top 10 most frequent patterns and dynamically injects them into the Style agent's prompt so it remembers the team's recurring habits."*

### Q40. What happens if `orchestrator` picks a line number that GitHub won't accept (`HTTP 422 Unprocessable Entity`) when posting inline comments?
* **Detailed Explanation:** GitHub's Pull Request Reviews API validates every object inside the `"comments"` array strictly—requiring `path`, integer `line`, and `"side": "RIGHT"` to land inside an active diff hunk on the latest commit.
  * LLMs reading raw unified diff headers (`@@ +40,5 @@`) occasionally miss by 1–2 lines, or a developer pushes a new commit mid-review, causing GitHub to reject the entire request with **`422 Unprocessable Entity`**.
  * **Graceful Degradation ([`services/reviewer/main.py`](../services/reviewer/main.py#L97-L103)):** Instead of failing and dropping all feedback, `reviewer` explicitly checks `if response.status_code == 422:` and immediately retries the exact same `/pulls/{pr_number}/reviews` endpoint **without the `comments` array**, posting the top-level markdown `summary` (`_build_summary`) so the developer still sees every single file, line, and explanation in the Conversation tab!
* **Lines to Tell the Interviewer:**
  > *"If an LLM guesses a line number outside GitHub's active diff hunk, GitHub rejects the inline comments batch with `422 Unprocessable Entity`. In `reviewer`, we catch `422` and immediately retry the `/reviews` endpoint with only the formatted summary body, ensuring the developer never loses the review findings."*

### Q41. What happens if OpenAI is down or returns `429 Too Many Requests`? How would you make retries production-safe?
* **Detailed Explanation:** Let's trace **current timeouts vs production retry hardening**:
  * **Current Behavior:** Every HTTP hop enforces strict `httpx` timeouts (`10s` `gateway` $\rightarrow$ `webhook`, `120s` `webhook-worker` $\rightarrow$ `orchestrator`, `60s` `orchestrator` $\rightarrow$ `reviewer`, `30s` GitHub API) so an OpenAI stall cannot hang workers indefinitely, and `orchestrator` saves `Finding` rows before calling `reviewer` (catching `httpx.HTTPError`).
  * **What Breaks at Heavy Scale & Production Fix:** Under burst load, OpenAI returns `429 RateLimitError`. Raising/propagating transient failures cleanly and decorating `analyze_pr` in `services/webhook/worker.py` with Celery **`autoretry_for=(httpx.HTTPError,)`**, **`retry_backoff=True`** (exponential backoff + random jitter so 50 failed tasks don't slam OpenAI at the exact same second), **`max_retries=5`**, and a **Dead Letter Queue (DLQ)** survives multi-minute outages cleanly.
* **Lines to Tell the Interviewer:**
  > *"Right now we enforce strict `httpx` timeouts—like `120s` on worker-to-orchestrator calls—so workers never hang forever. For heavy production scale, I'd configure Celery `autoretry_for` with exponential backoff and random jitter on `429`/`5xx` errors, plus a Dead Letter Queue after max retries."*

### Q42. How do you measure if a prompt change actually improved review quality or caused hallucinations (`scripts/evaluate.py` & RAGAS)?
* **Detailed Explanation:** Prompt engineering without automated metrics is blind guesswork—tweaking instructions to fix style often causes regressions elsewhere:
  1. [`scripts/evaluate.py`](../scripts/evaluate.py) connects synchronously (`psycopg2`) to PostgreSQL RDS and queries the **latest 50 `findings`** joined with `pull_requests` alongside the saved **`code_snippet`** column (added in Alembic migration `4acff7d52c5d`).
  2. It formats each `(question/prompt, answer=finding.message, contexts=[code_snippet])` into a dataset and evaluates **RAGAS `faithfulness`** and **`answer_relevancy`**.
  3. Triggered manually or weekly every Monday at 09:00 UTC via [`.github/workflows/evaluate.yml`](../.github/workflows/evaluate.yml) on EKS (`evaluate-job.yaml`), it enforces a hard CI quality gate: if mean `faithfulness < 0.7`, the process exits with code `1` so prompt regressions fail loudly.
* **Lines to Tell the Interviewer:**
  > *"Instead of guessing whether a prompt tweak helped, our scheduled `evaluate.py` Kubernetes Job pulls the latest 50 findings plus their saved `code_snippet` context from RDS and scores them with RAGAS. If mean faithfulness drops below `0.7`, it exits with code `1` to flag hallucinations automatically."*

### Q43. What do the RAGAS `Faithfulness` and `Answer Relevancy` metrics measure here, and why fail the job below `0.7`?
* **Detailed Explanation:** Each RAGAS metric catches a distinct failure mode in AI code reviews:
  * **`Faithfulness` (Anti-Hallucination):** Measures whether claims in the AI's review comment (`answer`) are actually supported by the saved `code_snippet` (`context`)—for example, catching an agent that falsely claims *"variable `token` isn't checked"* when `if not token:` is right there in the snippet.
  * **`Answer Relevancy` (Signal Quality):** Measures whether the explanation directly answers the review task cleanly rather than rambling off-topic boilerplate.
  * **Why `< 0.7` fails CI:** Setting `0.7` in [`scripts/evaluate.py`](../scripts/evaluate.py) enforces a concrete quality floor without rejecting tiny paraphrasing nuances, blocking bad prompt changes from silently shipping degraded reviews.
* **Lines to Tell the Interviewer:**
  > *"Faithfulness checks whether the AI's comment is genuinely grounded in the saved `code_snippet` rather than hallucinating fake variables or bugs, while Answer Relevancy verifies the advice stays on point. Enforcing a `0.7` faithfulness threshold acts as an automated regression gate against hallucinations."*

### Q44. How does **Langfuse** help you debug LLM prompts, latency, and OpenAI token costs?
* **Detailed Explanation:** Because `orchestrator` runs 4 parallel agents per PR plus `evaluate.py` runs batch evals, tracking spend and performance manually via `print()` is impossible:
  * By simply swapping `from openai import OpenAI` $\rightarrow$ **`from langfuse.openai import OpenAI`** inside [`services/orchestrator/graph.py`](../services/orchestrator/graph.py), Langfuse instruments every OpenAI completion automatically using `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, and `LANGFUSE_SECRET_KEY` injected from Kubernetes `ConfigMap`/`Secret`.
  * In the Langfuse UI, you can inspect exact rendered prompts (including injected `patterns`), raw LLM outputs (helpful when debugging JSON parsing), p95 latency per agent (`security` vs `style`), and exact prompt/completion dollar costs per PR.
* **Lines to Tell the Interviewer:**
  > *"Using `from langfuse.openai import OpenAI` in `graph.py` traces every single agent completion with just a one-line wrapper—giving us full visibility into exact prompts sent, raw LLM outputs, latency per agent, and token cost in the Langfuse dashboard."*

---

## 6. Kubernetes (`infra/k8s/`)

### Q45. Walk me through how traffic travels from GitHub into your `gateway` pods (Ingress $\rightarrow$ Service $\rightarrow$ Deployment $\rightarrow$ Pod).
* **Detailed Explanation:** Every hop from GitHub's servers into Python works across four Kubernetes layers ([`ingress.yaml`](../infra/k8s/ingress.yaml) and [`gateway.yaml`](../infra/k8s/gateway.yaml)):
  1. **AWS ALB (`gateway-ingress`):** GitHub posts to port `80` on the internet-facing ALB provisioned by AWS Load Balancer Controller (`ingressClassName: alb`).
  2. **Ingress Rules:** Path `/` routes to backend Kubernetes Service `gateway` on port `8000`, while `alb.ingress.kubernetes.io/healthcheck-path: /health` ensures only healthy targets stay in rotation.
  3. **Service (`ClusterIP`, `gateway:8000`) & VPC CNI:** Because `alb.ingress.kubernetes.io/target-type: ip` is set, the ALB bypasses EC2 `NodePort` hops and routes directly to the private VPC IPs of Pods matching label `app: gateway`.
  4. **Pod Container (`uvicorn :8000`):** Inside the selected Pod, container port `8000` delivers the TCP stream straight to FastAPI (`POST /webhook/github` or `GET /health`).
* **Lines to Tell the Interviewer:**
  > *"GitHub sends traffic to port `80` on our internet-facing AWS ALB from `ingress.yaml`. The Ingress targets the `gateway` ClusterIP service on port `8000`, and because we configured `target-type: ip`, the ALB sends packets straight to the VPC IPs of healthy `gateway` pods listening on `8000` without an extra EC2 NodePort bounce."*

### Q46. How do Deployments and Services know which Pods belong to them (`selector` vs `template.metadata.labels`)?
* **Detailed Explanation:** Beginners often assume Kubernetes links a `Service` named `gateway` to a `Deployment` named `gateway` by their resource names. That's false—**names do nothing for routing**; **labels** connect everything (see comments in [`gateway.yaml`](../infra/k8s/gateway.yaml#L11-L34)):
  1. **`template.metadata.labels` (`app: gateway`):** Inside the Deployment's Pod blueprint, this attaches the key-value tag `app: gateway` to every created Pod.
  2. **Deployment `spec.selector.matchLabels`:** Tells the Deployment controller *"Count Pods carrying `app: gateway`; if fewer than `replicas: 2`, spin up replacements."*
  3. **Service `spec.selector`:** Tells `gateway` Service (and endpoints controller) *"Send incoming `:8000` traffic strictly to ready Pods carrying `app: gateway`."* If one tag had a typo (`app: web`), zero traffic would ever reach the Pods!
* **Lines to Tell the Interviewer:**
  > *"Deployments and Services connect using labels, never resource names. `template.metadata.labels` stamps `app: gateway` onto each Pod, the Deployment `selector.matchLabels` ensures 2 Pods with that tag stay running, and the Service `selector` dynamically routes traffic to any ready Pod wearing that matching label."*

### Q47. Does `targetPort: 8000` treat `GET` and `POST` differently?
* **Detailed Explanation:** No—because Kubernetes Services and container ports operate at **Layer 4 (TCP)**, while HTTP methods (`GET`, `POST`), URL paths (`/health`, `/webhook/github`), and headers belong to **Layer 7 (Application HTTP)**:
  * Both `GET /health` from the ALB/Kubernetes probes and `POST /webhook/github` from GitHub simply travel as raw TCP packets to Pod IP `:8000` (`targetPort: 8000`).
  * Only once inside the container does Uvicorn + FastAPI parse the Layer 7 HTTP verb/path and dispatch to either `health()` or `github_webhook()`.
* **Lines to Tell the Interviewer:**
  > *"No—Kubernetes Services route packets at Layer 4 TCP, so `targetPort: 8000` forwards all connections identically without inspecting HTTP methods. Once inside the Pod, FastAPI inspects Layer 7 paths and methods to route `GET /health` versus `POST /webhook/github`."*

### Q48. Why use **ALB alone** (`ingressClassName: alb` with `target-type: ip`) instead of **ALB + NGINX Ingress**?
* **Detailed Explanation:** Stacking an AWS Load Balancer in front of an NGINX Ingress Deployment inside EKS adds complexity without solving any requirement we currently have:
  * **Fewer Network Hops (`target-type: ip`):** ALB $\rightarrow$ Pod IP directly beats ALB $\rightarrow$ NodePort $\rightarrow$ NGINX Pod $\rightarrow$ `gateway` Pod.
  * **Saves Scarce EC2 RAM/CPU:** On three `t3.small` nodes (2 GiB RAM each), skipping extra NGINX Ingress controller pods saves memory and operational maintenance for our 7 app Deployments.
  * **Native AWS Integration:** The AWS Load Balancer Controller gives direct ALB target-group `/health` checks and clean one-annotation ACM HTTPS/TLS termination. *(We'd only add NGINX if we needed complex custom Lua scripting or multi-cloud portability off AWS.)*
* **Lines to Tell the Interviewer:**
  > *"On AWS EKS, the AWS Load Balancer Controller lets our ALB route directly to Pod VPC IPs via `target-type: ip`. Skipping an extra NGINX layer avoids an additional network hop, saves CPU and memory on our three `t3.small` nodes, and gives us native ALB target-group health checks."*

### Q49. Why is `gateway-lb` (`type: LoadBalancer`) commented out in `gateway.yaml`, and what happens if both it and `gateway-ingress` are active?
* **Detailed Explanation:** Look at [`infra/k8s/gateway.yaml`](../infra/k8s/gateway.yaml): `gateway` (`type: ClusterIP`) is active for `gateway-ingress`, while `gateway-lb` (`type: LoadBalancer`) is intentionally commented out at the bottom:
  1. **What happens if both are active ("Two Bills" bug):** AWS Load Balancer Controller creates a Layer-7 **ALB** for `gateway-ingress`, AND the EKS Cloud Controller Manager simultaneously provisions a separate Layer-4 **Classic/Network Load Balancer** for `gateway-lb`. Both point to the exact same 2 `gateway` Pods, **doubling monthly AWS load balancer costs** (~$16–22+ each per month plus two public DNS URLs).
  2. Keeping `gateway-lb` commented preserves it purely as a quick standalone Layer-4 testing fallback if someone wants to bypass `ingress.yaml` temporarily.
* **Lines to Tell the Interviewer:**
  > *"If both `gateway-lb` and `gateway-ingress` are active together, AWS spins up two separate public load balancers pointing at the same two pods—giving us two AWS bills. Keeping `gateway-lb` commented out routes production through the single ALB Ingress while keeping it documented if needed for quick direct testing."*

### Q50. What is the difference between `ClusterIP` and `LoadBalancer` Services?
* **Detailed Explanation:** Every Kubernetes Service type controls *who* can reach a group of Pods:
  * **`ClusterIP` (Used by all 5 microservices: `gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`):** Allocates a private virtual IP inside the EKS cluster only. Cannot be reached from the internet; `webhook:8001` or `orchestrator:8002` talk privately inside the cluster, and `gateway` acts as the internal backend for `gateway-ingress`.
  * **`LoadBalancer` (`gateway-lb` when uncommented):** Instructs AWS to provision a dedicated external Cloud Load Balancer (CLB/NLB) with a public IP/DNS forwarding directly to Pods—expensive if created per service.
* **Lines to Tell the Interviewer:**
  > *"`ClusterIP` exposes Pods on an internal-only cluster IP/DNS so services talk privately (`http://orchestrator:8002`) and Ingress has a backend target. `LoadBalancer` provisions a dedicated public AWS load balancer—which we avoided duplicating by terminating public traffic on our single ALB Ingress."*

### Q51. How do microservices inside EKS find each other by name (e.g., `http://orchestrator:8002`)?
* **Detailed Explanation:** Pods constantly get killed and recreated with brand-new ephemeral VPC IP addresses during rollouts or crashes, so hardcoding Pod IPs never works.
  1. Kubernetes runs **CoreDNS** inside `kube-system` and populates `/etc/resolv.conf` inside every Pod with `search default.svc.cluster.local ...`.
  2. When `webhook-worker` calls `http://orchestrator:8002/analyze`, CoreDNS resolves `orchestrator` to the **stable virtual `ClusterIP`** of Service `orchestrator` ([`orchestrator.yaml`](../infra/k8s/orchestrator.yaml#L50-L59)).
  3. **`kube-proxy`** intercepts traffic aimed at that `ClusterIP` and load-balances it across whichever `orchestrator` Pods (`2` to `6` replicas via HPA) currently pass `/health`.
* **Lines to Tell the Interviewer:**
  > *"Kubernetes CoreDNS automatically registers every `ClusterIP` Service name, resolving `http://orchestrator:8002` to a stable virtual cluster IP—and `kube-proxy` distributes requests across only the healthy Pod IPs behind it, even as Pods restart or autoscale."*

### Q52. What is the difference between a `livenessProbe` and a `readinessProbe`, and how do they give zero-downtime deployments?
* **Detailed Explanation:** All 5 HTTP Deployments (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`) configure both HTTP probes (`path: /health`):
  * **`readinessProbe` (`initialDelaySeconds: 5`, `periodSeconds: 10`) — *"Can this Pod serve live requests?"*** During a CI rolling deployment (`kubectl set image`), a brand-new Pod boots Python/Uvicorn for several seconds. Until `/health` returns `200 OK`, Kubernetes keeps the new Pod **out** of Service endpoints and ALB Target Groups—keeping 100% of live traffic on the old Pods (`0` dropped webhooks / `0` `502`s) and only killing old Pods after new ones pass readiness.
  * **`livenessProbe` (`initialDelaySeconds: 10`, `periodSeconds: 30`) — *"Is this Pod alive or deadlocked?"*** If a container freezes in an infinite loop or hung deadlock, failing `livenessProbe` tells Kubelet to restart that container automatically.
* **Lines to Tell the Interviewer:**
  > *"`readinessProbe` controls traffic routing—during rolling updates, Kubernetes keeps live requests on old Pods and sends zero traffic to new Pods until `/health` returns `200`, preventing `502` drops. Meanwhile, `livenessProbe` detects frozen processes and restarts stuck containers automatically."*

### Q53. Why do `webhook-worker` and `learner-worker` use `celery inspect ping` for their liveness probe instead of HTTP `/health`?
* **Detailed Explanation:** Look at [`webhook-worker.yaml`](../infra/k8s/webhook-worker.yaml) and [`learner-worker.yaml`](../infra/k8s/learner-worker.yaml): Celery workers don't run Uvicorn, expose **no `ports:`**, and don't listen on any TCP port—they only make *outbound* connections (`BRPOP` to Redis, `POST` to `orchestrator`/`learner`).
  * An `httpGet` probe would immediately fail connection-refused and lock workers into `CrashLoopBackOff`.
  * Instead, Kubelet runs an **`exec` command probe** inside the container: `["celery", "-A", "worker", "inspect", "ping", "--timeout=10"]`, which round-trips a control ping over Redis to verify the Celery worker event loop is genuinely responsive (and workers have no `readinessProbe` because no Service routes HTTP traffic to them).
* **Lines to Tell the Interviewer:**
  > *"Celery workers don't run a web server or open any incoming ports, so an HTTP `/health` check wouldn't exist. Instead, we use an `exec` probe running `celery inspect ping` over Redis inside the container to verify the worker process is healthy and responsive."*

### Q54. Explain `requests` vs `limits` for CPU and RAM—what happens if a pod exceeds its CPU limit vs its memory limit?
* **Detailed Explanation:** Every app/worker Pod declares `requests: {cpu: 200m, memory: 256Mi}` and `limits: {cpu: 500m, memory: 512Mi}`:
  * **`requests` (Guaranteed Scheduling Floor):** Tells the Kubernetes Scheduler *"Only place this Pod on an EC2 node that has at least `0.2` CPU and `256Mi` RAM free."* Also serves as the denominator for HPA CPU percentage (`70%` of `200m` = `140m`).
  * **`limits` (Hard Ceiling — CPU Throttles vs RAM Kills!):**
    1. **Exceeding CPU (`500m`):** CPU is compressible—Linux CFS kernel throttles the container slightly slower until the next period without killing anything.
    2. **Exceeding Memory (`512Mi`):** RAM cannot be throttled—if a massive diff leaks memory past `512Mi`, the Linux kernel immediately kills the container with **`OOMKilled` (Exit Code `137`)** so one runaway Pod never crashes the entire `t3.small` node and its neighboring Pods.
* **Lines to Tell the Interviewer:**
  > *"`requests` reserve minimum CPU and RAM on an EC2 node when scheduling (and anchor HPA math), while `limits` cap burst usage. Exceeding the CPU limit merely throttles compute cleanly, whereas exceeding the memory limit triggers `OOMKilled` (`137`) to protect other Pods sharing the node."*

### Q55. How does the Horizontal Pod Autoscaler (`orchestrator-hpa`) decide when to scale `orchestrator` between 2 and 6 pods?
* **Detailed Explanation:** Look at [`infra/k8s/hpa.yaml`](../infra/k8s/hpa.yaml):
  1. Kubernetes Metrics Server samples actual CPU usage of running `orchestrator` Pods every ~15s and compares it against `requests.cpu` (`200m`).
  2. When mean CPU utilization crosses **`averageUtilization: 70` (`140m`)**, HPA calculates desired replicas via `ceil(current_replicas * (current_cpu_pct / 70))`, clamping strictly between **`minReplicas: 2`** and **`maxReplicas: 6`**.
  3. When PR bursts subside and CPU drops below 70%, HPA gradually scales Pods back down toward `2` after its default cooldown stabilization window so flapping doesn't occur.
* **Lines to Tell the Interviewer:**
  > *"Metrics Server monitors `orchestrator`'s average CPU against its `200m` request. Whenever average utilization crosses `70%`, the HPA scales replicas up between `2` and `6`, and scales back down cleanly once the PR burst finishes."*

### Q56. Why does `orchestrator` auto-scale while `gateway` stays fixed at 2 replicas?
* **Detailed Explanation:** Each service carries vastly different computational costs per request:
  * **`gateway` (`replicas: 2` fixed):** Performs one tiny HMAC-SHA256 hash in milliseconds and proxies raw bytes via async `httpx`. Even dozens of simultaneous webhooks consume negligible CPU/RAM across 2 Pods spanning 2 AZs.
  * **`orchestrator` (`minReplicas: 2, maxReplicas: 6`):** Downloads large git diffs, queries Postgres, constructs 4 parallel prompt payloads, runs `graph.ainvoke` with Langfuse tracing, parses JSON responses, and bulk-inserts `findings`—making it the natural scale-out bottleneck when concurrent PRs arrive.
* **Lines to Tell the Interviewer:**
  > *"`gateway` only runs a sub-millisecond HMAC check and forwards bytes asynchronously, so 2 replicas handle bursts effortlessly. `orchestrator` downloads diffs, drives 4 parallel LangGraph agents, parses JSON, and writes findings, so auto-scaling `2` to `6` Pods targets compute where traffic spikes actually hit."*

### Q57. What is the difference between a `ConfigMap` and a `Secret`? Why keep them separate from Docker images?
* **Detailed Explanation:** All Deployments mount both via `envFrom` (`app-config` + `app-secrets`):
  * **`ConfigMap` (`infra/k8s/configmap.yaml`):** Plain key-value configuration safe for source control—internal URLs (`http://webhook:8001`, `REDIS_URL`), `LANGFUSE_HOST`, non-sensitive feature settings.
  * **`Secret` (`infra/k8s/secret.yaml`):** Sensitive credentials—`DATABASE_URL` password, `GITHUB_WEBHOOK_SECRET`, `GITHUB_APP_PRIVATE_KEY`, `OPENAI_API_KEY`, Langfuse secret key—stored Base64-encoded inside EKS `etcd` (and injected only where needed, e.g., `evaluate-job.yaml` injects only 2 keys).
  * **Why keep out of Docker images:** Baking secrets into ECR images compromises keys to anyone with image pull access, and separating config lets you change `LANGFUSE_HOST` or rotate an API key via `kubectl apply` + pod restart without rebuilding 6 Docker images.
* **Lines to Tell the Interviewer:**
  > *"`ConfigMap` holds non-sensitive runtime URLs like `REDIS_URL` and `LANGFUSE_HOST`, while `Secret` protects passwords, OpenAI keys, and our GitHub RSA private key. Keeping both decoupled from Docker images prevents credentials from leaking into ECR/Git and lets us update settings without rebuilding containers."*

---

## 7. AWS & Terraform (`infra/terraform/`)

### Q58. Why use Terraform before applying Kubernetes manifests?
* **Detailed Explanation:** Kubernetes has a strict dependency boundary—it schedules containers *inside* an existing cluster, **not** the cloud network underneath it:
  1. `infra/terraform/main.tf` provisions the entire AWS foundation first: VPC, subnets, Internet Gateway, Security Groups, EKS cluster + managed `t3.small` node group, RDS PostgreSQL, ElastiCache Redis, S3 bucket, 6 private ECR registries, and LBC IAM policies.
  2. Only *after* `terraform apply` finishes (and outputs live endpoints like `rds_endpoint`, `redis_endpoint`, `ecr_*_url`, and `eks_cluster_name`) can `aws eks update-kubeconfig` + `kubectl apply -f infra/k8s/` deploy your containers onto that cluster.
* **Lines to Tell the Interviewer:**
  > *"Kubernetes YAML manages workloads inside a cluster, but it can't provision AWS VPCs, subnets, EKS nodes, RDS databases, or ECR repos. Terraform builds the reproducible cloud foundation first so Kubernetes manifests and CI/CD pipelines have live endpoints and compute to deploy into."*

### Q59. Why does your VPC span 2 Availability Zones (`us-east-1a`, `us-east-1b`)?
* **Detailed Explanation:** In [`infra/terraform/main.tf`](../infra/terraform/main.tf), `azs = ["us-east-1a", "us-east-1b"]` gives both mandatory AWS compatibility and high availability:
  1. **AWS Hard Requirement:** Both **Amazon EKS** and **AWS Application Load Balancers (ALBs)** strictly reject provisioning in a single AZ—AWS requires at least two AZs for multi-zone control-plane networking and ALB health.
  2. **Fault Tolerance:** Placing one `gateway` Pod in `us-east-1a` and one in `us-east-1b` (`replicas: 2`) keeps webhook intake online if an entire AWS datacenter zone suffers a power or network outage.
* **Lines to Tell the Interviewer:**
  > *"AWS requires at least two Availability Zones to provision both EKS clusters and Application Load Balancers, and spreading subnets across `us-east-1a` and `us-east-1b` ensures our `replicas: 2` microservices stay online if one AWS datacenter zone goes down."*

### Q60. Why did you set `enable_nat_gateway = false` in your staging VPC, and what would you change for strict production?
* **Detailed Explanation:** Outbound internet access from private subnets on AWS requires **NAT Gateways**, which cost ~$35/month per AZ (~$70/month across 2 AZs) plus per-GB data processing fees—often more than the database and cache combined!
  * **Staging Trade-Off:** Setting `enable_nat_gateway = false` with `map_public_ip_on_launch = true` lets EKS worker Pods reach `api.openai.com`, `api.github.com`, and ECR for **\$0** via the free AWS Internet Gateway—while RDS and Redis stay off the public internet via `publicly_accessible = false` and VPC Security Groups.
  * **Enterprise Production Upgrade:** Set `enable_nat_gateway = true` (one NAT Gateway per AZ) and place EKS worker nodes into **private subnets** so only the public ALB sits in public subnets and EC2 nodes have zero public IPs.
* **Lines to Tell the Interviewer:**
  > *"Turning off NAT Gateways (`enable_nat_gateway = false`) in staging saves ~\$70/month while letting Pods call OpenAI and GitHub through the free Internet Gateway—keeping RDS and Redis safely isolated with `publicly_accessible = false` and tight Security Groups. In strict production, I'd enable NAT Gateways across both AZs and move EKS nodes into private subnets."*

### Q61. Why use AWS **EKS** instead of installing Kubernetes on plain EC2 instances, and why `3x t3.small` nodes?
* **Detailed Explanation:** Self-managing Kubernetes control-plane servers (`kubeadm` on EC2) requires managing TLS certificate rotation, HA `etcd` quorums, and complex version upgrades by hand.
  * **Managed EKS (`cluster_version = "1.32"`):** AWS runs, patches, and scales the multi-AZ Kubernetes control plane and `etcd` reliably for ~$72/month while letting Terraform define worker node pools declaratively.
  * **Why `3x t3.small` (AWS Free Plan compatible):** New AWS Free Plan accounts block `t3.medium`. Each `t3.small` provides `2 vCPUs / 2 GiB RAM` (~`1.37 GiB` allocatable after EKS overhead) and max `11` pods/node (`9` non-DaemonSet). With 13 app/worker pods (`200m CPU / 256Mi RAM` each) plus `coredns` and `aws-load-balancer-controller`, `2x t3.small` runs out of RAM, whereas **`3x t3.small`** fits all 17 non-DaemonSet pods at ~$46/month (~$14/month cheaper than `2x t3.medium`). *(Trade-off: tight RAM headroom — bump `desired_size = 4` or move to `2x m7i-flex.large` when adding Prometheus/Grafana or heavy HPA scaling.)*
* **Lines to Tell the Interviewer:**
  > *"Managed EKS removes the operational burden of patching `etcd` and maintaining highly available Kubernetes control-plane nodes manually. Because AWS Free Plan accounts restrict `t3.medium`, we right-sized to three `t3.small` nodes (`min=2, desired=3, max=5`), which fit all 13 app pods plus CoreDNS and the ALB controller within VPC pod-IP and allocatable memory limits at lower cost—and we can scale to 4 nodes or `m7i-flex.large` when adding monitoring."*

### Q62. Why create 6 private **ECR** repositories instead of pulling images from public Docker Hub?
* **Detailed Explanation:** Terraform provisions 6 private registries (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`, `evaluate`):
  1. **Security & Privacy:** Keeps proprietary microservice code and internal DB schemas (`webhook` image includes `/db/`) completely private inside your AWS account (`789438508565`).
  2. **In-Region Speed & Zero Rate Limits:** Because ECR lives right inside `us-east-1`, EKS worker nodes authenticate automatically via their IAM role (`ec2` node role) and pull layers over AWS's private backbone without hitting public Docker Hub pull quotas (`ImagePullBackOff` during HPA scaling spikes).
  3. **Independent Versioning:** Having one ECR repo per deployable image lets GitHub Actions rebuild/push only the service that changed in a commit.
* **Lines to Tell the Interviewer:**
  > *"Private AWS ECR protects proprietary code, pulls images super quickly over AWS's `us-east-1` network straight into EKS via IAM permissions, and avoids Docker Hub anonymous pull rate limits that trigger `ImagePullBackOff` right when HPA tries to scale up during traffic bursts."*

### Q63. Why does the AWS Load Balancer Controller need its own IAM policy (`aws_iam_policy.lbc`)?
* **Detailed Explanation:** Writing `kind: Ingress` in Kubernetes YAML does **not** automatically build a cloud load balancer—something has to physically call AWS APIs (`elasticloadbalancing:CreateLoadBalancer`, `ec2:CreateSecurityGroup`, `elasticloadbalancing:RegisterTargets`, `acm:ListCertificates`).
  * The **AWS Load Balancer Controller** runs as a Pod inside `kube-system` watching for Ingress changes.
  * Without `aws_iam_policy.lbc` ([`infra/terraform/main.tf`](../infra/terraform/main.tf#L273-L317)), AWS IAM rejects its API calls with `AccessDenied`, and `gateway-ingress` stays stuck forever with no public ALB URL!
* **Lines to Tell the Interviewer:**
  > *"When we apply `ingress.yaml`, the AWS Load Balancer Controller Pod has to call AWS APIs—like `CreateLoadBalancer`, `CreateSecurityGroup`, and `RegisterTargets`—to build the physical ALB and update target groups. Without `aws_iam_policy.lbc`, AWS denies those calls with `AccessDenied`."*

### Q64. Currently you attached the LBC policy to the EKS node group IAM role—how would you tighten that in production (**IRSA**)?
* **Detailed Explanation:** Inspecting [`infra/terraform/main.tf`](../infra/terraform/main.tf) shows `aws_iam_role_policy_attachment.lbc` attaches to `module.eks.eks_managed_node_groups["default"].iam_role_name`.
  * **Staging Limitation:** Every Pod running on those EC2 worker nodes shares the node EC2 metadata role, meaning theoretically an application Pod like `gateway` could access LBC permissions via EC2 IMDS if compromised.
  * **Production Fix (IRSA / EKS Pod Identity):** Enable EKS OIDC (**IAM Roles for Service Accounts**), create an IAM role trusting *only* `system:serviceaccount:kube-system:aws-load-balancer-controller`, and keep application Pods isolated with zero AWS ALB/EC2 IAM rights!
* **Lines to Tell the Interviewer:**
  > *"In staging we attached `aws_iam_policy.lbc` to the node group IAM role for simplicity, which means all Pods on those nodes technically inherit it. In enterprise production, I'd switch to IRSA via EKS's OIDC provider so strictly the `aws-load-balancer-controller` ServiceAccount receives those AWS permissions—principle of least privilege."*

### Q65. Why provision an **S3** bucket (`ai-code-reviewer-reports-<AWS_ACCOUNT_ID>`) alongside PostgreSQL?
* **Detailed Explanation:** Databases (`RDS`) and object storage (`S3`) are optimized for completely different data sizes:
  * **PostgreSQL (`findings`, `patterns`, `pull_requests`):** Fast indexed querying over small structured rows (UUIDs, line numbers, short descriptions, counters).
  * **S3 (`ai-code-reviewer-reports-${data.aws_caller_identity.current.account_id}`):** Cheap, virtually unlimited blob storage for future bulky artifacts—such as exported RAGAS JSON/HTML evaluation reports, long archived review dumps (>90 days old), or diff snapshots—preventing 20 GB `db.t3.micro` disk bloat and slow RDS backups. The Account ID suffix guarantees global uniqueness and prevents `409 BucketAlreadyExists`.
* **Lines to Tell the Interviewer:**
  > *"PostgreSQL handles structured, indexed relational queries over active PRs and findings, while Terraform provisions an account-scoped `ai-code-reviewer-reports-<account-id>` S3 bucket for bulky static artifacts—like exported evaluation reports or archived logs—so they never bloat RDS storage and never collide globally on S3 bucket names."*

### Q66. How would you store Terraform state safely when working in a team (S3 remote state + DynamoDB locking)?
* **Detailed Explanation:** By default Terraform writes `terraform.tfstate` onto your local laptop—which breaks completely in team workflows (two engineers running `terraform apply` overwrite each other's AWS resources, and local laptops don't have `.tfstate` in CI).
  * **Team-Safe Solution:** Configure a `terraform { backend "s3" { ... } }` block storing state in an **encrypted, versioned S3 bucket** (protecting embedded secrets like `db_password`), paired with **state locking** (`use_lockfile = true` in modern Terraform S3 backends or a **DynamoDB lock table**) so concurrent `apply` runs wait cleanly rather than corrupting state.
* **Lines to Tell the Interviewer:**
  > *"Local `terraform.tfstate` breaks team collaboration and risks resource corruption if two engineers run `apply` together. For a team setup, I'd move state into an encrypted, versioned S3 remote backend with state locking (via DynamoDB or S3 lockfile) so runs serialize safely and state history is protected."*

---

## 8. Observability, Trade-offs & Scaling Questions

### Q67. How do you monitor HTTP traffic, errors, and latency across your FastAPI services (**Prometheus `/metrics`**)?
* **Detailed Explanation:** Monitoring works across three layers without custom boilerplate in routes:
  1. **App Instrumentation:** Every HTTP microservice (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`) initializes `Instrumentator().instrument(app).expose(app)`, automatically generating standard Prometheus histograms and counters (`http_requests_total`, `4xx`/`5xx` error rates, latency buckets) at `GET /metrics`.
  2. **Pod Discovery Annotations & Config ([`monitoring/prometheus.yml`](../monitoring/prometheus.yml)):** Each Deployment declares `prometheus.io/scrape: "true"`, `port`, and `path: "/metrics"`, while `prometheus.yml` sets `scrape_interval: 15s` across all 5 services (`:8000` through `:8004`) to feed [`grafana-dashboard.json`](../monitoring/grafana-dashboard.json).
  3. **Production Addition:** Adding a Redis exporter tracks `LLEN webhook` queue lag alongside HTTP metrics.
* **Lines to Tell the Interviewer:**
  > *"Every FastAPI service runs `prometheus-fastapi-instrumentator` plus `prometheus.io/*` Kubernetes Pod annotations, exposing request throughput, `4xx`/`5xx` errors, and latency histograms at `/metrics` scraped every 15 seconds into Prometheus and Grafana."*

### Q68. What are the biggest cost drivers in this architecture, and what did you do to keep AWS + OpenAI costs low?
* **Detailed Explanation:** In an AI cloud platform, two cost buckets matter—**monthly AWS baseline** and **per-PR OpenAI token burn**—and this repo actively minimizes both:
  * **AWS Cost Controls:** `enable_nat_gateway = false` (saves ~\$70/month across 2 AZs), right-sized `3x t3.small` EKS nodes (Free Plan eligible, ~\$46/month), single-AZ `db.t3.micro` RDS (`multi_az = false`), single-node `cache.t3.micro` Redis, and commenting out redundant `gateway-lb` in [`gateway.yaml`](../infra/k8s/gateway.yaml) so only one ALB is billed.
  * **OpenAI Cost Controls:** Chose fast, low-cost **`gpt-4o-mini`** across all 4 agents, skipped irrelevant webhook actions (`labeled`, `assigned`) before queueing, deduplicated identical `head_sha` commits in RDS, and kept `evaluate-job.yaml` at `backoffLimit: 0` so failing RAGAS runs never burn retry tokens.
* **Lines to Tell the Interviewer:**
  > *"On AWS, we kept staging lean with `t3.micro` RDS and Redis, disabled NAT Gateways to save ~\$70/month, and commented out `gateway-lb` to avoid paying for two load balancers. On AI spend, we used `gpt-4o-mini`, ignored noisy non-code webhook actions, deduplicated commits by `head_sha`, and capped `evaluate-job` retries at zero."*

### Q69. If traffic jumped 100x (e.g., 10,000 PRs/hour), what would break **first**, **second**, and **third**, and how would you redesign it?
* **Detailed Explanation:** Bottlenecks at 100x arrive in a clear sequence—you fix intake protection, external rate limits, queue throughput, and DB connections in order:
  1. **Breaks First — OpenAI Rate Limits (`429`) & Massive Token Bills:** Calling 4 agents unconditionally on huge or lockfile-heavy diffs exhausts OpenAI TPM/RPM quotas first. **Fix:** Pre-filter diffs (skip `package-lock.json`, binaries, docs), split/chunk large diffs with token caps, and add Celery `autoretry_for` exponential backoff + jitter + DLQ.
  2. **Breaks Second — Worker Backlog & Single-Node `cache.t3.micro` Redis:** Two `webhook-worker` Pods can't clear spikes fast enough, and `0.5 GB` non-clustered Redis risks OOM. **Fix:** Add **KEDA** autoscaling on Redis `LLEN webhook` for workers, enable `task_acks_late = True` + `worker_prefetch_multiplier = 1`, configure `maxmemory-policy: noeviction`, and upgrade ElastiCache size/clustering.
  3. **Breaks Third — Single-AZ `db.t3.micro` RDS & `3x t3.small` Nodes:** DB connections and fixed EC2 nodes saturate. **Fix:** Upgrade RDS to Multi-AZ (`db.t3.small`+) with `UNIQUE(repo, pr_number, head_sha)`, add **Cluster Autoscaler / Karpenter** (running workers on cheaper Spot instances), and move nodes behind private subnets + NAT Gateways.
* **Lines to Tell the Interviewer:**
  > *"First, OpenAI `429` rate limits and cost would hit—so I'd filter noisy lockfiles/binaries and add Celery exponential-backoff retries with jitter. Second, our `2` workers and `0.5 GB` `cache.t3.micro` Redis would bottleneck—so I'd scale Redis and use KEDA to autoscale workers on queue depth (`LLEN webhook`). Third, `db.t3.micro` connections and 2 EC2 nodes would fill up—so I'd upgrade to Multi-AZ RDS and add Karpenter or Cluster Autoscaler for EC2 capacity."*

### Q70. What parts of this repo are currently "staging/MVP setup" that you would harden before a real enterprise launch?
* **Detailed Explanation:** Being completely honest about **current staging trade-offs vs production checklist** builds huge trust with senior interviewers:
  1. **Queue Reliability:** Add `task_acks_late = True`, `worker_prefetch_multiplier = 1`, `reject_on_worker_lost = True`, and OpenAI `429` backoff retries in `worker.py`; use a custom Redis parameter group with `maxmemory-policy = "noeviction"`.
  2. **Database Race Safety & HA:** Add `UNIQUE (repo_full_name, pr_number, head_sha)` + `ON CONFLICT DO NOTHING` in `pull_requests`, plus an orphaned-`'pending'` outbox sweeper; flip RDS to `multi_az = true` and `skip_final_snapshot = false`.
  3. **Network & IAM Security:** Enable `alb.ingress.kubernetes.io/certificate-arn` + HTTPS `:443` redirect in `ingress.yaml`; switch LBC IAM from EC2 node role to **IRSA**; enable `enable_nat_gateway = true` + private subnets for worker nodes; block public S3 access and switch ECR to `IMMUTABLE` tags (`$GITHUB_SHA`).
  4. **Orchestrator Non-Blocking & Diff Caps:** Switch `graph.py` from sync `OpenAI` inside `ainvoke` to `AsyncOpenAI` (or `asyncio.to_thread`) and filter/chunk huge diffs like lockfiles before calling GPT.
* **Lines to Tell the Interviewer:**
  > *"The core architecture runs end-to-end as a clean staging setup, and before an enterprise launch I'd harden four areas: `task_acks_late` + retries + Redis `noeviction` in the queue tier, a DB unique constraint + outbox sweeper + Multi-AZ RDS in persistence, HTTPS port `443` + IRSA + private EKS subnets in AWS security, and diff filtering + `AsyncOpenAI` inside `orchestrator`."*


---

# Part 2: Code, Terraform, Dockerfile & Kubernetes YAML Deep-Dive Questions (Q71–Q124)

## 9. Terraform Deep Dive (`infra/terraform/main.tf`, `variables.tf`, `outputs.tf`)

### Q71. In `main.tf`, why did you pin `hashicorp/aws` to `"~> 5.0"` and the VPC/EKS modules to `"~> 5.0"` / `"~> 20.0"`?
* **Detailed Explanation:** Leaving Terraform provider/module versions unpinned means running `terraform init` six months later could suddenly download AWS Provider `6.0` or EKS Module `21.0`—which frequently rename variables or deprecate attributes and break `terraform apply` right in the middle of an upgrade!
  * The **`~>` ("pessimistic constraint") operator** locks the **leftmost major number** (`5.x`, `20.x`) while allowing safe patch and minor releases (`5.1`, `5.92`, etc.) containing AWS bug fixes and new EKS versions (`cluster_version = "1.32"`).
* **Lines to Tell the Interviewer:**
  > *"The pessimistic `~>` operator lets Terraform pull safe bug fixes and minor updates inside `5.x` or `20.x` while blocking breaking major upgrades like `6.0` or `21.0` that could silently change module schemas and break `terraform apply`."*

### Q72. Why does `public_subnet_tags` include `"kubernetes.io/role/elb" = "1"` and `"kubernetes.io/cluster/${var.cluster_name}" = "shared"`? What breaks if you remove them?
* **Detailed Explanation:** Inside [`infra/terraform/main.tf`](../infra/terraform/main.tf#L65-L68), your VPC subnets carry specific AWS Kubernetes discovery tags:
  * **How ALB discovery works:** When you apply `gateway-ingress` ([`ingress.yaml`](../infra/k8s/ingress.yaml)) with `scheme: internet-facing`, the AWS Load Balancer Controller scans your VPC to decide which subnets are safe for public load balancers.
  * **What breaks if removed:** Without `"kubernetes.io/role/elb" = "1"` (meaning *public ELB allowed*) and the matching `"kubernetes.io/cluster/<cluster_name>" = "shared"` tag, the controller fails with `could not find any suitable subnets`—leaving `gateway-ingress` stuck with no public URL!
* **Lines to Tell the Interviewer:**
  > *"The AWS Load Balancer Controller scans VPC subnets using those exact tags to find public subnets eligible for external ALBs—preventing it from putting a public load balancer into private database subnets. If you remove them, `ingress.yaml` fails ALB creation with `could not find any suitable subnets`."*

### Q73. Why did you configure `manage_default_security_group = true` with empty `default_security_group_ingress = []` and `egress = []`?
* **Detailed Explanation:** Whenever AWS creates a brand-new VPC, AWS automatically creates a **`default` Security Group** whose initial rule allows **all** traffic (`ALL`) between anything using that group.
  * Security scanners (like CIS AWS Benchmarks, tfsec, and Checkov) flag leaving that permissive `default` group active as a security hygiene hazard in case someone forgets to attach a custom Security Group.
  * Setting `manage_default_security_group = true` with empty `[]` ingress/egress wipes every rule from the VPC's default Security Group so only your explicitly declared Security Groups (`rds`, `elasticache`, EKS node groups) permit traffic.
* **Lines to Tell the Interviewer:**
  > *"Every new AWS VPC comes with a permissive `default` security group automatically. Setting `manage_default_security_group = true` with empty ingress and egress lists locks down that unused default group so nothing can rely on overly broad rules."*

### Q74. On `aws_security_group.rds` and `aws_security_group.elasticache`, why did you add `lifecycle { create_before_destroy = true }`?
* **Detailed Explanation:** AWS enforces referential integrity on network Security Groups—you **cannot** delete a Security Group while RDS (`postgres`) or ElastiCache (`redis`) still points to its ID!
  1. **Without `create_before_destroy`:** If you change a Security Group `name_prefix` or force replacement, Terraform tries *Delete old SG $\rightarrow$ Create new SG*. AWS throws **`DependencyViolation`**, stalling your deployment or threatening database downtime.
  2. **With `lifecycle { create_before_destroy = true }`:** Terraform builds the replacement Security Group *first*, swaps RDS/Redis over to it seamlessly, and *then* destroys the old Security Group cleanly.
* **Lines to Tell the Interviewer:**
  > *"AWS refuses to delete a Security Group while RDS or ElastiCache is actively attached to it. Adding `create_before_destroy = true` forces Terraform to build the new Security Group and switch the database attachment first before safely deleting the old one."*

### Q75. How does `access_entries` for `github-actions` work in `module "eks"`, and why use EKS Access Entries instead of editing `aws-auth` ConfigMap manually?
* **Detailed Explanation:** In [`infra/terraform/main.tf`](../infra/terraform/main.tf#L91-L103), `access_entries` grants your CI/CD IAM Role (`github-actions-ai-reviewer`) cluster admin rights via `AmazonEKSClusterAdminPolicy` (`type = "cluster"`).
  * **Why it's way better than legacy `kube-system/aws-auth`:** Historically, mapping an IAM role into Kubernetes required manually patching YAML inside a shared `ConfigMap` (`aws-auth`) inside EKS—one bad indentation could lock *everyone* (even nodes!) out of the cluster, and Terraform couldn't cleanly manage it before EKS booted.
  * **EKS Access Entries (Modern AWS API):** Managed natively by AWS IAM/EKS APIs directly in Terraform state—giving GitHub Actions clean `kubectl set image` permissions zero-touch from day one.
* **Lines to Tell the Interviewer:**
  > *"EKS Access Entries are the modern AWS API way to map an IAM role directly to `AmazonEKSClusterAdminPolicy` inside Terraform. It grants our `github-actions-ai-reviewer` role `kubectl` permissions cleanly without risky manual YAML edits to the legacy `aws-auth` ConfigMap."*

### Q76. Why does `node_security_group_additional_rules` open TCP port `3000` (Grafana) and port `80`?
* **Detailed Explanation:** EKS creates a Security Group governing traffic entering worker EC2 nodes from outside or load balancers.
  * Opening ingress port `80` allows incoming HTTP load balancer health checks and ingress traffic to reach nodes cleanly.
  * Opening port `3000` makes Grafana dashboards reachable when testing cluster observability setups (in tighter production, you expose Grafana over a protected `Ingress` or `kubectl port-forward` rather than opening port `3000` broadly on the node Security Group).
* **Lines to Tell the Interviewer:**
  > *"Opening port `80` and port `3000` on the EKS node security group supports HTTP ingress traffic and direct Grafana dashboard testing during staging setup—and in strict production we'd put Grafana behind an authenticated Ingress or VPN instead."*

### Q77. On `aws_db_instance.postgres`, what do `multi_az = false`, `publicly_accessible = false`, and `skip_final_snapshot = true` do, and which of those would you flip for production?
* **Detailed Explanation:** Look at `aws_db_instance.postgres` in [`infra/terraform/main.tf`](../infra/terraform/main.tf#L223-L242):
  * **`multi_az = false`:** Runs a single primary PostgreSQL instance (`db.t3.micro`) in one AZ to cut DB cost in half during staging. **Production flip $\rightarrow$ `true`** (adds a synchronous hot standby in another AZ with automatic failover).
  * **`skip_final_snapshot = true`:** Lets `terraform destroy` delete the staging DB immediately without blocking on a manual snapshot name. **Production flip $\rightarrow$ `false`** (plus `deletion_protection = true`) so accidental destroys never erase data.
  * **`publicly_accessible = false`:** Assigns zero public IP—**keep `false` in both staging and production** so RDS stays private inside the VPC.
* **Lines to Tell the Interviewer:**
  > *"In staging we keep `multi_az = false` and `skip_final_snapshot = true` to avoid paying for standby hardware and make teardown clean, while keeping `publicly_accessible = false` locked down. For enterprise production, I'd flip `multi_az = true` for automatic failover and `skip_final_snapshot = false` so data can never be accidentally wiped."*

### Q78. In `aws_ecr_repository`, why did you set `image_tag_mutability = "MUTABLE"` and `force_delete = true`? What is the risk of `"MUTABLE"` tags in production?
* **Detailed Explanation:** Let's separate staging convenience vs production safety (in [`infra/terraform/main.tf`](../infra/terraform/main.tf#L345-L390)):
  * **`image_tag_mutability = "MUTABLE"`:** Look at [`.github/workflows/service-ci.yml`](../.github/workflows/service-ci.yml#L71-L74)—CI pushes both `$SERVICE:$GITHUB_SHA` AND overwrites `$SERVICE:latest`. If ECR were `"IMMUTABLE"`, pushing `:latest` a second time would crash CI (`ImageTagAlreadyExistsException`). **Production Risk:** Someone can silently overwrite a tag (`v1.2`), breaking rollbacks and reproducibility; in strict production, switch to `"IMMUTABLE"` and point Kubernetes manifests strictly to exact `$GITHUB_SHA` tags!
  * **`force_delete = true`:** Only applies during `terraform destroy`—allowing clean teardown even while images remain inside ECR (normally AWS blocks deleting non-empty repos). It **never** deletes images while your cluster runs.
* **Lines to Tell the Interviewer:**
  > *"`MUTABLE` allows CI to overwrite `:latest` cleanly in staging, and `force_delete = true` only lets `terraform destroy` wipe non-empty repos during teardown. In strict production, I'd switch ECR to `IMMUTABLE` with unique `$GITHUB_SHA` tags so deployed image artifacts can never be overwritten."*

### Q79. Why is `var.db_password` marked `sensitive = true` in `variables.tf`—and does that stop it from showing up in Terraform state?
* **Detailed Explanation:** Marking a variable `sensitive = true` prevents Terraform from printing its plain-text value to your terminal screen or GitHub Actions CI build logs (`~ password = (sensitive value)`).
  * **Crucial Gotcha:** `sensitive = true` **does NOT remove or encrypt** the password inside `terraform.tfstate`! State JSON still stores `db_password` in plain text so Terraform can detect drift.
  * That is exactly why production Terraform teams store `terraform.tfstate` inside an **SSE-KMS encrypted, private S3 remote backend** with strict IAM access—and never commit `terraform.tfstate` or `terraform.tfvars` into Git.
* **Lines to Tell the Interviewer:**
  > *"`sensitive = true` hides `db_password` from terminal and CI output logs, but **no**, it is still stored in plaintext inside `terraform.tfstate`. That's why state files must never be committed to Git and belong in an encrypted remote S3 backend."*

### Q80. Why do `outputs.tf` export `rds_endpoint`, `redis_endpoint`, and the 5 `ecr_*_url` outputs—where do those values get used next?
* **Detailed Explanation:** AWS dynamically assigns DNS names (`rds-xxxx.us-east-1.rds.amazonaws.com:5432`) and account-specific registry URLs at creation time—you can't know them before running `terraform apply`:
  * After `terraform apply` succeeds, [`outputs.tf`](../infra/terraform/outputs.tf) prints `rds_endpoint`, `redis_endpoint`, `eks_cluster_name`, and the microservice ECR URLs.
  * Those outputs wire directly into [`infra/k8s/configmap.yaml`](../infra/k8s/configmap.yaml) (`REDIS_URL`), [`infra/k8s/secret.yaml`](../infra/k8s/secret.yaml) (`DATABASE_URL`), Kubernetes `image:` paths, `aws eks update-kubeconfig --name <eks_cluster_name>`, and GitHub Actions Secrets (`EKS_CLUSTER_NAME`, `AWS_ACCOUNT_ID`).
* **Lines to Tell the Interviewer:**
  > *"Since AWS generates unique DNS endpoints for RDS, Redis, EKS, and ECR at provisioning time, `outputs.tf` exports them cleanly so we can wire them straight into Kubernetes `ConfigMap`, `Secret`, `kubeconfig`, and GitHub Actions deployment secrets."*

### Q81. Notice `outputs.tf` has 5 ECR outputs while `main.tf` defines 6 ECR repositories (missing `evaluate`)—what is `evaluate` used for?
* **Detailed Explanation:** Inspecting [`infra/terraform/main.tf`](../infra/terraform/main.tf) vs [`infra/terraform/outputs.tf`](../infra/terraform/outputs.tf) shows an intentional distinction (plus one neat cleanup):
  * The 5 ECR outputs (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`) correspond to the **5 continuously running microservices** (`uvicorn` servers + Celery workers).
  * The 6th ECR repository (`aws_ecr_repository.evaluate`) stores the Docker image built from [`scripts/Dockerfile`](../scripts/Dockerfile) for our weekly/manual **RAGAS batch evaluation Job** ([`evaluate-job.yaml`](../infra/k8s/evaluate-job.yaml) + [`.github/workflows/evaluate.yml`](../.github/workflows/evaluate.yml)), and adding `ecr_evaluate_url` to `outputs.tf` makes outputs 100% symmetric.
* **Lines to Tell the Interviewer:**
  > *"Those 5 outputs map to our 5 long-running microservices, while the 6th ECR repository (`evaluate`) hosts the batch container image built from `scripts/Dockerfile` for our RAGAS evaluation Kubernetes Job—and adding an `ecr_evaluate_url` output to `outputs.tf` makes it complete."*

### Q82. Why did you use `data "aws_caller_identity" "current" {}` instead of hardcoding your AWS Account ID inside the IAM role ARN?
* **Detailed Explanation:** Notice in [`infra/terraform/main.tf`](../infra/terraform/main.tf#L91-L103), `principal_arn` builds `arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/github-actions-ai-reviewer`:
  * If you hardcoded your personal 12-digit account ID, Terraform would fail or grant permissions to the wrong account whenever another engineer deploys to a separate dev, staging, or production AWS account.
  * `data "aws_caller_identity" "current"` dynamically queries AWS STS for whichever account is running `terraform apply`, keeping infrastructure templates environment-portable.
* **Lines to Tell the Interviewer:**
  > *"`data.aws_caller_identity.current.account_id` automatically detects the active AWS account at runtime instead of hardcoding a 12-digit account ID, making our Terraform reusable across separate dev, staging, and production AWS accounts."*

### Q82B. How are the 6 Terraform sections in `infra/terraform/main.tf` actually connected to each other (and what connects outside Terraform)?
* **Detailed Explanation:** Terraform builds its **dependency graph** automatically from attribute references (`id`, `name`, `arn`, `subnet_ids`) passed between resources in [`infra/terraform/main.tf`](../infra/terraform/main.tf):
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
  * **Inside Terraform (Creation Order & Wiring):**
    * **1 → 2 (VPC → EKS):** `vpc_id` and `subnet_ids` ([`main.tf#L81-L82`](../infra/terraform/main.tf#L81-L82)).
    * **1 → 3 (VPC → Firewalls):** `vpc_id` ([`main.tf#L153`](../infra/terraform/main.tf#L153), [`main.tf#L185`](../infra/terraform/main.tf#L185)) + `cidr_blocks = ["10.0.0.0/16"]` ([`main.tf#L165`](../infra/terraform/main.tf#L165), [`main.tf#L196`](../infra/terraform/main.tf#L196)).
    * **1 → 4 (VPC Subnets → DB & Redis):** `aws_db_subnet_group.main` ([`main.tf#L219`](../infra/terraform/main.tf#L219)) → `postgres` ([`main.tf#L236`](../infra/terraform/main.tf#L236)), and `aws_elasticache_subnet_group.main` ([`main.tf#L247`](../infra/terraform/main.tf#L247)) → `redis` ([`main.tf#L260`](../infra/terraform/main.tf#L260)).
    * **3 → 4 (Firewalls → DB & Redis):** `vpc_security_group_ids = [aws_security_group.rds.id]` ([`main.tf#L237`](../infra/terraform/main.tf#L237)) and `security_group_ids = [aws_security_group.elasticache.id]` ([`main.tf#L261`](../infra/terraform/main.tf#L261)).
    * **5 → 2 (IAM → EKS Nodes):** `aws_iam_role_policy_attachment.lbc` ([`main.tf#L314-L317`](../infra/terraform/main.tf#L314-L317)) attaches `aws_iam_policy.lbc.arn` to `module.eks.eks_managed_node_groups["default"].iam_role_name`.
  * **Outside Terraform (Runtime / CI Connections):**
    * **EKS Pods → RDS / Redis:** Allowed by the `10.0.0.0/16` SG rules, wired via [`outputs.tf`](../infra/terraform/outputs.tf) → Infisical (`DATABASE_URL`, `REDIS_URL`) → EKS Secret `app-secrets`.
    * **GitHub Actions / EKS → ECR (6) & EKS (2):** Connected via `access_entries` ([`main.tf#L91-L103`](../infra/terraform/main.tf#L91-L103)), the `github-actions-ai-reviewer` IAM role, and `infra/k8s/*.yaml` image URLs.
    * **ALB Controller → VPC (1):** Discovers public subnets via `public_subnet_tags` ([`main.tf#L61-L64`](../infra/terraform/main.tf#L61-L64)) and provisions ALBs using the IAM policy from section 5.
* **Lines to Tell the Interviewer:**
  > *"In `main.tf`, Terraform connects all 6 layers through explicit resource references—no manual ID copy-pasting. `module.vpc` feeds `vpc_id` and `public_subnets` into EKS, both Security Groups, and the RDS/Redis subnet groups; the Security Group IDs attach directly to Postgres and Redis while allowing `10.0.0.0/16` ingress; and `aws_iam_role_policy_attachment.lbc` binds the Load Balancer Controller policy to the EKS node role. Then S3 and the 6 ECR repos stand independently in Terraform and connect later through CI/CD, `outputs.tf`, Infisical, and our Kubernetes manifests."*

---

## 10. Dockerfiles (`services/*/Dockerfile`)

### Q83. Why do your Dockerfiles copy `requirements.txt` and run `pip install` **before** `COPY services/<service>/ .`?
* **Detailed Explanation:** Docker evaluates `Dockerfile` instructions top-to-bottom as **layered caches**—if any instruction or its copied files change, Docker invalidates *every subsequent layer* below it!
  * **`requirements.txt` rarely changes** (weeks apart), whereas Python application files (`main.py`, `graph.py`) change constantly.
  * Copying `requirements.txt` and running `pip install` **first** caches all heavy packages (`fastapi`, `langgraph`, `ragas`, `torch`/dependencies) in Docker/CI cache, so Python edits only rebuild the final `COPY` layer in ~2 seconds instead of re-downloading hundreds of megabytes on every push.
* **Lines to Tell the Interviewer:**
  > *"Docker caches layers sequentially from top to bottom—any changed layer invalidates everything below it. Because `requirements.txt` rarely changes while `.py` files change on every commit, running `pip install` before copying application code makes rebuilds take seconds instead of reinstalling dependencies every time."*

### Q84. Why use `python:3.11-slim` instead of `python:3.11` or `alpine`?
* **Detailed Explanation:** Choosing base images balances image size against Python C-extension compatibility:
  * **Why not full `python:3.11` (~1 GB)?** Ships gcc toolchains, X11 headers, and OS utilities unnecessary at runtime—bloating ECR storage and slowing Kubernetes `ImagePull` during autoscaling.
  * **Why not `python:3.11-alpine`?** Alpine uses `musl` libc instead of Debian `glibc`, which breaks prebuilt manylinux binary wheels—forcing slow source compilation (and missing C headers) for `cryptography`, `asyncpg`, `numpy`, and `pydantic-core`.
  * **`python:3.11-slim` (Sweet Spot):** Debian/glibc minimal image (~130–150 MB compressed) so every manylinux Python wheel installs cleanly without C compiler bloat.
* **Lines to Tell the Interviewer:**
  > *"Full `python:3.11` (~1 GB) bloats ECR pulls with unnecessary dev packages, while `alpine` uses `musl` libc which often breaks prebuilt Python C-wheels like `cryptography`, `asyncpg`, and `numpy`. `python:3.11-slim` stays compact and Debian-based so prebuilt wheels install cleanly and fast."*

### Q85. In [`services/gateway/Dockerfile`](../services/gateway/Dockerfile), what do `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`, and `pip install --no-cache-dir` do?
* **Detailed Explanation:** Look at lines 9–20 of [`services/gateway/Dockerfile`](../services/gateway/Dockerfile):
  * **`PYTHONDONTWRITEBYTECODE=1`:** Stops Python from generating `__pycache__/*.pyc` bytecode files inside containers where source code is immutable anyway, reducing wasted disk I/O and container layers.
  * **`PYTHONUNBUFFERED=1`:** Normally Python buffers `stdout`/`stderr` in memory until chunks fill up—which hides recent errors right before an `OOMKill`! Unbuffered mode forces logs immediately to `kubectl logs`.
  * **`pip install --no-cache-dir`:** Prevents `pip` from saving downloaded `.whl` archives into `/root/.cache/pip` inside the image layer, trimming image size cleanly. *(And installing without `--user` keeps `uvicorn` directly on global `$PATH`—see Q129!)*
* **Lines to Tell the Interviewer:**
  > *"`PYTHONUNBUFFERED=1` streams logs straight to `kubectl logs` immediately instead of buffering inside RAM before crashes, `PYTHONDONTWRITEBYTECODE=1` skips unneeded `.pyc` cache writes inside immutable containers, and `--no-cache-dir` keeps `pip`'s download cache out of the image layer."*

### Q86. In [`services/webhook/Dockerfile`](../services/webhook/Dockerfile#L1-L7), why does it run `COPY db/ /db/` when `webhook` has its own `models.py`?
```dockerfile
COPY services/webhook/ .
COPY db/ /db/
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001"]
```
* **Detailed Explanation:** Look at [`infra/k8s/migration-job.yaml`](../infra/k8s/migration-job.yaml#L11-L14) (`db-migrate` Job):
  1. It does **not** build a 7th migration Docker image—instead it pulls `webhook:latest`, overrides `workingDir: /db`, and runs `command: ["alembic", "-c", "/db/alembic.ini", "upgrade", "head"]`.
  2. Copying the root `db/` folder (`alembic.ini`, `models.py`, `migrations/`) into `/db/` inside the `webhook` image lets both `webhook` (`uvicorn`), `webhook-worker` (`celery`), AND `db-migrate` (`alembic`) reuse **one single image build and ECR repository**!
  3. Because it uses `COPY db/ /db/`, Docker builds **must run with root `.` as build context** (`docker build -f ./services/webhook/Dockerfile .`), and `.github/workflows/webhook.yml` triggers on both `services/webhook/**` and `db/**`.
* **Lines to Tell the Interviewer:**
  > *"Our `db-migrate` Kubernetes Job reuses the `webhook:latest` image with `workingDir: /db` to run `alembic upgrade head`. Copying root `db/` into `/db/` inside `webhook/Dockerfile` eliminates maintaining a separate migration Docker image and ECR repo—and explains why Docker builds run from the repo root `.`."*

### Q87. Why do your `uvicorn` commands bind to `--host 0.0.0.0` instead of `127.0.0.1` inside containers?
* **Detailed Explanation:** Inside a Kubernetes Pod, `127.0.0.1` (loopback) is strictly isolated inside that single container's network namespace.
  * If Uvicorn bound to `--host 127.0.0.1`, local `curl localhost:8000` inside the shell would work, **but Kubelet's `/health` probes, AWS ALB `target-type: ip` traffic, and sibling services (`gateway` $\rightarrow$ `webhook`) would all fail with Connection Refused**, trapping Pods in failed readiness!
  * Binding `--host 0.0.0.0` instructs Uvicorn to listen on the Pod's assigned VPC interface (`eth0`) so Kubernetes Services, probes, and the ALB can connect cleanly.
* **Lines to Tell the Interviewer:**
  > *"Inside a container, `127.0.0.1` only accepts connections from inside that same container—blocking Kubernetes health probes and ClusterIP Services. Binding `--host 0.0.0.0` listens on the Pod's VPC network interface so Kubelet, Services, and the AWS ALB can connect."*

---

## 11. `gateway` Code (`services/gateway/main.py`)

### Q88. Why does `gateway` read `request.headers.get("X-hub-Signature-256")`—are HTTP headers case-sensitive in FastAPI/Starlette?
* **Detailed Explanation:** GitHub documentation usually writes the header as `X-Hub-Signature-256` (capital `H`), while [`services/gateway/main.py`](../services/gateway/main.py) queries `"X-hub-Signature-256"` (lowercase `h`).
  * Per HTTP RFC specs, HTTP header names are case-insensitive (especially over HTTP/2/ALBs where proxies routinely normalize header keys to lowercase).
  * Starlette/FastAPI stores `request.headers` in a **case-insensitive `Headers` mapping**, so looking up `"X-hub-Signature-256"`, `"X-Hub-Signature-256"`, or `"x-hub-signature-256"` all resolve cleanly to the exact same header value.
* **Lines to Tell the Interviewer:**
  > *"Per the HTTP specification, proxies and load balancers can change header capitalization, so FastAPI's `request.headers` uses Starlette's case-insensitive mapping. Whether GitHub or AWS ALB passes `X-Hub-Signature-256` or `x-hub-signature-256`, `.get('X-hub-Signature-256')` matches cleanly."*

### Q89. In [`services/gateway/main.py`](../services/gateway/main.py#L40-L47), why do you prepend `'sha256='` before comparing signatures with `hmac.compare_digest`?
```python
expected_signature = 'sha256=' + hmac.new(
    settings.github_webhook_secret.encode(),
    body,
    hashlib.sha256
).hexdigest()

if not hmac.compare_digest(expected_signature, received_signature):
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Signature")
```
* **Detailed Explanation:** GitHub prefixes its header string with `"sha256="` to explicitly identify the hashing algorithm alongside legacy algorithms (such as older SHA-1 `X-Hub-Signature`).
  * Python's `hmac.new(..., hashlib.sha256).hexdigest()` returns **only** the raw 64-character lowercase hexadecimal string (e.g., `"a1b2c3..."`), without any prefix.
  * Prepending `'sha256='` constructs the exact format GitHub sends (`"sha256=a1b2c3..."`) so constant-time comparison checks identical lengths and prefixes (`compare_digest` also avoids subtle stripping bugs if someone crafted an unexpected header value).
* **Lines to Tell the Interviewer:**
  > *"GitHub sends the header prefixed as `sha256=<64-hex-chars>`, while Python's `.hexdigest()` returns only the raw hex characters. Prepending `'sha256='` matches GitHub's exact string format cleanly before running constant-time `compare_digest`."*

### Q90. In [`services/gateway/main.py`](../services/gateway/main.py#L54-L68), why forward `X-GitHub-Event` and `X-GitHub-Delivery` explicitly, and why send `content=body` instead of `json=...`?
```python
forward_headers = {
    "Content-Type": request.headers.get("Content-Type", "application/json"),
    "X-GitHub-Event": request.headers.get("X-GitHub-Event", ""),
    "X-GitHub-Delivery": request.headers.get("X-GitHub-Delivery", "")
}

response = await client.post(
    "http://webhook:8001/events",
    content=body,
    headers=forward_headers,
    timeout=10.0
)
```
* **Detailed Explanation:** Two clean systems optimizations live in those 10 lines:
  1. **Explicit Header Forwarding:** Passing `X-GitHub-Event` (e.g., `"pull_request"`) and `X-GitHub-Delivery` (GitHub's unique delivery GUID) preserves event metadata and traceability while stripping out untrusted external hop-by-hop headers or secrets.
  2. **Zero-Copy Raw Bytes (`content=body` vs `json=...`):** `gateway` already had to read `body = await request.body()` into RAM to compute HMAC. Using `httpx` `content=body` forwards those exact raw bytes directly to `webhook`—skipping a pointless JSON parse + `json.dumps` inside `gateway` (`json=...` would waste CPU parsing megabyte payloads only to immediately re-serialize them).
* **Lines to Tell the Interviewer:**
  > *"Forwarding `X-GitHub-Event` and `X-GitHub-Delivery` preserves GitHub event context and delivery tracing cleanly, while sending `content=body` avoids wasting CPU decoding and re-encoding JSON bytes that `gateway` already holds from HMAC verification."*

### Q91. Why did you wrap the `httpx.AsyncClient().post(...)` in two separate `except` blocks (`httpx.HTTPStatusError` returning `502` vs `httpx.RequestError` returning `503`)?
* **Detailed Explanation:** Distinguishing upstream failure modes makes Kubernetes and ALB debugging instant:
  * **`httpx.HTTPStatusError` $\rightarrow$ `502 Bad Gateway`:** `gateway` resolved `webhook` over CoreDNS and established a TCP connection, **but `webhook` crashed or returned an error status (`4xx`/`5xx`)** (`response.raise_for_status()` failed)—meaning check `webhook` logs / RDS!
  * **`httpx.RequestError` $\rightarrow$ `503 Service Unavailable`:** Network transport failure—`gateway` couldn't connect at all (`ConnectError` because `webhook` pods are down), DNS failed, or `timeout=10.0` expired (`ReadTimeout`).
* **Lines to Tell the Interviewer:**
  > *"Separate `except` blocks separate two completely different failures for monitoring: `502 Bad Gateway` tells us `webhook` was reachable but threw an HTTP error (e.g., DB crash), whereas `503 Service Unavailable` means `webhook` couldn't be reached at all or timed out."*

### Q92. Why do you create a new `async with httpx.AsyncClient() as client:` on every request, and what happens if traffic spikes?
* **Detailed Explanation:** Let's be transparent about trade-offs in [`services/gateway/main.py`](../services/gateway/main.py):
  * **Current Benefit (Simplicity & Safety):** Creating and closing an `AsyncClient` inside `async with` guarantees sockets cleanly close after each webhook with zero global state or resource leaks in low-to-moderate staging traffic.
  * **What happens at high RPS & Production Fix:** Every call pays a fresh TCP (+ DNS) handshake to `webhook:8001` instead of reusing HTTP/1.1 keep-alive connections, consuming ephemeral ports under extreme load. Moving to a single **FastAPI `lifespan`-managed `httpx.AsyncClient`** shares a persistent connection pool across concurrent webhooks cleanly.
* **Lines to Tell the Interviewer:**
  > *"Per-request `AsyncClient` keeps the code simple and guarantees clean socket teardown for moderate staging volume. Under heavy concurrent RPS, moving it into a single FastAPI `lifespan` client lets us reuse warm TCP keep-alive connections across requests."*

---

## 12. `webhook` & Celery Worker Code (`services/webhook/main.py`, `worker.py`, `models.py`)

### Q93. In `services/webhook/main.py`, why does `@app.post("/events", status_code=202)` return `202` instead of `200`, and why does `gateway` still return `200 {"status": "ok"}`?
* **Detailed Explanation:** HTTP status codes carry precise semantic meaning in distributed pipelines:
  * **`webhook` returns `202 Accepted`:** Strictly means *"Request understood, persisted (`pending`), and accepted for asynchronous background processing—not yet finished."*
  * **How `gateway` handles it:** [`services/gateway/main.py`](../services/gateway/main.py) calls `response.raise_for_status()`, which accepts **any `2xx` status code** (`200` and `202` alike!), and returns a uniform `200 {"status": "ok"}` response back to GitHub so GitHub immediately marks the webhook delivery green.
* **Lines to Tell the Interviewer:**
  > *"`202 Accepted` accurately models `webhook`'s async contract—accepted and queued in Redis, not completed synchronously yet. Meanwhile, `gateway`'s `raise_for_status()` treats any `2xx` as healthy and returns a clean `200 OK` back to GitHub."*

### Q94. Why is `installation_id` stored as `BigInteger` instead of `Integer` in `models.py`?
* **Detailed Explanation:** Standard SQL `INTEGER` is signed 32-bit, capping out at **2,147,483,647** (~2.14 billion).
  * Modern cloud platforms (GitHub repository IDs, installation IDs, user IDs, Stripe/Slack external IDs) regularly cross or approach 64-bit scale over time.
  * Declaring **`BigInteger` (64-bit signed, up to $9.22 \times 10^{18}$)** on `PullRequest.installation_id` inside [`db/models.py`](../db/models.py) and `services/webhook/models.py` eliminates sudden integer overflow crashes when large GitHub orgs install the App.
* **Lines to Tell the Interviewer:**
  > *"GitHub App installation IDs and entity IDs can easily exceed signed 32-bit `Integer` bounds (~2.14 billion), so declaring `BigInteger` (64-bit) prevents overflow crashes on PostgreSQL inserts."*

### Q95. In [`services/webhook/main.py`](../services/webhook/main.py#L62-L76) (PR merged block), why do you query `PullRequest` by `(repo_full_name, pr_number)` first before calling `trigger_learning.apply_async`? What happens if `pr` is `None`?
```python
if action == "closed" and pull_request.get("merged"):
    pr_number = pull_request.get("number")
    repo_full_name = body.get("repository", {}).get("full_name", "")
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(PullRequest).where(
                PullRequest.repo_full_name == repo_full_name,
                PullRequest.pr_number == pr_number
            )
        )
        pr = result.scalar_one_or_none()
        if pr:
            trigger_learning.apply_async(args=[repo_full_name, str(pr.id)], queue="learning")
    return {"status": "accepted"}
```
* **Detailed Explanation:** Notice how [`learner/main.py`](../services/learner/main.py) joins findings via `Finding.pr_id == request.pr_id`—it needs our **internal database UUID (`pr.id`)**, NOT GitHub's PR number (`#42`)!
  1. Looking up `(repo_full_name, pr_number)` translates GitHub's PR number into our internal UUID `str(pr.id)`.
  2. **Why `if pr:` safety check matters:** Suppose a repo already had an open PR before our GitHub App was installed, and later merged it. `pr` will be `None`! Without `if pr:`, reading `pr.id` would crash with `AttributeError: 'NoneType'`, causing `500` webhook failures. With `if pr:`, it safely skips learning and returns `{"status": "accepted"}`. *(Note: If multiple commits created multiple `PullRequest` rows for one PR number over its lifetime, switching `scalar_one_or_none()` to `.order_by(PullRequest.created_at.desc()).limit(1)` avoids `MultipleResultsFound`!)*
* **Lines to Tell the Interviewer:**
  > *"`learner` queries `findings` using our internal `pr.id` UUID rather than GitHub's PR number, so `webhook` fetches the record first—and checking `if pr:` prevents a `NoneType` crash if someone merges a legacy PR that opened before our bot was installed."*

### Q96. In [`services/webhook/main.py`](../services/webhook/main.py#L88-L97), if two identical webhooks arrive at the exact same millisecond, could your `SELECT` deduplication check still allow a race condition? How would you fix that at the DB level?
```python
async with AsyncSessionLocal() as session:
    result = await session.execute(
        select(PullRequest).where(
            PullRequest.repo_full_name == repo_full_name,
            PullRequest.pr_number == pr_number,
            PullRequest.head_sha == head_sha,
        )
    )
    if result.scalar_one_or_none():
        return {"status": "already_processing"}
```
* **Detailed Explanation:** **Yes—this is a classic Time-of-Check to Time-of-Use ("check-then-act") race condition!**
  1. Suppose two identical webhooks arrive within 1 millisecond on two `webhook` Pod replicas.
  2. Both run `SELECT` before either finishes `await session.commit()`, **both receive `None`**, so both proceed to `INSERT` a `PullRequest` row and push two duplicate `analyze_pr` tasks onto Redis (and double-pay OpenAI)!
  3. **DB-Level Fix:** Add an Alembic migration creating **`UniqueConstraint("repo_full_name", "pr_number", "head_sha")`** on `pull_requests`, then switch the write to PostgreSQL `INSERT ... ON CONFLICT DO NOTHING RETURNING id`. Whichever request gets back an ID dispatches Celery; the losing request gets `None` and returns `already_processing` atomically.
* **Lines to Tell the Interviewer:**
  > *"Yes—two millisecond-apart requests across replicas could both see `None` on `SELECT` before either commits, causing a check-then-act race. Adding a database `UNIQUE` constraint on `(repo_full_name, pr_number, head_sha)` paired with `INSERT ... ON CONFLICT DO NOTHING RETURNING id` makes deduplication 100% atomic at the Postgres level."*

### Q97. Why do you pass `str(pr_record.id)` instead of `pr_record.id` (`uuid.UUID`) into `apply_async(args=[...])`?
* **Detailed Explanation:** Look at [`services/webhook/main.py`](../services/webhook/main.py) and `services/webhook/worker.py`: Celery defaults to **JSON serialization** (`json.dumps`—safer and language-agnostic compared to Python `pickle`, which introduces remote-code-execution risks).
  * Because `PullRequest.id` is a Python `uuid.UUID` object and standard `json.dumps()` cannot serialize `UUID` instances natively, passing raw `pr_record.id` throws `TypeError: Object of type UUID is not JSON serializable` before the message even reaches Redis!
  * Casting **`str(pr_record.id)`** turns it into a clean JSON string cleanly handled by both `webhook-worker` and `learner-worker`.
* **Lines to Tell the Interviewer:**
  > *"Celery uses JSON serialization to keep Redis messages clean and safe, and Python `uuid.UUID` instances raise a `TypeError` under `json.dumps()`. Casting `pr_record.id` with `str()` ensures safe serialization across containers."*

### Q98. In `services/webhook/worker.py`, why is `analyze_pr` a regular `def` using `httpx.Client` (sync) instead of `async def` using `httpx.AsyncClient`?
* **Detailed Explanation:** Standard Celery workers run tasks inside synchronous **Prefork** (or **Threads**) OS worker pools rather than running an `asyncio` event loop per task function:
  * Defining a Celery `@app.task` as `async def` causes Celery to just return an unawaited coroutine object instead of executing the HTTP call unless wrapped manually in `asyncio.run(...)`.
  * Using normal synchronous `def` + `with httpx.Client() as client:` matches Celery's execution model cleanly with zero event-loop boilerplate.
* **Lines to Tell the Interviewer:**
  > *"Standard Celery workers execute tasks synchronously in worker processes or threads rather than awaiting coroutines natively, so a regular `def` paired with synchronous `httpx.Client` fits Celery cleanly without wrapping every task in `asyncio.run()`."*

### Q99. Why does `webhook/worker.py` configure `app.conf.task_routes` **and** `webhook/main.py` also pass `queue="webhook"` / `queue="learning"` in `.apply_async(...)`?
* **Detailed Explanation:** Defining routing in both places ensures safety whether a task is triggered via `.delay()` or `.apply_async()`:
  * **`app.conf.task_routes` (Global Default Mapping):** Guarantees even if any developer later calls `analyze_pr.delay(...)`, Celery still routes it to `"webhook"` rather than falling back onto Celery's default `"celery"` queue (where no EKS worker listens!).
  * **Explicit `queue="..."` in `apply_async`:** Documents the destination right at the API call site ([`services/webhook/main.py`](../services/webhook/main.py)) so anyone reading `main.py` sees immediately which Redis queue receives each task.
* **Lines to Tell the Interviewer:**
  > *"`task_routes` sets a safe default inside the Celery app so nothing accidentally lands in Celery's unmonitored `celery` queue, while passing `queue=` explicitly at `apply_async` call sites makes routing crystal clear when reading `webhook/main.py`."*

### Q100. Compare [`services/webhook/worker.py`](../services/webhook/worker.py#L42-L53) vs [`services/learner/worker.py`](../services/learner/worker.py#L14-L22): why does `learner/worker.py` call `response.raise_for_status()` while `webhook/worker.py` does not?
```python
# services/webhook/worker.py
with httpx.Client() as client:
    client.post("http://learner:8004/learn", json={"repo_full_name": repo_full_name, "pr_id": pr_id}, timeout=60)

# services/learner/worker.py
with httpx.Client(timeout=60.0) as client:
    response = client.post("http://learner:8004/learn", json={"repo_full_name": repo_full_name, "pr_id": pr_id})
    response.raise_for_status()
```
* **Detailed Explanation:** By default, `httpx.Client.post()` does **not** raise an exception on HTTP `4xx` or `5xx` responses—it only raises on network connection/timeout failures!
  * **Without `response.raise_for_status()`:** If `orchestrator` or `learner` throws a `500 Internal Server Error`, `webhook/worker.py` returns normally and Celery falsely records `SUCCESS` in logs/backend, hiding silent failures and skipping future Celery retries!
  * **With `response.raise_for_status()`:** As `learner/worker.py` properly does, any `4xx`/`5xx` turns into an exception so Celery marks the task `FAILURE` cleanly and can trigger automatic retries once enabled. Adding `response.raise_for_status()` to `services/webhook/worker.py` too is a super clean consistency improvement.
* **Lines to Tell the Interviewer:**
  > *"`httpx` doesn't throw exceptions on `4xx` or `5xx` status codes automatically—only `raise_for_status()` ensures Celery marks a downstream `500` error as `FAILURE` so retries or alerts can fire. `learner/worker.py` checks it explicitly, and adding `raise_for_status()` to `webhook/worker.py` fixes silent failures there too."*

---

## 13. `orchestrator` & LangGraph Code (`services/orchestrator/main.py`, `graph.py`)

### Q101. In `graph.py`, why did you use `from langfuse.openai import OpenAI` instead of `from openai import OpenAI`?
* **Detailed Explanation:** Adding print statements or manual telemetry timers around every LLM call clutters business logic cleanly avoided by **Langfuse's drop-in wrapper**:
  * Importing `OpenAI` from `langfuse.openai` instead of `openai` wraps the official OpenAI SDK transparently.
  * Every call to `client.chat.completions.create(...)` automatically sends input prompt strings, assistant completions, `prompt_tokens`/`completion_tokens`, latency, and model cost (`gpt-4o-mini`) to `LANGFUSE_HOST` in the background—letting you debug exact diffs and outputs per agent with a single-line import swap.
* **Lines to Tell the Interviewer:**
  > *"Using `from langfuse.openai import OpenAI` is a one-line drop-in wrapper around the official OpenAI SDK. Every agent call is automatically traced in Langfuse with exact prompt text, response JSON, token counts, and latency without polluting our business code."*

### Q102. In `make_node()`, why did you write `prompt = get_prompt(state) if callable(get_prompt) else get_prompt`? Which agent uses a callable and why?
* **Detailed Explanation:** Look at `make_node` in [`services/orchestrator/graph.py`](../services/orchestrator/graph.py):
  * Three specialist agents (`static_analysis`, `security`, `architecture`) have **fixed system/review instructions**, so passing a static string `prompt` avoids building boilerplate factory wrappers for each node.
  * However, the **`style` agent** needs the repository's **top 10 learned team patterns** fetched dynamically from PostgreSQL (`state["patterns"]`) for *that specific repository*! Passing a callable `_style_prompt(state)` lets `make_node` accept both plain strings and runtime state-aware prompt builders cleanly in one helper function.
* **Lines to Tell the Interviewer:**
  > *"`static_analysis`, `security`, and `architecture` use constant prompt strings, whereas `style` passes `_style_prompt` as a callable function so it can inject that specific repo's learned PostgreSQL `patterns` from `GraphState` at runtime—letting `make_node` serve all four agents cleanly."*

### Q103. In [`services/orchestrator/graph.py`](../services/orchestrator/graph.py#L31-L40), what happens in `parse_json_response(raw)` if the LLM returns valid JSON wrapped in text, invalid JSON, or a JSON object `{...}` instead of a list `[...]`?
```python
def parse_json_response(raw: str) -> list:
    raw = raw.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if match:
        raw = match.group(1).strip()
    try:
        return json.loads(raw)
    except Exception:
        return []
```
* **Detailed Explanation:** Let's trace all 3 inputs carefully against those exact 9 lines:
  1. **Markdown-fenced / chatter-wrapped JSON (`"Here are issues: ```json [...] ```"`):** The regex `r"```(?:json)?\s*([\s\S]*?)```"` extracts only what sits inside the triple backticks, so `json.loads(raw)` succeeds cleanly!
  2. **Invalid/truncated JSON:** `json.loads()` raises `JSONDecodeError`, which `except Exception:` catches cleanly and returns `[]`—keeping the other 3 parallel LangGraph agents intact instead of crashing the whole PR review.
  3. **JSON Dict `{...}` instead of List `[...]` (Edge case!):** Right now `json.loads(raw)` would return a `dict` even though the function signature says `-> list`—which would raise `AttributeError` later when downstream code loops `for item in items: item.get(...)`. Returning `parsed if isinstance(parsed, list) else []` (or `[parsed]` if it looks like one finding dict) is a tiny high-value defensive fix.
* **Lines to Tell the Interviewer:**
  > *"The regex strips markdown code fences and `except` falls back to `[]` on malformed JSON so one messy agent reply never crashes the other three. And adding an explicit `isinstance(parsed, list)` check prevents a subtle bug if an LLM happens to emit a single `{...}` object instead of a JSON array."*

### Q104. Why did you call `builder.add_conditional_edges(START, fan_out)` with `Send(...)` instead of normal `add_edge`?
* **Detailed Explanation:** Standard `add_edge(START, node)` transitions sequentially or statically along fixed edges. In [`services/orchestrator/graph.py`](../services/orchestrator/graph.py), **`fan_out(state)` returns `[Send(agent_name, state) for agent_name in ...]`**:
  * **`Send` is LangGraph's dynamic map-reduce / fan-out primitive:** It dispatches copies of `GraphState` to all 4 specialized nodes (`static_analysis`, `security`, `style`, `architecture`) **concurrently in one parallel superstep**.
  * Better yet, because it's returned dynamically from a Python function `fan_out`, you can easily skip an agent (for example, skipping `style` if only Terraform files changed) without rewriting static graph wiring!
* **Lines to Tell the Interviewer:**
  > *"Returning `Send` objects inside `add_conditional_edges(START, fan_out)` is LangGraph's parallel map-reduce pattern—launching all 4 specialist agents concurrently in a single superstep while keeping conditional node selection easy to customize later."*

### Q105. In `merge_node`, how does your deduplication key `(file, line, agent, message)` work—if two **different** agents flag the same line, does `merge_node` keep both or drop one?
* **Detailed Explanation:** Look closely at the 4-tuple key in [`merge_node`](../services/orchestrator/graph.py#L76-L85): `key = (item.get("file"), item.get("line"), item.get("agent"), item.get("message"))`.
  * **Two different agents on the same line:** Suppose `line 42` in `auth.py` uses raw string SQL formatting AND violates naming conventions. `security` produces `("auth.py", 42, "security", "SQL injection risk...")` while `style` produces `("auth.py", 42, "style", "Use parameterized query helper...")`. Because **`agent` is inside the tuple**, their keys differ—so **both valid perspectives are preserved**!
  * **Exact same agent duplicate:** If identical tuples appear, `seen` drops the duplicate cleanly before DB insertion.
* **Lines to Tell the Interviewer:**
  > *"Because `agent` is included inside the `(file, line, agent, message)` tuple key, two different specialists spotting distinct issues on the same line—such as Security and Architecture—are both preserved, while exact duplicate items are dropped."*

### Q106. In [`services/orchestrator/main.py`](../services/orchestrator/main.py#L41-L114), `/analyze` waits on `graph.ainvoke(...)` and `reviewer:8003`, yet returns `HTTP 202` and catches `httpx.HTTPError` with a `[WARN]` print—why?
```python
@app.post("/analyze", status_code=status.HTTP_202_ACCEPTED)
async def analyze(request: AnalyzeRequest) -> dict[str, str]:
    ...
    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            response = await client.post("http://reviewer:8003/post-review", json={...})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            print(f"[WARN] Failed to forward to reviewer: {exc}")
    return {"status": "accepted"}
```
* **Detailed Explanation:** Several important architectural and Python async details live here:
  1. **Save-Before-Publish Order:** `orchestrator` commits all AI `Finding` rows into PostgreSQL **before** calling `reviewer:8003`. Catching `httpx.HTTPError` logs `[WARN]` cleanly so the already-paid OpenAI findings aren't lost—though in production (see Q132), letting transient errors raise into Celery retries or pushing to a `publish` queue stops PRs from staying stuck in `status="pending"`.
  2. **Why `202` works:** `webhook-worker` expects a `2xx` status (`202` is valid `2xx`) once acceptance/orchestration completes.
  3. **Concurrency Gotcha (`OpenAI` vs `AsyncOpenAI`):** Inside `graph.py`, `client.chat.completions.create(...)` uses the **synchronous** OpenAI client inside `async def`/LangGraph nodes! Under high concurrency per pod, synchronous network calls block Uvicorn's event loop thread—upgrading to **`AsyncOpenAI`** (or `asyncio.to_thread`) unlocks true non-blocking asyncio concurrency across parallel PRs.
* **Lines to Tell the Interviewer:**
  > *"`orchestrator` saves all AI findings to Postgres before forwarding to `reviewer`, so catching `HTTPError` ensures paid OpenAI findings stay persisted even if `reviewer` blips—though at scale we'd publish a separate `publish` queue job so `reviewer` retries without re-running LLMs. Also, switching `graph.py` from synchronous `OpenAI` to `AsyncOpenAI` is an easy win so concurrent PRs never block Uvicorn's event loop."*

### Q107. In [`services/orchestrator/main.py`](../services/orchestrator/main.py#L126) (and [`services/reviewer/main.py`](../services/reviewer/main.py#L127)), why is `.replace("\\n", "\n")` needed when loading the PEM private key?
```python
private_key = settings.github_app_private_key.replace("\\n", "\n")
encoded_jwt = jwt.encode(payload, private_key, algorithm="RS256")
```
* **Detailed Explanation:** GitHub App RSA private keys look like multi-line PEM blocks spanning ~25 lines (`-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAK...`).
  * When engineers paste a PEM key into single-line `.env` files, Docker Compose vars, CI secrets, or single-line JSON configs, real line breaks are commonly escaped into two literal characters: `\` followed by `n` (`"\\n"` in Python strings).
  * `cryptography` / `PyJWT` rejects escaped `\n` strings with **`ValueError: Could not deserialize key data`**. Running `.replace("\\n", "\n")` normalizes both multi-line YAML secrets (`stringData: |`) and single-line escaped strings cleanly!
* **Lines to Tell the Interviewer:**
  > *"Environment files and CI secret forms often turn multi-line RSA keys into single-line strings with escaped `\\n` characters, which makes `PyJWT` crash with a key deserialization error. Calling `.replace('\\n', '\n')` guarantees the PEM block parses cleanly in both local `.env` setups and Kubernetes Secrets."*

### Q108. In [`services/orchestrator/main.py`](../services/orchestrator/main.py#L120-L125) (`get_installation_token`), why is `"iat": now - 60` set 60 seconds in the past?
```python
now = int(time.time())
payload = {
    "iat": now - 60,
    "exp": now + 600,
    "iss": settings.github_app_id,
}
```
* **Detailed Explanation:** JWT validation verifies `iat` (*Issued At*) and `exp` (*Expiration*, max 10 minutes = `600s` for GitHub Apps).
  * Across distributed data centers, system clocks between an AWS EKS EC2 worker node and GitHub's authentication servers can drift apart by 1–3 seconds (**NTP clock skew**).
  * If your EKS node clock happens to be just 1 second ahead of GitHub's clock, `"iat": now` looks like a timestamp **in the future** to GitHub—causing GitHub to reject the JWT with **`401: 'iat' claim cannot be in the future`**! Backdating `now - 60` absorbs minor clock drift safely while still keeping total token lifetime within GitHub's 10-minute rule (`now + 600` or up to 10 min from `iat`).
* **Lines to Tell the Interviewer:**
  > *"Distributed servers often differ by a couple of seconds due to NTP clock skew. Setting `iat` 60 seconds in the past ensures GitHub never thinks our JWT was issued in the future if our EKS node clock is slightly ahead of GitHub's auth server."*

---

## 14. `reviewer` & `learner` Code (`services/reviewer/main.py`, `services/learner/main.py`)

### Q109. In [`services/reviewer/main.py`](../services/reviewer/main.py#L60-L75), why do you filter `if f.get("file") and line > 0:` and pass `"side": "RIGHT"` to GitHub's PR review API?
```python
for f in request.findings:
    try:
        line = int(f.get("line") or 0)
    except (ValueError, TypeError):
        line = 0

    if f.get("file") and line > 0:
        ...
        inline_comments.append({
            "path": f.get("file"),
            "line": line,
            "side": "RIGHT",
            "body": f"**[{severity}]** ({agent})\n{message}",
        })
```
* **Detailed Explanation:** GitHub's Pull Request Reviews endpoint (`POST /repos/{repo}/pulls/{pr_number}/reviews`) rejects invalid coordinates strictly:
  1. **Defensive `int` Cast + `line > 0`:** Occasionally an LLM gives `line: null`, `"N/A"`, or `0` for file-wide architectural observations. Catching `ValueError`/`TypeError` and filtering `line > 0` keeps those general comments inside `_build_summary` on the PR Conversation tab instead of crashing inline comment validation.
  2. **`"side": "RIGHT"`:** Inside a GitHub split/unified diff, **`LEFT`** (`-` red lines) represents old deleted code, whereas **`RIGHT`** (`+` green lines and unchanged new-file context) anchors the inline review box onto the developer's **new proposed code**!
* **Lines to Tell the Interviewer:**
  > *"LLMs sometimes return `0` or `null` for general architectural findings, so casting safely and checking `line > 0` keeps invalid coordinates out of GitHub's inline payload while preserving them in the top summary. And setting `side: 'RIGHT'` anchors comments directly onto the newly changed `+` code rather than old deleted lines."*

### Q110. Why does `post_review` check `if not request.findings:` at the top instead of posting an empty `"Looks good!"` review?
* **Detailed Explanation:** Automatically posting `"Looks good!"` on every trivial push, doc tweak, or clean commit creates heavy **PR notification fatigue**:
  * Skipping early when `findings` is empty avoids emailing every reviewer on the repo unnecessarily.
  * It also saves outbound GitHub App JWT generation (`RS256` signing + `/access_tokens` + `/reviews` HTTP calls) on clean PRs *(though marking `PullRequest.status = "reviewed"` cleanly even on 0-finding commits is a helpful status hygiene improvement—paired later with a green GitHub Checks API status!)*.
* **Lines to Tell the Interviewer:**
  > *"Returning early when `findings` is empty avoids annoying teams with noisy bot 'Looks good!' emails on every clean commit and skips unnecessary GitHub App token and `/reviews` API calls."*

### Q111. In [`services/learner/main.py`](../services/learner/main.py#L26-L31), why does `Finding.severity.in_(["warning", "error"])` ignore `"info"` findings when learning patterns?
```python
result = await session.execute(
    select(Finding).where(
        Finding.pr_id == request.pr_id,
        Finding.severity.in_(["warning", "error"]),
    )
)
```
* **Detailed Explanation:** Because `patterns` gets injected straight back into `orchestrator`'s `_style_prompt` for every future PR on that repository, **prompt hygiene matters**:
  * `"info"` comments are often optional minor nits or context-specific observations. Storing hundreds of `"info"` messages would crowd out important patterns from `ORDER BY frequency DESC LIMIT 10` and cause the Style agent to nag developers over trivial preferences.
  * Filtering strictly for **`["warning", "error"]`** acts as a signal-to-noise filter so `learner` promotes only genuine recurring bugs and enforced team standards.
* **Lines to Tell the Interviewer:**
  > *"`info` findings are low-severity optional suggestions. Filtering strictly for `warning` and `error` ensures the `patterns` table captures real, high-signal conventions instead of polluting future top-10 Style prompts with trivial nits."*

### Q112. In [`services/learner/main.py`](../services/learner/main.py#L39-L51), how does PostgreSQL's `insert(Pattern).values(...).on_conflict_do_update(...)` work, and what DB constraint makes `index_elements=["repo_full_name", "pattern_text"]` valid?
```python
stmt = (
    insert(Pattern)
    .values(
        repo_full_name=request.repo_full_name,
        pattern_text=finding.message,
        agent=finding.agent or "general",
        frequency=1,
    )
    .on_conflict_do_update(
        index_elements=["repo_full_name", "pattern_text"],
        set_={"frequency": Pattern.frequency + 1},
    )
)
```
* **Detailed Explanation:** Standard SQL `INSERT` throws a `UniqueViolationError` if a matching row already exists, forcing developers into fragile `SELECT -> if exists UPDATE else INSERT` loops that break under concurrency.
  * PostgreSQL's **`ON CONFLICT (col1, col2) DO UPDATE`** executes atomically inside the database engine in **one query**—inserting (`frequency=1`) if new, or incrementing `Pattern.frequency + 1` in-place if the `(repo_full_name, pattern_text)` pair collides.
  * **Crucial Prerequisite:** PostgreSQL strictly refuses `index_elements=["repo_full_name", "pattern_text"]` unless an exact unique index/constraint exists over those columns—which is backed explicitly by `UniqueConstraint("repo_full_name", "pattern_text", name="uq_repo_pattern")` in [`db/models.py`](../db/models.py#L92) and migration [`fd60e0b17b18_initial_schema.py`](../db/migrations/versions/fd60e0b17b18_initial_schema.py#L32).
* **Lines to Tell the Interviewer:**
  > *"PostgreSQL rejects `ON CONFLICT` unless a matching unique index exists—which is provided by our `uq_repo_pattern` constraint on `(repo_full_name, pattern_text)`. That lets `learner` insert new rules or atomically increment `frequency + 1` in one single race-proof query."*

---

## 15. Alembic, `db/models.py` & Evaluation (`scripts/evaluate.py`)

### Q113. Why are SQLAlchemy models (`PullRequest`, `Finding`, `Pattern`) defined inside `db/models.py` **and** inside individual service `models.py` files? What is the trade-off there?
* **Detailed Explanation:** Look across `services/webhook/models.py`, `services/orchestrator/`, `services/reviewer/`, `services/learner/`, and root `db/models.py`:
  * **Why it is structured this way now (Container Independence):** Each microservice (`orchestrator`, `reviewer`, `learner`, `gateway`) builds directly from `COPY services/<name>/ .` without copying shared Python monorepo libraries (`pip install -e ../shared`), keeping every Dockerfile ultra-simple and decoupled (except `webhook` copying `db/` solely so `db-migrate` can run Alembic).
  * **Real Engineering Trade-Off:** Any time a new column is added in `db/models.py` (like `code_snippet` in `findings`), engineers must remember to update the matching service `models.py` files too or services risk drift. At larger team scale, you unify this by publishing a tiny versioned shared Python wheel (`common-db`) installed via `requirements.txt`.
* **Lines to Tell the Interviewer:**
  > *"Each microservice currently keeps its own local `models.py` so its Docker build only needs its own folder without packaging shared libraries, while `db/models.py` drives Alembic migrations. The clear trade-off is schema synchronization overhead across services—which at larger scale we'd solve by extracting one shared internal `db` package."*

### Q114. In [`db/migrations/env.py`](../db/migrations/env.py#L13-L26), why does it append `parents[2]` to `sys.path` and overwrite `sqlalchemy.url` from `os.environ["DATABASE_URL"]`?
```python
sys.path.append(str(Path(__file__).resolve().parents[2]))
from db.models import Base

database_url = os.environ.get("DATABASE_URL", config.get_main_option("sqlalchemy.url"))
config.set_main_option("sqlalchemy.url", database_url)
```
* **Detailed Explanation:** When Kubernetes runs `db-migrate` ([`migration-job.yaml`](../infra/k8s/migration-job.yaml)) with `workingDir: /db` running `alembic -c /db/alembic.ini upgrade head`:
  1. **`sys.path.append(...parents[2])`:** Because `env.py` lives at `/db/migrations/env.py`, `.parents[2]` resolves to `/` (repo root). Appending root ensures `from db.models import Base` succeeds cleanly regardless of working directory so Alembic autogenerate/metadata can inspect all tables.
  2. **Overwriting `sqlalchemy.url` from `DATABASE_URL`:** `alembic.ini` shouldn't hardcode real RDS passwords in Git. Overriding `sqlalchemy.url` dynamically injects the live `DATABASE_URL` passed securely via Kubernetes `app-secrets`!
* **Lines to Tell the Interviewer:**
  > *"Appending `parents[2]` puts the root folder on Python's path so `env.py` can always import `db.models.Base`, and overriding `sqlalchemy.url` from `DATABASE_URL` ensures migrations connect cleanly to the runtime Kubernetes secret instead of keeping RDS credentials hardcoded in `alembic.ini`."*

### Q115. Why did you set `poolclass=pool.NullPool` inside [`db/migrations/env.py`](../db/migrations/env.py#L77-L81)?
```python
connectable = async_engine_from_config(
    config.get_section(config.config_ini_section, {}),
    prefix="sqlalchemy.",
    poolclass=pool.NullPool,
)
```
* **Detailed Explanation:** Long-running web servers (`webhook`, `orchestrator`) keep persistent connection pools (`pool_pre_ping=True`) open to avoid handshake overhead on every webhook.
  * An **Alembic migration Job (`db-migrate`)** is the exact opposite: it connects once, runs DDL changes in a few hundred milliseconds, and exits immediately (`restartPolicy: Never`).
  * Setting **`poolclass=pool.NullPool`** disables persistent pooling so SQLAlchemy closes the RDS TCP socket immediately upon completion—leaving zero lingering idle connections on `db.t3.micro`!
* **Lines to Tell the Interviewer:**
  > *"Unlike web APIs that reuse warm pools, Alembic migrations run once and exit immediately. `NullPool` ensures SQLAlchemy doesn't hold idle pooled sockets open on our small RDS instance and closes the connection cleanly as soon as migrations finish."*

### Q116. In [`scripts/evaluate.py`](../scripts/evaluate.py#L37-L65), why call `sys.exit(0)` when there are no rows, vs `sys.exit(1)` when `faithfulness_score < 0.7`?
```python
if not rows:
    print("[INFO] No findings found, skipping evaluation.")
    sys.exit(0)
...
if faithfulness_score < 0.7:
    print(f"Faithfulness score {faithfulness_score:.4f} is below threshold 0.7")
    sys.exit(1)
```
* **Detailed Explanation:** Every Kubernetes Job (`evaluate-job.yaml`, `backoffLimit: 0`) and GitHub Actions workflow (`evaluate.yml`) determines pass/fail strictly from its process exit code (`0` = green `Complete`, non-zero = red `Failed`):
  * **`if not rows: sys.exit(0)` (Fresh Environment Safety):** On a brand-new cluster before any PRs have been opened, `findings` is empty—exiting `0` keeps scheduled CI green instead of failing falsely on empty data.
  * **`if faithfulness_score < 0.7: sys.exit(1)` (Quality Regression Gate):** Once real AI findings exist, if average hallucination resistance drops below `70%`, exiting `1` fails the Kubernetes Job and flags `.github/workflows/evaluate.yml` red immediately.
* **Lines to Tell the Interviewer:**
  > *"On a brand-new environment with zero PR findings yet, returning `0` prevents false CI failures; once findings exist, exiting `1` whenever mean RAGAS faithfulness drops below `0.7` acts as an automated quality gate catching prompt hallucinations."*

### Q117. In [`scripts/evaluate.py`](../scripts/evaluate.py#L59-L65), could `scores["faithfulness"].mean()` return `NaN`, and how does that behave in the `< 0.7` check?
```python
faithfulness_score = (
    scores["faithfulness"].mean() if "faithfulness" in scores.columns else 1.0
)
if faithfulness_score < 0.7:
    sys.exit(1)
```
* **Detailed Explanation:** **Yes—this is a classic IEEE-754 floating-point trap in Python/Pandas!**
  * If RAGAS encounters an OpenAI timeout or parser issue scoring rows, `scores["faithfulness"].mean()` evaluates to `float('nan')` (*Not a Number*).
  * Per IEEE-754 rules, **every comparison with `NaN` evaluates to `False`** (`NaN < 0.7 == False`!), meaning `sys.exit(1)` gets skipped and a completely broken evaluation run silently exits `0` (passing green)!
  * Adding `math.isnan(faithfulness_score)` inside the check (`if math.isnan(faithfulness_score) or faithfulness_score < 0.7:`) makes the CI quality gate fail-closed safely.
* **Lines to Tell the Interviewer:**
  > *"Great edge case—if RAGAS fails on LLM eval calls and `.mean()` yields `NaN`, IEEE-754 evaluates `NaN < 0.7` as `False`, letting a broken evaluation silently exit `0`! Checking `math.isnan(faithfulness_score)` makes the CI gate cleanly fail-closed."*

---

## 16. Kubernetes YAML Specifics (`infra/k8s/*.yaml`)

### Q118. In `migration-job.yaml`, why does it specify `workingDir: /db` and `backoffLimit: 3`, while `evaluate-job.yaml` specifies `backoffLimit: 0`?
* **Detailed Explanation:** Compare [`infra/k8s/migration-job.yaml`](../infra/k8s/migration-job.yaml) and [`infra/k8s/evaluate-job.yaml`](../infra/k8s/evaluate-job.yaml):
  * **`db-migrate` (`workingDir: /db`, `backoffLimit: 3`):** Ensures `alembic -c /db/alembic.ini upgrade head` finds `migrations/` relative to `/db`, and allows up to **3 automatic retries** if RDS is still finishing provisioning or momentarily unreachable right after `terraform apply`.
  * **`evaluate` (`backoffLimit: 0`):** Every run of RAGAS `evaluate.py` over 50 findings fires dozens of OpenAI grading calls (costing money). If RAGAS fails because `faithfulness < 0.7`, retrying 3 times wouldn't pass—it would just triple your OpenAI bill! `backoffLimit: 0` fails CI right away on the first failure.
* **Lines to Tell the Interviewer:**
  > *"`db-migrate` sets `workingDir: /db` for Alembic paths and `backoffLimit: 3` to ride out brief DB startup blips during first deploys, whereas `evaluate-job` sets `backoffLimit: 0` so a failing RAGAS quality threshold fails CI immediately without wasting extra OpenAI grading tokens retrying."*

### Q119. In `evaluate-job.yaml`, why did you inject only `DATABASE_URL` and `OPENAI_API_KEY` via `secretKeyRef` instead of `envFrom` like all the Deployments?
* **Detailed Explanation:** Look at [`infra/k8s/evaluate-job.yaml`](../infra/k8s/evaluate-job.yaml#L13-L23) vs Deployments like [`gateway.yaml`](../infra/k8s/gateway.yaml):
  * Deployments use `envFrom: secretRef: app-secrets`, loading all keys (`OPENAI_API_KEY`, `GITHUB_WEBHOOK_SECRET`, `GITHUB_APP_PRIVATE_KEY`, etc.).
  * **Principle of Least Privilege:** `scripts/evaluate.py` only runs a SQL query on RDS and evaluates text via OpenAI—it never calls GitHub! Injecting strictly `DATABASE_URL` and `OPENAI_API_KEY` via individual `secretKeyRef` entries guarantees that even a compromised batch dependency never sees your `GITHUB_APP_PRIVATE_KEY` or webhook signing secret.
* **Lines to Tell the Interviewer:**
  > *"Principle of least privilege: `evaluate.py` only reads findings from Postgres and calls OpenAI, so injecting just `DATABASE_URL` and `OPENAI_API_KEY` via `secretKeyRef` ensures our GitHub App private key and webhook secret are never exposed inside batch job containers."*

### Q120. In `secret.yaml`, why use `stringData:` instead of `data:`?
* **Detailed Explanation:** Kubernetes `Secret` manifests support two keys:
  * **`data:`** requires values to be pre-encoded into unreadable Base64 strings manually—painful for multi-line 2048-bit RSA keys and prone to trailing-newline encoding mistakes.
  * **`stringData:`** accepts clean readable plaintext templates (plus YAML `|` multi-line blocks for `GITHUB_APP_PRIVATE_KEY`), and Kubernetes automatically converts them to Base64 inside `etcd` upon `kubectl apply`. *(Production note: Never commit real secret values to Git—use **AWS Secrets Manager + External Secrets Operator** or Sealed Secrets in real production.)*
* **Lines to Tell the Interviewer:**
  > *"`stringData:` lets Kubernetes Base64-encode values automatically at `apply` time so multi-line PEM keys stay readable in manifests—and in real production we'd fetch secrets from AWS Secrets Manager via External Secrets Operator rather than storing values in YAML files."*

### Q121. In `configmap.yaml`, why do internal service URLs look like `"http://orchestrator:8002"` without `.default.svc.cluster.local`?
* **Detailed Explanation:** Inside every Kubernetes Pod, Kubelet generates `/etc/resolv.conf` containing DNS search suffixes: `search default.svc.cluster.local svc.cluster.local cluster.local`.
  * Because all 5 Services (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`) live inside the same **`default` namespace**, calling short hostname `orchestrator` instructs CoreDNS to resolve `orchestrator.default.svc.cluster.local` automatically—keeping URLs short and clean. *(Note: If services lived in separate namespaces like `ai-review` vs `ingress`, you'd use `http://orchestrator.ai-review.svc.cluster.local:8002`.)*
* **Lines to Tell the Interviewer:**
  > *"Since every microservice deploys into the same namespace (`default`), Kubernetes configures `/etc/resolv.conf` with CoreDNS search domains that automatically resolve `orchestrator` to `orchestrator.default.svc.cluster.local`."*

### Q122. In `webhook-worker.yaml` and `learner-worker.yaml`, why is `initialDelaySeconds: 60` and `timeoutSeconds: 30` much higher than the FastAPI `/health` probes (`5s` / `10s`)?
* **Detailed Explanation:** Compare probe mechanics inside [`webhook-worker.yaml`](../infra/k8s/webhook-worker.yaml#L31-L37) vs [`orchestrator.yaml`](../infra/k8s/orchestrator.yaml#L36-L47):
  * **FastAPI HTTP Probe (`5s` / `10s`):** Kubelet sends a tiny HTTP GET directly into a running Uvicorn process returning `{"status": "ok"}` in `< 2ms`—requiring almost zero startup wait or CPU.
  * **Celery `exec` Probe (`initialDelaySeconds: 60`, `periodSeconds: 120`, `timeoutSeconds: 30`):** Spawns a fresh Python CLI process (`celery -A worker inspect ping --timeout=10`), connects over TCP to ElastiCache Redis, broadcasts a control message, and waits for the busy worker loop to answer. Tight 5s timeouts would falsely mark healthy workers dead during cold Redis boots or heavy AI runs!
* **Lines to Tell the Interviewer:**
  > *"Unlike an instant in-memory FastAPI `/health` HTTP endpoint, `celery inspect ping` boots a CLI subprocess and round-trips a control check over Redis. Setting `initialDelaySeconds: 60` and `timeoutSeconds: 30` prevents Kubernetes from falsely killing busy workers during startup or long AI tasks."*

### Q123. In `hpa.yaml`, why does `orchestrator-hpa` scale on **CPU utilization (`70%`)**—is an LLM API service actually CPU-bound or I/O-bound, and what metric might scale better later?
* **Detailed Explanation:** Inspecting [`infra/k8s/hpa.yaml`](../infra/k8s/hpa.yaml) reveals an important staging vs advanced-production insight:
  * **Is `orchestrator` CPU-bound?** Mostly **I/O-bound**! While JSON/diff parsing and Pydantic validation use some CPU, ~90%+ of `/analyze` wall-clock time is spent waiting passively on OpenAI and GitHub HTTPS sockets (`await` / socket I/O).
  * **Why `70%` CPU HPA is used today:** Built-in Kubernetes Metrics Server tracks CPU out of the box without extra infrastructure, giving a zero-setup auto-scaling baseline (`2` to `6` pods).
  * **Better Metric for Production:** Installing **KEDA (Kubernetes Event-driven Autoscaling)** to scale on **Redis queue depth (`LLEN webhook`)** or Prometheus **active in-flight `/analyze` requests** reacts instantly when PR spikes hit—even when CPU stays low waiting on OpenAI!
* **Lines to Tell the Interviewer:**
  > *"CPU HPA (`70%`) is a simple built-in Kubernetes starting point, though realistically `orchestrator` is mostly I/O-bound waiting on OpenAI and GitHub responses rather than pegging CPU. In production, adding KEDA to autoscale `orchestrator` and `webhook-worker` on Redis queue depth (`LLEN webhook`) reacts much faster to real PR bursts."*

### Q124. Notice `gateway.yaml` has `targetPort: 8000` and `ingress.yaml` forwards `port: 80` $\rightarrow$ `gateway:8000`—how would you add **HTTPS (TLS on port 443)** to `ingress.yaml`?
* **Detailed Explanation:** You never have to mess with SSL certificates or Python Uvicorn TLS flags inside [`gateway`](../services/gateway/Dockerfile)—let AWS manage TLS termination right at the ALB edge:
  1. Provision a free SSL certificate in **AWS Certificate Manager (ACM)** for your domain (e.g., `reviews.yourcompany.com`).
  2. Update [`infra/k8s/ingress.yaml`](../infra/k8s/ingress.yaml) annotations with:
     * `alb.ingress.kubernetes.io/certificate-arn: arn:aws:acm:us-east-1:...`
     * `alb.ingress.kubernetes.io/listen-ports: '[{"HTTP": 80}, {"HTTPS": 443}]'`
     * `alb.ingress.kubernetes.io/ssl-redirect: '443'` (automatically redirects plaintext HTTP `80` to HTTPS `443`).
  3. The AWS ALB decrypts TLS traffic cleanly at port `443` and forwards plaintext HTTP internally over your private VPC (`target-type: ip`) to `gateway:8000` with zero changes to FastAPI!
* **Lines to Tell the Interviewer:**
  > *"We offload TLS cleanly to the AWS ALB without touching Python code: provision an ACM certificate, then add `certificate-arn`, port `443` in `listen-ports`, and `ssl-redirect: '443'` inside `ingress.yaml` annotations. The ALB terminates HTTPS at the edge and forwards decrypted traffic to `gateway:8000` inside our private VPC."*

---

# Part 3: CI/CD, Break-It Scenarios & System Design Questions (Q125–Q142)

## 17. GitHub Actions CI/CD & Dockerfile Fixes (`.github/workflows/`)

### Q125. Why use a shared reusable workflow (`service-ci.yml`), and how do `actions/checkout@v4`, `inputs`, `required: true`, and `secrets` work without any `import` statement?
* **Detailed Explanation:** Look at [`.github/workflows/service-ci.yml`](../.github/workflows/service-ci.yml) alongside [`gateway.yml`](../.github/workflows/gateway.yml), [`webhook.yml`](../.github/workflows/webhook.yml), [`orchestrator.yml`](../.github/workflows/orchestrator.yml), [`reviewer.yml`](../.github/workflows/reviewer.yml), and [`learner.yml`](../.github/workflows/learner.yml):
  1. **DRY Pipeline + Path Triggers:** All 5 services share the same `test` $\rightarrow$ `build-and-push` $\rightarrow$ `deploy` pipeline via `on: workflow_call`, while thin callers filter `paths: ["services/<name>/**"]` so editing `reviewer` never rebuilds all 5 images.
  2. **How `- uses: actions/checkout@v4` fetches the repo automatically:** GitHub Actions is a runner specification (not Python code needing `import`). `uses:` tells GitHub to download the official `github.com/actions/checkout` plugin onto the Ubuntu VM, and GitHub automatically provides built-in context (`github.repository`, `github.ref`, `$GITHUB_SHA`) plus a temporary `GITHUB_TOKEN` (scoped by `permissions: contents: read`) so `checkout@v4` clones your exact commit with zero hardcoded URLs.
  3. **Where `${{ inputs.* }}` & `required: true` come from:** Think of `inputs:` like Python function parameters. `service` has `required: true`, so GitHub blocks any caller that omits `with: service: ...`, whereas `extra_deployment` has `required: false` and `default: ""` (passed only by `webhook.yml` and `learner.yml`).
  4. **Where `${{ secrets.* }}` come from:** Encrypted values (`AWS_ACCOUNT_ID`, `AWS_ROLE_ARN`, `EKS_CLUSTER_NAME`) are saved once in GitHub **Repo Settings $\rightarrow$ Secrets and variables $\rightarrow$ Actions**, and handed down via **`secrets: inherit`** inside each thin caller workflow.
* **Lines to Tell the Interviewer:**
  > *"We used GitHub Actions `workflow_call` so all 5 microservices share one tested pipeline in `service-ci.yml`. Each caller acts like a function call—passing `service` (`required: true`), optional `extra_deployment`, and `secrets: inherit` from repo settings—while GitHub automatically hands `actions/checkout@v4` the repo context and read-only `GITHUB_TOKEN` to clone the commit."*

### Q126. Why do we need both `webhook.yaml` and `webhook-worker.yaml` (and why does CI use `extra_deployment`), instead of combining FastAPI and Celery into one Deployment?
* **Detailed Explanation:** Even though `webhook` + `webhook-worker` (and `learner` + `learner-worker`) share the **exact same ECR Docker image**, they run **two completely different processes** inside Kubernetes:
  1. **Why two separate Deployments (`webhook.yaml` vs `webhook-worker.yaml`):**
     * **Different entrypoints & ports:** [`webhook.yaml`](../infra/k8s/webhook.yaml) runs the image's default `uvicorn` HTTP server (`:8001`) behind a `ClusterIP` Service using HTTP `/health` readiness/liveness probes, whereas [`webhook-worker.yaml`](../infra/k8s/webhook-worker.yaml) overrides `command:` to `["celery", "-A", "worker", "worker", "--loglevel=info", "-Q", "webhook"]`, opens zero ports, and uses an `exec` `celery inspect ping` probe.
     * **Why not 2 processes inside 1 container (`supervisord`)?** Kubernetes tracks only PID 1; mixing web + worker inside one container tangles probes and makes an `OOMKilled` worker kill your HTTP webhook receiver!
     * **Why not 2 containers inside 1 Pod (Sidecar)?** In Kubernetes, **the Pod is the unit of scaling** (`replicas`). Putting both in one Pod forces 1-to-1 scaling forever—whereas separate Deployments let [`learner.yaml`](../infra/k8s/learner.yaml) run `replicas: 2` while [`learner-worker.yaml`](../infra/k8s/learner-worker.yaml) stays at `replicas: 1`, and let `webhook-worker` scale during PR storms independently of `webhook`.
  2. **Why `extra_deployment` exists in [`service-ci.yml`](../.github/workflows/service-ci.yml#L96-L100):** When `services/webhook/**` updates on `main`, CI pushes one Docker image (`webhook:$GITHUB_SHA`) and runs `kubectl set image` on **both** `deployment/webhook` and `deployment/webhook-worker` (`extra_deployment`) so worker code never stays stale! Same for `learner` + `learner-worker`.
* **Lines to Tell the Interviewer:**
  > *"Although `webhook` and `webhook-worker` share one ECR Docker image, they run two completely different processes with different startup commands, probes, and scaling needs. Keeping them as separate Deployments lets workers scale and restart independently without ever dropping HTTP webhooks—and passing `extra_deployment` in CI ensures one image push rolls out both the API and companion worker cleanly."*

### Q127. Why does `service-ci.yml` build from root `.`, tag BOTH `:$GITHUB_SHA` and `:latest`, push twice, and watch `db/**` in `webhook.yml`?
* **Detailed Explanation:** Look closely at [`service-ci.yml`](../.github/workflows/service-ci.yml#L71-L80) and [`webhook.yml`](../.github/workflows/webhook.yml#L6-L10):
  1. **Root `.` Build Context:** Docker can only `COPY` files inside its build context directory. Inside [`services/webhook/Dockerfile`](../services/webhook/Dockerfile), `COPY services/webhook/ .` AND `COPY db/ /db/` reach across two sibling root folders so the `db-migrate` Job can reuse `webhook:latest`. Building from repo root `.` via `-f ./services/$SERVICE/Dockerfile .` gives Docker access to both folders.
  2. **`docker build` + `docker tag` + 2x `docker push`:** `docker build -t ...:$GITHUB_SHA` compiles one box stamped with the exact Git commit SHA. Then `docker tag ...:$GITHUB_SHA ...:latest` attaches a **second alias sticker (`:latest`) without rebuilding anything**. Pushing `:$GITHUB_SHA` uploads the image layers once; pushing `:latest` immediately after skips re-uploading already-stored layers and just moves ECR's `:latest` pointer.
  3. **Why `webhook.yml` watches `db/**`:** If someone adds an Alembic migration in `db/migrations/versions/` without touching `services/webhook/main.py`, watching `["services/webhook/**", "db/**"]` guarantees `webhook:latest` still rebuilds with the new migration!
* **Lines to Tell the Interviewer:**
  > *"`webhook/Dockerfile` copies both `services/webhook/` and root `db/`, so Docker builds run from repo root `.` and `webhook.yml` watches `db/**`. In CI, we build once tagged with the commit `$GITHUB_SHA`, alias `:latest` via `docker tag` without rebuilding, and push both so we get immutable commit traceability plus an updated `:latest` pointer."*

### Q127B. Every service has a `Dockerfile`, but `gateway.yaml` only has one `image:` line—how does AWS know what to build, where to store it in ECR, and how does EKS pull it without a password?
* **Detailed Explanation:** AWS never reads your `Dockerfile`s directly. Three separate mechanisms connect `Dockerfile` $\rightarrow$ **ECR** $\rightarrow$ **EKS**:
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
  1. **Build & Push (`Dockerfile` $\rightarrow$ ECR):** Each thin caller (e.g., [`gateway.yml`](../.github/workflows/gateway.yml#L16-L20)) passes `service: gateway` to [`service-ci.yml`](../.github/workflows/service-ci.yml#L69-L80), which logs Docker into ECR via `amazon-ecr-login@v2`, builds `-f ./services/$SERVICE/Dockerfile .`, and pushes both `:$GITHUB_SHA` and `:latest` into the matching ECR repository created by [`infra/terraform/main.tf`](../infra/terraform/main.tf#L332-L340) (`name = "gateway"`). Same pattern for all 5 services plus `evaluate` in [`evaluate.yml`](../.github/workflows/evaluate.yml#L40-L43).
  2. **Why one `image:` line is enough to locate it:** [`gateway.yaml`](../infra/k8s/gateway.yaml#L80) encodes a globally unique registry address: `<AWS_ACCOUNT_ID>` (injected via `envsubst` / PowerShell `-replace` on first apply) + `.dkr.ecr.us-east-1.amazonaws.com` (region endpoint) + `/gateway` (exact ECR repo name) + `:latest` (tag). On every subsequent push to `main`, [`service-ci.yml`](../.github/workflows/service-ci.yml#L110-L113) swaps that tag live in EKS with `kubectl set image` (including `extra_deployment` for `webhook-worker` and `learner-worker`).
  3. **Passwordless Pull (`no imagePullSecrets`):** `terraform-aws-modules/eks/aws` ([`infra/terraform/main.tf`](../infra/terraform/main.tf#L74-L141)) automatically attaches **`AmazonEC2ContainerRegistryReadOnly`** to the `t3.small` EKS worker node IAM role. When a Pod is scheduled onto a node, `kubelet` uses that IAM role to fetch a temporary ECR token automatically, pulls the image layers over HTTPS, and runs the container.
* **Lines to Tell the Interviewer:**
  > *"AWS never reads our `Dockerfile`s—GitHub Actions builds each `Dockerfile` once and pushes the compiled image into the matching ECR repo (`gateway`, `webhook`, etc.). Inside `gateway.yaml`, that single `image:` line contains the full address—account ID, region, repo name, and tag—which CI updates live with `kubectl set image`. And EKS doesn't need `imagePullSecrets` or passwords because the EKS worker node IAM role automatically includes `AmazonEC2ContainerRegistryReadOnly`, so `kubelet` authenticates and pulls from private ECR seamlessly."*

### Q128. How does GitHub Actions authenticate to AWS, log Docker into ECR (`amazon-ecr-login@v2`), and connect `kubectl` to EKS (`update-kubeconfig`) without static AWS keys?
* **Detailed Explanation:** Because Jobs `build-and-push` and `deploy` each spin up a brand-new empty Ubuntu VM, authentication happens in clean layered steps ([`service-ci.yml`](../.github/workflows/service-ci.yml#L62-L102)):
  1. **Step A — AWS IAM Login via OIDC (`configure-aws-credentials@v4`):** With `permissions: id-token: write`, GitHub mints a short-lived signed OIDC token tied to this repo and branch (`main`). AWS STS exchanges it for temporary credentials under `secrets.AWS_ROLE_ARN` (`github-actions-ai-reviewer`)—zero permanent keys stored in GitHub.
  2. **Step B — Docker Registry Login (`amazon-ecr-login@v2`):** Having AWS CLI credentials does **not** automatically log the `docker` daemon in (`docker push` would fail with `no basic auth credentials`). `amazon-ecr-login@v2` asks AWS ECR for a temporary 12-hour password and runs `docker login` against `<AWS_ACCOUNT_ID>.dkr.ecr.us-east-1.amazonaws.com`.
  3. **Step C — Kubernetes Login (`aws eks update-kubeconfig`) in Job 3 (`deploy`):** A fresh VM's `kubectl` doesn't know your cluster address or credentials. Job 3 re-authenticates via OIDC and runs `aws eks update-kubeconfig`, writing EKS's API server HTTPS URL, CA certificate, and `aws eks get-token` auth helper into `~/.kube/config`—which EKS trusts via Terraform's `access_entries` (`AmazonEKSClusterAdminPolicy` in [`infra/terraform/main.tf`](../infra/terraform/main.tf#L91-L103)). *(Also why `deploy` repeats the `if: push && main` check: GitHub Actions otherwise runs downstream `needs:` jobs if an upstream job was merely skipped!)*
* **Lines to Tell the Interviewer:**
  > *"We avoid static AWS keys completely using GitHub OIDC (`id-token: write`). Both build and deploy VMs assume our AWS IAM role temporarily via STS; then `amazon-ecr-login@v2` logs the Docker daemon into private ECR with a 12-hour token so `docker push` succeeds, and `aws eks update-kubeconfig` points `kubectl` at EKS where Terraform's `access_entries` grants cluster admin access."*

### Q129. What real Docker and CI bugs did you discover and fix when building the `.github/workflows/` pipeline?
* **Detailed Explanation:** Three subtle cross-platform/packaging bugs caught during Docker + CI setup are great real-world debugging stories:
  1. **Removing `--user` in [`services/gateway/Dockerfile`](../services/gateway/Dockerfile#L19-L20):** Previously `pip install --user` installed binaries like `uvicorn` into `/root/.local/bin` (not on default Linux `$PATH`), which causes `CMD ["uvicorn", ...]` to fail at container boot with `executable file not found in $PATH`! Installing globally (`pip install --no-cache-dir -r requirements.txt`) puts `uvicorn` cleanly on `$PATH`.
  2. **Lowercase `dockerfile` vs capital `Dockerfile`:** Windows NTFS is case-insensitive, so lowercase `services/gateway/dockerfile` worked locally—but GitHub Actions runs on **case-sensitive Ubuntu Linux (`ubuntu-latest`)**, where `docker build -f ./services/$SERVICE/Dockerfile .` crashes with `file not found`. Renaming all service files cleanly to capital `Dockerfile` fixed cross-platform CI.
  3. **Conditional `pytest` guard in [`service-ci.yml`](../.github/workflows/service-ci.yml#L46-L49):** Checking `if [ -d tests ]; then pip install --no-cache-dir pytest && pytest; fi` keeps CI functional now while automatically installing and running `pytest` the moment a service adds unit tests (without failing when `tests/` doesn't exist yet).
* **Lines to Tell the Interviewer:**
  > *"Two subtle Docker bugs came up preparing Linux CI: first, removing `pip install --user` in `gateway/Dockerfile` because installing executables into `/root/.local/bin` leaves `uvicorn` off global `$PATH`; second, renaming lowercase `dockerfile` files to capital `Dockerfile` because Windows ignores filename casing locally while `ubuntu-latest` GitHub runners fail case-sensitively."*

### Q130. How does [`.github/workflows/evaluate.yml`](../.github/workflows/evaluate.yml) run RAGAS quality checks on EKS cleanly each week?
* **Detailed Explanation:** Look at lines 11–61 of [`.github/workflows/evaluate.yml`](../.github/workflows/evaluate.yml):
  1. **Schedule + Manual Trigger:** Runs automatically every Monday at `09:00 UTC` (`cron: "0 9 * * 1"`) AND allows instant testing via `workflow_dispatch`.
  2. **Fresh Image + Placeholder Injection:** Builds [`scripts/Dockerfile`](../scripts/Dockerfile) $\rightarrow$ pushes `$ECR_REGISTRY/evaluate:latest` $\rightarrow$ deletes any stale prior `job/evaluate` $\rightarrow$ runs `sed "s|IMAGE_PLACEHOLDER|$ECR_REGISTRY/evaluate:latest|g" infra/k8s/evaluate-job.yaml | kubectl apply -f -` so `evaluate-job.yaml` never hardcodes a personal AWS account ID in Git.
  3. **Blocking Gate + Guaranteed Cleanup:** `kubectl wait --for=condition=complete --for=condition=failed job/evaluate --timeout=600s` fails the GitHub Actions run if RAGAS exits `1` (`faithfulness < 0.7`), while `if: always()` prints `kubectl logs job/evaluate` and deletes the finished Job regardless of pass/fail.
* **Lines to Tell the Interviewer:**
  > *"`evaluate.yml` runs every Monday or on demand—building `scripts/Dockerfile`, swapping `IMAGE_PLACEHOLDER` in `evaluate-job.yaml` with our ECR URL via `sed`, waiting up to 600s for the EKS Job to complete, always printing logs so we can inspect RAGAS scores, and failing CI if faithfulness falls below `0.7`."*

---

## 18. Break-It Scenarios, Distributed Architecture & Comparisons

### Q131. Break-It Question: What happens if `webhook` commits `status='pending'` to PostgreSQL, and Redis happens to be down right before `analyze_pr.apply_async` runs?
* **Detailed Explanation:** Trace [`services/webhook/main.py`](../services/webhook/main.py) line by line—this exposes a classic distributed **dual-write split-brain** edge case:
  1. `await session.commit()` saves the new `PullRequest` row (`status = "pending"`) permanently inside RDS.
  2. Next, `analyze_pr.apply_async(...)` fails connecting to Redis, throwing an unhandled `500` back to `gateway`/GitHub.
  3. **The Hidden Trap:** When GitHub automatically retries that webhook a minute later, `webhook` queries PostgreSQL by `(repo_full_name, pr_number, head_sha)`, finds the orphaned `"pending"` row from step 1, and replies `{"status": "already_processing"}`—silently skipping that PR review forever!
  4. **Production Fix:** Either catch broker exceptions immediately after commit to roll back/mark `"queue_failed"` so retries re-queue cleanly, OR implement the **Transactional Outbox Pattern** (save an `outbox_events` row inside the exact same Postgres transaction + run a 2-minute CronJob sweeper that re-enqueues any row still `"pending"` with no queued job).
* **Lines to Tell the Interviewer:**
  > *"That's a classic dual-write edge case: if `webhook` commits `status='pending'` to Postgres and Redis blips right before `apply_async`, GitHub's retry sees that orphaned `'pending'` row and returns `already_processing`! In production, catching broker failures or adding a Transactional Outbox sweeper for stale `'pending'` rows prevents silent drops."*

### Q132. Break-It Question: In `orchestrator/main.py`, what happens if `reviewer:8003` is unreachable when forwarding findings?
* **Detailed Explanation:** Look closely at `orchestrator`: it **persists all `Finding` rows into RDS first**, and *then* calls `POST http://reviewer:8003/post-review` inside `try / except httpx.HTTPError` (printing `[WARN]` and returning `202 {"status": "accepted"}`).
  * **Good Design Side:** Because Postgres writes happen before calling `reviewer`, **none** of the expensive 4-agent LLM findings are lost if `reviewer` crashes mid-rollout!
  * **Trade-Off / Gap:** Catching the error and returning `202` makes Celery think `analyze_pr` succeeded—so nothing gets posted to GitHub and `pull_requests.status` stays `"pending"`.
  * **Cleanest Production Upgrade:** Instead of synchronous HTTP from `orchestrator` $\rightarrow$ `reviewer`, have `orchestrator` enqueue a lightweight `publish_review` Celery task onto a `"publish"` queue! Then `reviewer` retries independently with backoff without ever re-running expensive OpenAI calls!
* **Lines to Tell the Interviewer:**
  > *"Because `orchestrator` saves findings to PostgreSQL first, paid LLM work isn't lost if `reviewer` blips—but logging `[WARN]` and returning `202` currently leaves the PR unposted and stuck in `pending`. At scale, having `orchestrator` push a lightweight `publish_review` Celery task onto a separate queue lets `reviewer` retry safely without re-running OpenAI."*

### Q133. Why does `aws_security_group.rds` allow `egress` to `0.0.0.0/0` while `ingress` is strictly locked to `10.0.0.0/16`?
* **Detailed Explanation:** Inspecting [`infra/terraform/main.tf`](../infra/terraform/main.tf#L159-L176) highlights an important AWS networking nuance:
  * **Inbound (`ingress`):** Strictly allows TCP port `5432` **only** from VPC CIDR `10.0.0.0/16` (and `publicly_accessible = false`), so zero external internet traffic can initiate a connection to RDS.
  * **Outbound (`egress { cidr_blocks = ["0.0.0.0/0"] }`):** Included as standard Terraform boilerplate because AWS deletes the default outbound rule whenever you define an explicit `aws_security_group` resource.
  * **Does RDS actually talk to the public internet?** **No**, for two reasons: (1) AWS Security Groups are **stateful**—SQL query responses automatically flow back over established connections from Pods without needing any `egress` rule at all, and (2) with `publicly_accessible = false` and no NAT Gateway, RDS doesn't even have a public internet route! (Unlike RDS, EKS **worker Pods** genuinely need outbound `0.0.0.0/0` to call OpenAI and GitHub.) For SOC2 compliance, RDS `egress` can be deleted or narrowed to `10.0.0.0/16`.
* **Lines to Tell the Interviewer:**
  > *"Inbound traffic to RDS (`5432`) is strictly locked to our `10.0.0.0/16` VPC with `publicly_accessible = false`. That `0.0.0.0/0` egress block is standard Terraform boilerplate restoring AWS's default SG outbound rule—and because AWS Security Groups are stateful and RDS has no public IP or NAT route, RDS can't initiate outbound internet calls anyway (and for strict SOC2 audits we can restrict RDS egress to `10.0.0.0/16`)."*

### Q134. Does Redis ever store the PR's actual code diff, and why did you separate `findings` and `patterns` into two PostgreSQL tables instead of one?
* **Detailed Explanation:** Both questions come down to keeping data sizes tiny and queries fast:
  1. **Does Redis hold the git diff? No!** GitHub webhook JSON carries metadata only (repo, PR #, `head_sha`, `installation_id`). `webhook` pushes just 5 tiny arguments (~500 bytes) into Redis, keeping `0.5 GB` `cache.t3.micro` ultra-fast; `orchestrator` downloads the real unified diff directly from GitHub (`fetch_diff`) only when a worker starts executing.
  2. **Why `findings` AND `patterns` as separate tables?**
     * **`findings` (Raw Per-PR Audit Log):** Ties each bug comment to one PR (`pr_id` FK), exact `file`, `line`, `agent`, and `code_snippet` (joined later by `scripts/evaluate.py` for RAGAS scoring).
     * **`patterns` (Aggregated Cross-PR Team Memory):** Strips away PR/line specifics—holding only `(repo_full_name, pattern_text)` (`uq_repo_pattern`) + `frequency` promoted exclusively from `"warning"`/`"error"` findings when PRs merge. Keeping it separate lets `orchestrator` fetch `TOP 10` habits in microseconds instead of scanning years of raw findings with slow `GROUP BY` queries.
* **Lines to Tell the Interviewer:**
  > *"Redis never stores git diffs—only 5 tiny IDs (~500 bytes), while `orchestrator` pulls the diff directly from GitHub at execution time. And we split `findings` (detailed per-PR audit rows linked by `pr_id` for RAGAS and comments) from `patterns` (deduplicated `(repo, pattern_text)` counters promoted on merge) so every new PR fetches top-10 team habits with one fast indexed lookup."*

### Q135. If `hpa.yaml` scales Pods up (`2 -> 6`), do EC2 worker nodes scale automatically too—and how do GitHub YAML files actually execute on EKS?
* **Detailed Explanation:** Two common EKS misconceptions cleared up cleanly:
  1. **HPA vs EC2 Node Scaling are Two Independent Layers:** [`hpa.yaml`](../infra/k8s/hpa.yaml) only adds *Pod* replicas (`orchestrator` `2` $\rightarrow$ `6`) onto spare capacity inside your existing 3 `t3.small` EC2 nodes. Terraform's Auto Scaling Group sets `min_size = 2, desired_size = 3, max_size = 5` at provision time, **but EKS never calls Terraform!** If all 3 EC2 nodes fill up, extra Pods wait in `Pending` unless you install **Cluster Autoscaler** or **Karpenter** inside EKS to talk directly to AWS ASG/EC2 APIs.
  2. **How `infra/k8s/*.yaml` actually reaches EKS:** GitHub is passive storage—EKS doesn't pull YAML from Git automatically. Deployment happens in two phases: initial one-time CLI bootstrap (`aws eks update-kubeconfig` $\rightarrow$ apply `configmap.yaml`, `secret.yaml`, `migration-job.yaml`, Deployments, `ingress.yaml`, `hpa.yaml` in order), followed by continuous GitHub Actions CI/CD pushing images and running `kubectl set image` (`evaluate.yml` applies `evaluate-job.yaml` via `sed` weekly).
* **Lines to Tell the Interviewer:**
  > *"HPA scales Pods inside existing node headroom, whereas scaling physical EC2 machines requires Cluster Autoscaler or Karpenter—Kubernetes never invokes Terraform itself. Similarly, EKS never pulls YAML from GitHub automatically: we bootstrap manifests in dependency order initially via `kubectl apply`, and GitHub Actions pushes new images + runs `kubectl set image` rolling updates afterward."*

### Q136. SaaS tools like CodeRabbit and Copilot Code Review exist, and why not just send the PR diff to Claude in one prompt? How does your project differentiate?
* **Detailed Explanation:** A frontier LLM alone (or black-box SaaS tool) solves text generation—**not** distributed reliability or enterprise data boundaries:
  1. **Why not one raw Claude/GPT prompt?** One mega-prompt suffers attention decay across large diffs, lacks cross-PR team memory (`learner` + `patterns`), blows through GitHub's strict 10-second webhook timeout synchronously, has zero commit deduplication (`head_sha`), lacks `HTTP 422` line-hunk fallback, and provides zero scientific hallucination tracking.
  2. **Why this platform stands out vs SaaS (`CodeRabbit` / Copilot):**
     * **100% Self-Hosted AWS VPC Control:** Regulated healthcare/fintech teams won't ship proprietary code to third-party SaaS clouds or pay per seat—here everything deploys via Terraform into your own VPC (`EKS`, `RDS`, `ElastiCache`), and swapping `gpt-4o-mini` in `graph.py` for private **AWS Bedrock** takes one client swap.
     * **Measurable AI Quality Gates:** Built-in **Langfuse** per-agent tracing + **Prometheus `/metrics`** + **RAGAS** CI threshold (`faithfulness >= 0.7`) replace black-box prompting with engineering observability.
* **Lines to Tell the Interviewer:**
  > *"Calling a frontier model once in a monolith doesn't give you HMAC edge security, 10s webhook timeout survival, commit-SHA idempotency, `HTTP 422` line fallback, or team memory across merges. Compared to SaaS tools like CodeRabbit, our architecture gives teams 100% self-hosted VPC privacy via Terraform—easily swappable to AWS Bedrock—plus full Langfuse tracing, Prometheus metrics, and an automated RAGAS quality gate."*

---

## 19. System Design & Scaling Scenarios

### Q137. System Design: Do back-of-the-envelope capacity math if this platform scaled to **10,000 PRs/day**.
* **Detailed Explanation:** Show interviewers calm, grounded engineering math rather than hand-wavy guesses:
  1. **Average & Peak QPS:** $10{,}000 / 86{,}400\text{s} \approx 0.12\text{ PRs/sec}$ average. Assuming busy 20x pre-merge bursts before standups/releases, peak intake is **2–3 webhooks/sec** (~180 PRs/min)—trivially handled by 2 async FastAPI `gateway`/`webhook` Pods (`< 50ms` intake).
  2. **Redis RAM Sizing:** Because Redis holds only ~500-byte JSON job envelopes (**never diffs**), even a huge **5,000-PR backlog** during an OpenAI outage consumes only $5{,}000 \times 500\text{ B} \approx \mathbf{2.5\text{ MB}}$ out of our `500 MB` (`cache.t3.micro`) node!
  3. **PostgreSQL Disk Growth:** At ~10 findings/PR (~1 KB/finding = ~10 KB/PR), $10{,}000 \times 10\text{ KB} = \mathbf{100\text{ MB/day}}$ (~3 GB/month). Our starter 20 GB RDS disk lasts ~6 months before needing storage autoscaling + archiving findings older than 90 days to **S3** (`ai-code-reviewer-reports`).
  4. **Worker Concurrency Math:** At ~30s per review, 1 worker thread completes 2 reviews/min. Draining peak 180 PRs/min in real time needs ~90 concurrent worker slots—feasible across modest nodes using Celery `-P threads` / async HTTP since workers spend 95% of time waiting on OpenAI/GitHub network sockets!
* **Lines to Tell the Interviewer:**
  > *"At 10,000 PRs a day (~0.12 avg/sec, ~2–3/sec peak bursts), 2 FastAPI `gateway`/`webhook` Pods absorb HTTP traffic easily. Because Redis stores only ~500-byte metadata IDs, even 5,000 queued PRs take ~2.5 MB on our 500 MB Redis node. Postgres grows ~100 MB/day (~3 GB/month), so archiving older findings to S3 keeps our 20 GB RDS fast—and 90 threaded worker slots drain peak bursts smoothly because they're I/O-bound."*

### Q138. System Design: How would you handle the **"Noisy Neighbor"** problem if one massive monorepo opens 500 Dependabot PRs in 1 minute on a shared platform?
* **Detailed Explanation:** Right now, all organizations push into a single shared FIFO Redis list (`"webhook"`). If Org A runs a script or Dependabot upgrade creating **500 PRs at once**, Org B's urgent 5-line production hotfix PR waits behind 500 massive jobs!
  * **Fix 1 — Per-Tenant Rate Limiting (`installation_id`):** Track active/hourly reviews per `installation_id` in Redis (token bucket / sliding window). Cap bursts (e.g., max 10 concurrent in-flight PRs per repo/org) so one customer can't monopolize workers.
  * **Fix 2 — Fast-Lane vs Heavy-Diff Queues:** Route small diffs (`< 300` changed lines) into `webhook-fast` (`webhook-worker-fast` dedicated pods) and huge refactors into `webhook-heavy` so small PRs always finish quickly.
  * **Fix 3 — Fair-Share Queue Partitioning:** Poll round-robin across active `installation_id` buckets (weighted fair queuing) so every customer gets worker turns fairly.
* **Lines to Tell the Interviewer:**
  > *"With one global FIFO list, 500 automated PRs from one noisy monorepo would starve urgent bugfixes from every other team. To fix that, I'd add per-`installation_id` concurrency caps in Redis, split fast small-diff vs heavy-PR queues (`webhook-fast` vs `webhook-heavy`), and schedule jobs round-robin per tenant so every org gets fair worker slots."*

### Q139. System Design: What happens if someone opens a PR with a **50,000-line `package-lock.json`** or huge generated refactor, and how would you redesign diff handling?
* **Detailed Explanation:** Currently `orchestrator` sends `fetch_diff` directly into `gpt-4o-mini`. A 50,000-line lockfile blows past LLM context window limits (`400 Bad Request` / `context_length_exceeded`) or burns massive OpenAI tokens reviewing machine-generated JSON!
  * **Step 1 — Deterministic Pre-Filtering:** Parse unified diff headers (`diff --git a/... b/...`) in Python and immediately skip lockfiles (`package-lock.json`, `poetry.lock`, `yarn.lock`), minified bundles, `dist/` outputs, and binary blobs before calling any LLM.
  * **Step 2 — File-Level Chunking + Token Budget:** If valid source code still exceeds e.g. 15,000 tokens, chunk logically by **file or module** rather than blindly slicing mid-function, analyze up to a configurable per-PR cost/file budget, run `merge_node`, rank findings by severity (`error` > `warning` > `info`), and cap inline comments (e.g., top 15–20) so GitHub PR threads stay clean and readable.
* **Lines to Tell the Interviewer:**
  > *"Passing a 50,000-line `package-lock.json` straight to GPT overflows context limits and wastes tokens. I'd add deterministic filtering in `orchestrator` to skip lockfiles/binaries first, chunk large valid diffs cleanly by file within a per-PR token budget, and rank/cap final comments by severity so PRs stay actionable."*

### Q140. System Design: Put together your complete blueprint to guarantee **"Zero Lost PR Reviews"** end-to-end under crashes, outages, and retries.
* **Detailed Explanation:** Guaranteeing no PR is silently dropped combines reliability controls at all 4 layers:
  1. **Database Intake Safety:** Add `UNIQUE (repo_full_name, pr_number, head_sha)` + `ON CONFLICT DO NOTHING` in PostgreSQL to eliminate simultaneous webhook races cleanly.
  2. **Transactional Outbox / Sweeper:** Pair Postgres commit + Redis dispatch with an `outbox` table (or 5-minute Kubernetes `CronJob` sweeper querying `WHERE status = 'pending' AND created_at < NOW() - INTERVAL '5 minutes'`) so a Redis blip right after `commit()` self-heals automatically.
  3. **Broker + Worker Durability:** Set Redis `maxmemory-policy = noeviction` (fail loudly before OOM rather than silently evicting queued PR tasks!), enable Celery `task_acks_late = True`, `reject_on_worker_lost = True`, `worker_prefetch_multiplier = 1`, and split `orchestrator` $\rightarrow$ `reviewer` across a `"publish"` queue so GitHub glitches never re-trigger expensive LLM calls.
  4. **DLQ + Developer Transparency:** After 5 exponential-backoff retries fail, route the task to a Dead Letter Queue (DLQ) and update the PR check status cleanly so developers know why a review timed out instead of staring at silence.
* **Lines to Tell the Interviewer:**
  > *"Guaranteeing zero lost reviews takes four coordinated layers: a DB `UNIQUE` constraint for race-proof dedup, a Transactional Outbox or stale-`pending` CronJob sweeper for DB/Redis split-brain, Redis `noeviction` + Celery `task_acks_late` + a decoupled `publish` queue for worker crashes, and a Dead Letter Queue that notifies the developer if all 5 backoff retries fail."*

### Q141. System Design: Right now agents only see the raw PR diff—how would you upgrade this to **Full-Repo Context (Code Graph / RAG)** + deterministic scanners?
* **Detailed Explanation:** Diff-only review has a real architectural blind spot: if `billing.py` renames `charge_user(amount)` $\rightarrow$ `charge_user(amount, currency)`, the raw git diff won't show `checkout.py` or `refunds.py` calling `charge_user(amount)`!
  1. **Ephemeral Clone & AST Call-Graph Indexing:** On repo sync, run Tree-sitter AST parsing inside an **isolated sandbox worker** (never mounting `app-secrets`!) to extract symbol definitions, imports, and caller cross-references.
  2. **Hybrid RAG via `pgvector`:** Store function/class embeddings per repo commit right inside **`pgvector`** on RDS (reusing Postgres instead of adding another managed vector DB initially!). When a PR touches `charge_user`, `orchestrator` retrieves its top callers and injects them alongside the diff.
  3. **Deterministic Static Scanners First:** Run fast, zero-hallucination engines like **Semgrep** (OWASP AST rules), **Gitleaks** (regex/entropy secret scanning), and **Ruff** first—passing confirmed hits to LangGraph to explain impact rather than relying purely on LLM guesses.
* **Lines to Tell the Interviewer:**
  > *"Diff-only review misses cross-file breaking changes—like changing a function signature without seeing callers in other modules. Next steps are indexing repo AST signatures and callers into `pgvector` right inside Postgres so `orchestrator` retrieves affected callers cleanly, plus running deterministic scanners like Semgrep and Gitleaks before LLM reasoning to slash false positives."*

### Q142. System Design: How would you evolve the **Developer UX** (progress feedback, one-click fixes, and two-way conversational learning)?
* **Detailed Explanation:** Turning a working backend into a joyful developer tool takes three focused GitHub API integrations:
  1. **Instant Progress via GitHub Checks API:** Currently developers wait 15–45 seconds seeing nothing until review comments appear. Immediately when `webhook` accepts a PR, post `status: "in_progress"` to `POST /repos/{owner}/{repo}/check-runs` (*"AI Review analyzing diff..."*), updating to `"completed"` (`success` / `neutral`) when `reviewer` finishes.
  2. **One-Click Code Fix Suggestions:** Have `orchestrator` return `suggested_code` (`start_line`..`line`) for concrete bugs and have `reviewer` render GitHub ```` ```suggestion ... ``` ```` markdown blocks so devs click **Commit suggestion** right inside GitHub.
  3. **Interactive Replies & Rejection Learning:** Subscribe to `pull_request_review_comment` webhooks so developers can ask `@ai-reviewer explain why` or reply *"Intentional—ignore this rule"*, decreasing `Pattern.frequency` or marking suppressed rules in `learner` instead of only learning passively when PRs merge!
* **Lines to Tell the Interviewer:**
  > *"To elevate developer UX beyond static comments, I'd integrate GitHub's Checks API so PRs immediately show an 'AI Review running...' status spinner, emit GitHub `suggestion` code blocks for one-click fixes, and listen to `pull_request_review_comment` webhooks so devs can ask follow-up questions or dismiss noisy patterns directly back into `learner`."*
