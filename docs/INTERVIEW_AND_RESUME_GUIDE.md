# AI Code Reviewer: Resume & Interview Master Guide

If this is your **first time giving a technical interview**, don't worry—you do **not** need to memorize robotic definitions. Interviewers mainly want to see two things:
1. You understand **why** your system is designed the way it is.
2. You are **honest** about what your code does today versus what you would upgrade for massive scale.

This guide is split into two parts:
1. **Part 1: Resume Blueprint** — Accurate, honest, role-tailored bullet points (with zero made-up stats).
2. **Part 2: First-Timer Interview Speaking Guide** — Simple conversational scripts, honest answers to tricky questions, and short real-world stories.

*(Need a deeper refresher on any piece before your interview? Check [SYSTEM_COMPONENTS.md](./SYSTEM_COMPONENTS.md).)*

---

# Part 1: Resume Blueprint

### Project Title Options (Pick the one matching the job)
* **Backend / Distributed Systems:** *Event-Driven AI Code Review Platform (FastAPI, Celery, Redis & PostgreSQL)*
* **Cloud / DevOps / SRE:** *Cloud-Native AI Code Review Infrastructure (AWS EKS, Terraform, Kubernetes & ALB)*
* **AI / LLM Engineering:** *Autonomous Multi-Agent AI Code Reviewer (LangGraph, GPT-4o-mini, RAGAS & Langfuse)*

---

### Project Summary Box (For Resume Top / Portfolio / LinkedIn)
> Designed and built an event-driven AI Code Review platform that automatically reviews GitHub Pull Requests using a 4-agent **LangGraph** workflow (`Static Analysis`, `Security`, `Style`, and `Architecture` powered by `gpt-4o-mini`). Engineered 5 **FastAPI** microservices, asynchronous **Celery/Redis** worker queues, **AWS RDS PostgreSQL 15**, Kubernetes manifests on **AWS EKS v1.32**, and automated **Terraform** infrastructure—keeping GitHub webhook intake fast (`< 200ms`) while running multi-agent AI reviews asynchronously in the background.

---

### Role-Tailored Resume Bullet Points

#### Profile A: Backend & Distributed Systems Focus
* Built an event-driven microservices backend in **Python** and **FastAPI** across 5 services and 2 **Celery** workers to automate GitHub Pull Request code reviews.
* Decoupled fast webhook intake (`POST /events`, `202 Accepted`) from 15–45s LLM execution using **Redis** queues (`webhook`, `learning`), safely beating GitHub's strict 10-second webhook timeout.
* Implemented asynchronous PostgreSQL persistence with **SQLAlchemy 2.0** and **`asyncpg`** (`expire_on_commit=False`), commit-SHA deduplication (`head_sha`), and versioned schema migrations via **Alembic**.
* Secured public ingress with cryptographic **HMAC-SHA256** signature validation using constant-time comparison (`hmac.compare_digest`) and **GitHub App** RS256 JWT authentication.

#### Profile B: Cloud, DevOps & SRE Focus
* Automated AWS infrastructure provisioning with **Terraform (`~> 5.0`)**, deploying a 2-AZ **VPC**, **EKS v1.32** cluster (`3x t3.small` Free Plan-eligible node group), **RDS PostgreSQL 15**, **ElastiCache Redis 7.0**, account-scoped **S3**, and 6 **ECR** repositories.
* Cut staging AWS networking overhead by ~\$70/month (`enable_nat_gateway = false`) and prevented duplicate load balancer billing by consolidating public traffic onto a single **AWS ALB Ingress** (`target-type: ip`) instead of per-service `LoadBalancer` resources.
* Deployed declarative Kubernetes manifests with **ConfigMaps/Secrets**, **ClusterIP** service discovery, **Liveness/Readiness probes** (HTTP `/health` and `celery inspect ping`), and a standalone **`db-migrate` Job** to avoid multi-replica migration lock contention.
* Configured **Horizontal Pod Autoscaling (HPA)** for the AI `orchestrator` (2–6 pods at 70% CPU utilization) and exposed **Prometheus** `/metrics` endpoints across all FastAPI services.

#### Profile C: AI & LLM Systems Focus
* Engineered a parallel 4-agent **LangGraph** review pipeline (`Static Analysis`, `Security`, `Style`, `Architecture` on **`gpt-4o-mini`**) using `Send` fan-out, an `operator.add` state reducer, and a `merge_node` deduplicator to avoid attention decay and state overwrites.
* Built a post-merge feedback loop (`learner` + `learner-worker`) that extracts `warning`/`error` findings into PostgreSQL via atomic upserts (`ON CONFLICT DO UPDATE`) and injects the top 10 recurring repo patterns into future Style Agent prompts.
* Hardened LLM output parsing with regex markdown-fence stripping (`parse_json_response`) and automated PR review resilience (`HTTP 422` fallback from inline diff comments to summary reviews in `reviewer`).
* Integrated **Langfuse** OpenAI tracing for token/latency visibility and built a **RAGAS** Kubernetes batch evaluation job enforcing a `faithfulness >= 0.7` quality gate.

---

### How Requests Actually Flow (Quick Cheat Sheet)

> **Key Rule:** Redis **never** stores GitHub's code changes (the Git diff)! GitHub webhooks only send metadata (repo, PR number, commit SHA), Redis holds only tiny IDs (~500 bytes), and **`orchestrator`** downloads the actual code diff directly from the GitHub API (`fetch_diff`).

Keep these two journeys in your head—together they explain the entire system:

```text
JOURNEY A: NEW OR UPDATED PR (opened / reopened / synchronize)
───────────────────────────────────────────────────────────────────────────────────────────
1. Intake (under ~50ms — while GitHub waits):
   [GitHub Webhook (metadata only)] ──▶ [AWS ALB :80] ──▶ [gateway :8000] (POST /webhook/github, HMAC)
                                                                │
                                                                ▼ (POST /events)
                                                         [webhook :8001]
                                                           ├─ Checks RDS for duplicate (repo, pr_number, head_sha)
                                                           ├─ Saves PR row (status = "pending") -> gets UUID pr_id
                                                           └─ Pushes ONLY 5 tiny IDs to Redis list "webhook":
                                                              [pr_id, pr_number, repo_full_name, head_sha, installation_id]
                                                                │
                                                                ▼ (webhook: 202 Accepted; gateway: 200 OK)

2. Background Processing (async — GitHub is NOT waiting):
   [webhook-worker] ──(BRPOP "webhook")──▶ POST http://orchestrator:8002/analyze
                                                 │
                                          [orchestrator :8002]
                                            ├─ 1. Calls GitHub API (fetch_diff) -> downloads ACTUAL code diff!
                                            ├─ 2. Reads top 10 learned "patterns" from PostgreSQL
                                            ├─ 3. Runs 4 parallel agents (gpt-4o-mini) + merge_node
                                            └─ 4. Saves raw "findings" to PostgreSQL ──▶ POST reviewer:8003/post-review
                                                                                            │
                                                                                     [reviewer :8003]
                                                                                       ├─ Posts PR review on GitHub
                                                                                       └─ Marks status = "reviewed"

═══════════════════════════════════════════════════════════════════════════════════════════
JOURNEY B: MERGED PR LEARNING LOOP (action == "closed" and merged == True)
───────────────────────────────────────────────────────────────────────────────────────────
[webhook :8001] ──(LPUSH [repo_full_name, pr_id] to "learning")──▶ [Redis]
                                                                       │
                                                       (BRPOP -Q learning)
                                                                       ▼
[PostgreSQL] ◀──(Reads warning/error "findings"; upserts "patterns" +1)── [learner :8004] ◀──(POST /learn)── [learner-worker]
```

---

# Part 2: First-Timer Interview Speaking Guide

When the interviewer asks: **"Tell me about this AI Code Reviewer project"**, follow these 7 calm, simple steps. **Don't rush**—speaking clearly in plain English beats throwing out buzzwords.

```mermaid
flowchart LR
    S1["1. Simple 30s Intro"] --> S2["2. The Core Problem (10s vs 45s)"]
    S2 --> S3["3. Walk Through the Flow"]
    S3 --> S4["4. Key Design Choices"]
    S4 --> S5["5. Follow-up Q&A"]
    S5 --> S6["6. Real Debugging Stories"]
```

> **First-Timer Tip:** After Stage 3 (walking through the flow), pause for 2 seconds and ask: *"Would you like me to zoom into the multi-agent AI workflow, the backend queueing with Redis/Celery, or the Kubernetes and Terraform infrastructure?"* Interviewers **love** when you let them steer the conversation!

---

### Stage 1: The 30-Second Intro (Speak Naturally)

> *"Sure! I built an automated AI Code Reviewer for GitHub Pull Requests. Whenever a developer opens or updates a PR, my platform checks that the webhook genuinely came from GitHub, downloads the code diff, runs 4 specialized AI agents in parallel—checking static analysis, security, style, and architecture—and posts review comments right onto the PR lines.*
>
> *The main engineering focus wasn't just calling OpenAI—it was building reliable backend and cloud infrastructure around it using FastAPI, Celery, Redis, PostgreSQL, Kubernetes on AWS EKS, and Terraform."*

---

### Stage 2: The Core Problem (Why It's Built This Way)

> *"The biggest constraint driving the design was a **timing mismatch**.*
> *GitHub expects webhooks to reply in **under 10 seconds**, otherwise it marks the delivery failed. Meanwhile, running 4 AI agents over a code diff takes **15 to 45 seconds**.*
>
> *If you try to run AI inside the webhook endpoint directly, requests time out and concurrent pushes crash your server. So I split intake from execution using a Redis queue and Celery workers."*

---

### Stage 3: Simple End-to-End Walkthrough

Explain it like telling a short story in 5 steps:

1. **Front Door (`gateway :8000`):** *"GitHub sends an HTTPS request to our AWS Application Load Balancer, which routes directly to our Gateway pods. Gateway reads the raw bytes and checks the HMAC-SHA256 signature with `hmac.compare_digest`. Bad signatures get blocked with `401` right away."*
2. **Fast Intake (`webhook :8001`):** *"Gateway forwards valid events to Webhook. Webhook filters for PR events, checks PostgreSQL so we don't re-review the same commit twice, saves a `pending` row in RDS, drops an `analyze_pr` job onto Redis, and replies `202 Accepted` in milliseconds."*
3. **Background Workers (`webhook-worker`):** *"Separate Celery worker pods pull jobs off the `webhook` Redis queue and call Orchestrator in the background."*
4. **4-Agent AI Brain (`orchestrator :8002`):** *"Orchestrator grabs the PR diff from GitHub and reads past team patterns from PostgreSQL. Instead of one big prompt, LangGraph fans out to 4 parallel agents—Static Analysis, Security, Style, and Architecture—on `gpt-4o-mini`, merges and deduplicates the findings, and saves them to PostgreSQL."*
5. **Publishing & Learning (`reviewer :8003` & `learner :8004`):** *"Reviewer authenticates as a GitHub App, posts the review comments onto the PR, and marks the PR `reviewed`. Later, if that PR gets merged, a second `learning` queue triggers Learner to save recurring warnings into PostgreSQL so the Style agent gets smarter over time."*

---

### Stage 4: Five "Why Did You Do It That Way?" Answers

#### 1. Why split Gateway, Webhook, and Worker into separate services?
> *"It comes down to **separation of concerns, blast-radius isolation, and independent scaling**:*
> *1. **[`gateway`](../services/gateway/main.py) (`:8000`):** Handles only perimeter cryptography (`HMAC-SHA256`) with zero database or Redis drivers, keeping the public edge tiny and fast.*
> *2. **[`webhook`](../services/webhook/main.py) (`:8001`):** Handles event filtering, PostgreSQL commit deduplication (`head_sha`), and pushing tasks to Redis so GitHub gets `202 Accepted` in milliseconds.*
> *3. **`webhook-worker`:** Handles slow, variable-length AI orchestration (`30–45s`) in the background.*
> *If OpenAI slows down or throws `429` rate limits, `gateway` and `webhook` stay 100% responsive and keep buffering webhooks safely in Redis without dropping a single PR event—and we can scale workers up independently without scaling the web intake layer."*

#### 2. Why 4 LangGraph agents instead of one big prompt?
> *"When you stuff security checks, static code quality, architecture rules, and formatting guidelines into a single giant prompt, LLMs suffer from **attention decay** ('lost in the middle')—on diffs over a few hundred lines, the model produces vague comments like 'consider cleaning this up' while missing subtle bugs or SQL injections.*
> *In [`services/orchestrator/graph.py`](../services/orchestrator/graph.py), splitting into 4 specialized prompts (`static_analysis`, `security`, `style`, `architecture`) gives each agent one narrow job, enforces clean JSON output, and lets LangGraph fan out via `Send(...)` so all 4 run **in parallel** rather than sequentially ($4 \times 10\text{s}$ back-to-back vs ~15s together)."*

#### 3. Why run database migrations as a Kubernetes `Job` instead of during app startup?
> *"Every API microservice runs `replicas: 2` (and `orchestrator` scales up to `6`). If you put `alembic upgrade head` inside the container's startup `CMD`, then during a rolling deployment multiple Pods boot at the exact same millisecond and run `CREATE TABLE` / `ALTER TABLE` concurrently on PostgreSQL.*
> *PostgreSQL locks schema metadata during DDL changes, causing race conditions, `alembic_version` conflicts, and Pods entering `CrashLoopBackOff`. Extracting migrations into a standalone Kubernetes `Job` ([`migration-job.yaml`](../infra/k8s/migration-job.yaml), `restartPolicy: Never`) guarantees schema updates run **once deterministically** before application Pods start."*

#### 4. Why use both Redis and PostgreSQL (instead of just Postgres, just Redis, or Kafka)?
> *"They have two completely different jobs: **Redis** is my fast, temporary to-do list in RAM (`< 1ms`), while **PostgreSQL** is my permanent system of record on SSD disk:*
> *1. **Why not Postgres alone as the queue?** Postgres has no push notification to Celery workers—workers would have to constantly poll and lock rows (`SELECT ... FOR UPDATE`), creating dead-row MVCC table bloat and stealing I/O from our `db.t3.micro` database during live PR traffic. Redis `BRPOP` wakes up one waiting worker quietly in `< 1ms` from RAM with zero row locks.*
> *2. **Why not Redis alone?** Our `cache.t3.micro` only gives `0.5 GB` RAM with no relational foreign keys (`findings.pr_id -> pull_requests.id`), SQL joins (`evaluate.py`), or `ON CONFLICT DO UPDATE` upserts (`learner`).*
> *3. **Why Redis over Kafka?** Kafka shines for multi-consumer event streaming at hundreds of thousands of events/sec with long log retention—for PR webhook queues, Kafka adds ZooKeeper/KRaft broker complexity and high AWS cost with zero benefit."*

#### 5. Why use AWS ALB alone instead of stacking ALB + NGINX Ingress?
> *"On AWS EKS, the **AWS Load Balancer Controller** ([`ingress.yaml`](../infra/k8s/ingress.yaml)) provisions a managed Layer-7 ALB with `target-type: ip` that routes straight from the AWS ALB to our `gateway` Pod VPC IPs.*
> *Adding an NGINX Ingress controller inside EKS would create two extra hops (`ALB -> NGINX Pod -> Gateway Pod`), burn scarce CPU/RAM on our 3 `t3.small` nodes (2 GiB RAM each), and obscure direct ALB target-group health checks—all when we don't need custom NGINX Lua rewrites or multi-cloud portability."*

---

### Stage 5: Honest, Clear Q&A for Technical Follow-Ups

*(These answers are carefully written to stay **100% honest** to what is in your codebase while showing you also know how to scale it for heavy production.)*

#### Q1: "How do you prevent reviewing the same commit twice (Idempotency)?"
> *"GitHub webhooks are 'at-least-once'—if a network hiccup occurs, GitHub can deliver the same PR webhook twice. Right now in [`services/webhook/main.py`](../services/webhook/main.py#L88-L97), before inserting a `PullRequest` or pushing a Celery job, we query PostgreSQL matching `(repo_full_name, pr_number, head_sha)`. If a row already exists for that exact commit hash, we immediately return `{"status": "already_processing"}` without calling Redis or OpenAI.*
> *And if a developer pushes a **new** commit to the same PR (`action == "synchronize"`), `head_sha` changes—so the new commit legitimately gets reviewed!*
> *In high-concurrency production where two duplicate webhooks could arrive at the exact same millisecond before either commits, I'd also add a database `UNIQUE` constraint on `(repo_full_name, pr_number, head_sha)` using `ON CONFLICT DO NOTHING` so PostgreSQL guarantees zero race conditions."*

#### Q2: "What happens if OpenAI rate-limits (`429`) or errors out during a review?"
> *"Right now, we protect the cluster from hanging forever using explicit `httpx` timeouts across every boundary (`10s` from `gateway` to `webhook`, `120s` from `webhook-worker` to `orchestrator`, `60s` to `reviewer`, and `30s` to GitHub), plus catching downstream HTTP errors cleanly so one failing PR doesn't freeze or kill the worker.*
> *For heavy production load where OpenAI `429 RateLimitError` or brief `503` outages happen regularly, the next step is configuring Celery's built-in automatic exponential backoff on `analyze_pr`: `autoretry_for=(httpx.HTTPError, RateLimitError), retry_backoff=True, retry_backoff_max=300, max_retries=5` (with jitter so 50 failed jobs don't retry at the exact same second). If all 5 retries still fail, route the task to a Dead Letter Queue (DLQ) and post a neutral GitHub check explaining the review timed out."*

#### Q3: "Why use `asyncpg` and `expire_on_commit=False` in FastAPI?"
> *"Every HTTP service in our platform (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`) is heavily **I/O-bound**—spending 95% of its time waiting over sockets for PostgreSQL, GitHub, and OpenAI. Using FastAPI on ASGI with `asyncpg` (a C-speed async Postgres driver) lets one single-threaded event loop handle hundreds of concurrent requests without blocking OS threads like synchronous Flask/psycopg2 would.*
> *Setting `expire_on_commit=False` on `async_sessionmaker` prevents a subtle async crash: by default, SQLAlchemy marks every attribute on a model (`pr_record`) as 'expired' right after `await session.commit()`. If the next line reads `pr_record.id`, SQLAlchemy tries to silently fire a hidden synchronous `SELECT` query to reload it—which isn't `await`-able and crashes FastAPI with `sqlalchemy.exc.MissingGreenlet`! Setting `expire_on_commit=False` keeps `pr_record.id` safely readable in RAM."*

#### Q4: "How do you handle a Celery worker pod crashing mid-review?"
> *"Right now, both `worker.py` files use standard Celery defaults paired with a Kubernetes `exec` liveness probe (`celery -A worker inspect ping --timeout=10`) in [`webhook-worker.yaml`](../infra/k8s/webhook-worker.yaml) and [`learner-worker.yaml`](../infra/k8s/learner-worker.yaml) so hung or deadlocked workers get restarted automatically.*
> *However, for long-running 30–45s AI reviews in production, two Celery settings are critical hardening upgrades:*
> *1. **`task_acks_late = True`:** By default, Celery acknowledges (deletes) a task from Redis the instant a worker pulls it—so if an EC2 node dies 15 seconds into an OpenAI call, that PR review is lost. With `task_acks_late = True`, Redis keeps the task in an unacknowledged buffer until `analyze_pr` completes, re-queuing it for another worker if the Pod dies.*
> *2. **`worker_prefetch_multiplier = 1`:** By default, Celery prefetches $4 \times \text{concurrency}$ jobs ahead into local Pod memory. For 40s AI jobs, one worker could hoard 8 PRs while another Pod sits idle. Setting `= 1` ensures fair 1-job-at-a-time distribution."*

#### Q5: "How do Kubernetes deployments update without dropping webhooks?"
> *"Zero-downtime rollouts rely on two Kubernetes mechanisms working together in all our Deployments ([`gateway.yaml`](../infra/k8s/gateway.yaml), [`webhook.yaml`](../infra/k8s/webhook.yaml), etc.):*
> *1. **Rolling Update Strategy (`RollingUpdate`):** When CI runs `kubectl set image`, Kubernetes creates the **new version Pod first** alongside the old Pod (`maxSurge` / `maxUnavailable`) instead of killing all old Pods upfront.*
> *2. **`readinessProbe` (`/health`, `initialDelaySeconds: 5`, `periodSeconds: 10`):** A newly created Pod takes a few seconds to boot Uvicorn and load Python imports. Kubernetes keeps sending 100% of live traffic to the old Pod and sends **zero requests** to the new Pod until `/health` returns `200 OK`—and with `target-type: ip`, the AWS ALB doesn't add the new Pod IP to its target group until it passes health checks. Only then does Kubernetes send `SIGTERM` to terminate the old Pod."*

#### Q6: "What happens if the AI suggests a comment on a line number GitHub won't accept?"
> *"GitHub's Pull Request Reviews API strictly requires every inline comment's `path`, `line`, and `side: "RIGHT"` to fall inside an active hunk of the PR's git diff. Because LLMs count line numbers from raw unified diffs (`@@ +40,5 @@`), they can occasionally be off by 1–2 lines—or a developer might push a newer commit before the review finishes—causing GitHub to reject the whole batch request with **`HTTP 422 Unprocessable Entity`**.*
> *In [`services/reviewer/main.py`](../services/reviewer/main.py#L97-L104), we catch `response.status_code == 422` and immediately retry the **exact same `/pulls/{pr_number}/reviews` endpoint without the `comments` array**, posting the top-level `summary` (`## 🤖 AI Code Review Summary`, which still prints every `file:line` and explanation). That way a single bad line number never causes the developer to lose all the review findings."*

#### Q7: "How does Kubernetes give the Load Balancer Controller permission to create AWS ALBs?"
> *"Pods running inside EKS don't automatically have permission to call AWS APIs like `elasticloadbalancing:CreateLoadBalancer` or `ec2:CreateSecurityGroup`.*
> *In [`infra/terraform/main.tf`](../infra/terraform/main.tf#L273-L317), we define an explicit IAM policy (`aws_iam_policy.lbc`) granting the AWS Load Balancer Controller the exact ELB, EC2 Security Group/Tag, ACM, WAF, and Shield actions it needs.*
> *For our staging setup, we attached that policy to the EKS managed node group's IAM role (`module.eks.eks_managed_node_groups["default"].iam_role_name`) so controller Pods on those nodes inherit permission immediately. In a strict multi-tenant production cluster, I'd upgrade that to **IRSA (IAM Roles for Service Accounts)** via EKS's OIDC provider—annotating only the controller's ServiceAccount so application Pods like `gateway` or `webhook` have zero AWS infrastructure permissions."*

#### Q8: "How did you keep AWS costs down in Terraform?"
> *"We built a real production-shaped AWS stack while keeping staging costs intentionally lean through four deliberate trade-offs:*
> *1. **Skipped NAT Gateways (`enable_nat_gateway = false`):** AWS charges ~\$35/month per NAT Gateway (~\$70/month across 2 AZs) plus per-GB fees. By placing EKS nodes in public subnets with tight Security Groups (`map_public_ip_on_launch = true`), Pods still reach OpenAI/GitHub via the free Internet Gateway while saving ~\$70/month.*
> *2. **Right-sized compute & data tiers:** Used Free Plan-eligible `3x t3.small` EKS nodes (~$46/mo), single-AZ `db.t3.micro` RDS (`multi_az = false`, `skip_final_snapshot = true`), and single-node `cache.t3.micro` Redis.*
> *3. **Prevented 'Two Bills' in Load Balancing:** Commented out the testing `gateway-lb` (`type: LoadBalancer`) Service in [`gateway.yaml`](../infra/k8s/gateway.yaml) so we only pay for **one** AWS ALB from `ingress.yaml`.*
> *4. **Clean teardown (`force_delete = true`):** Added `force_delete = true` on all 6 ECR repos so `terraform destroy` wipes everything cleanly to a \$0 bill when done testing."*

#### Q9: "How do you test if your AI prompts are actually getting better or worse?"
> *"Without automated evaluation, changing a system prompt is pure guesswork—fixing one bug might quietly make another agent start hallucinating fake line numbers. So we built an evaluation pipeline in [`scripts/evaluate.py`](../scripts/evaluate.py) and [`.github/workflows/evaluate.yml`](../.github/workflows/evaluate.yml):*
> *1. It runs every Monday (or on-demand via `workflow_dispatch`) as a one-shot Kubernetes `Job` (`evaluate-job.yaml`).*
> *2. It queries PostgreSQL for the **latest 50 `findings`** joined with `pull_requests`—including the saved `code_snippet` column added in Alembic migration `4acff7d52c5d`.*
> *3. Using **RAGAS**, it grades each comment's **Faithfulness** (is the bug claim actually grounded in the `code_snippet` context, or hallucinated?) and **Answer Relevancy**.*
> *4. It enforces a hard CI quality gate: if `mean faithfulness < 0.7`, the script exits with code `1`, failing the GitHub Actions job so regressions are caught scientifically."*

#### Q10: "If traffic grew 100x tomorrow, what would break first and what would you change?"
> *"At 100x traffic, bottlenecks happen in a predictable order:*
> *1. **First — OpenAI Rate Limits & Token Bill:** Calling 4 agents on every push would hit OpenAI TPM/RPM `429` limits first. Fix: pre-filter diffs (skip lockfiles/binaries/trivial formatting PRs), add exponential-backoff Celery retries + DLQ, and use prompt caching.*
> *2. **Second — Worker Throughput & Redis Safety:** 2 `webhook-worker` Pods wouldn't drain spikes fast enough. Fix: scale workers horizontally (via KEDA on Redis `LLEN webhook` queue depth), enable `task_acks_late = True` + `worker_prefetch_multiplier = 1`, set `maxmemory-policy: noeviction`, and upgrade single-node `cache.t3.micro` to a clustered ElastiCache setup.*
> *3. **Third — Single-AZ RDS & Node Capacity:** `db.t3.micro` connections and 3 `t3.small` nodes would saturate. Fix: add `UNIQUE(repo, pr_number, head_sha)` + connection pooling tuning, upgrade RDS to Multi-AZ (`db.t3.small`+), move EKS nodes to private subnets + NAT Gateways, and install **Karpenter** or **Cluster Autoscaler** (using Spot instances for workers to save ~70% compute cost)."*

#### Q11: "Does Redis store the actual GitHub code changes (the git diff)?"
> *"No—Redis **never** stores the code diff! When a PR opens, GitHub's webhook payload only carries metadata (repo name, PR number, commit SHA `head_sha`, installation ID), not the code changes.*
> *In [`services/webhook/main.py`](../services/webhook/main.py), we save a `"pending"` row in PostgreSQL and push only 5 tiny arguments (`[pr_id, pr_number, repo_full_name, head_sha, installation_id]`) into the `"webhook"` Redis list—roughly **500 bytes** total.*
> *Later, when `webhook-worker` wakes up via `BRPOP` and forwards those 5 IDs to `orchestrator:8002/analyze`, **`orchestrator`** uses `fetch_diff` ([`services/orchestrator/main.py`](../services/orchestrator/main.py#L143-L154)) to download the real unified diff straight from GitHub (`Accept: application/vnd.github.v3.diff`). Keeping multi-megabyte code diffs out of Redis guarantees our `0.5 GB` `cache.t3.micro` queue stays tiny and sub-millisecond fast."*

#### Q12: "Why did you create two separate tables (`findings` and `patterns`) instead of one?"
> *"Even though both store code-review observations, they serve two completely different purposes:*
> *1. **`findings` (Raw per-PR log):** Every row belongs to one specific PR (`pr_id` foreign key), exact `file`, `line`, `code_snippet`, `severity`, and `agent`. Our RAGAS evaluator ([`scripts/evaluate.py`](../scripts/evaluate.py)) also joins `findings` with `pull_requests` to grade whether each review comment hallucinated against its `code_snippet`.*
> *2. **`patterns` (Clean cross-PR team memory):** Has **no** `pr_id`, file path, or line number—just a unique `(repo_full_name, pattern_text)` (`uq_repo_pattern`) and a `frequency` tally. When a PR actually merges, [`learner`](../services/learner/main.py) filters out noisy `"info"` comments and promotes only `"warning"` and `"error"` findings via `ON CONFLICT DO UPDATE SET frequency = frequency + 1`.*
> *Why separate them? On every new PR review, `orchestrator` fetches the top 10 habits (`ORDER BY frequency DESC LIMIT 10`) in a tiny indexed query—instead of running slow `GROUP BY` aggregations across years of raw PR findings."*

#### Q13: "How can `webhook` trigger `learner-worker` when their Docker containers don't share Python files?"
> *"Look at [`services/webhook/Dockerfile`](../services/webhook/Dockerfile) and [`services/learner/Dockerfile`](../services/learner/Dockerfile): each image only copies its own folder (`services/webhook/` vs `services/learner/`), so they share **zero** Python code on disk.*
> *It works cleanly because Celery decouples producers from consumers using **JSON messages in Redis**, not Python module imports:*
> *1. When a PR merges, `webhook/main.py` runs `trigger_learning.apply_async(args=[repo_full_name, str(pr.id)], queue="learning")`. Celery simply pushes a JSON dictionary stamped with `"task": "trigger_learning"` into Redis List `"learning"`.*
> *2. Meanwhile, `learner-worker` ([`infra/k8s/learner-worker.yaml`](../infra/k8s/learner-worker.yaml)) boots with `-Q learning` and loads [`services/learner/worker.py`](../services/learner/worker.py), which registers `@app.task(name="trigger_learning")`.*
> *As long as the **queue name** (`"learning"`), **task string name** (`"trigger_learning"`), and **arguments** match, two completely separate microservices trigger each other effortlessly."*

#### Q14: "Why build all these microservices and 4 agents instead of simply handing the latest code diff to Claude in one call to do everything?"
> *"Great question! Even a frontier model like Claude or GPT-4o on its own is just a text generator—handing it a raw diff doesn't solve the real engineering problems of an automated PR platform:*
> *1. **One giant prompt loses focus:** Asking one model to hunt for SQL injections, unused variables, formatting rules, AND architecture flaws all at once causes attention decay—you get vague comments and missed security bugs. Splitting into 4 focused agents (`static_analysis`, `security`, `style`, `architecture`) running in parallel gives sharper findings and lets Langfuse track per-agent cost and latency.*
> *2. **A single LLM call has zero team memory:** Claude doesn't automatically remember what your repo kept getting wrong last month. Our `learner` + PostgreSQL `patterns` table remembers recurring mistakes from merged PRs and injects your repo's top 10 habits into future reviews.*
> *3. **A raw LLM call won't survive GitHub webhooks:** GitHub times out after 10 seconds, while deep reviews take 15–45 seconds. You still need `gateway` for HMAC security, `webhook` + Redis/Celery to answer in <200ms, PostgreSQL deduplication so duplicate webhooks don't double-bill you, and `reviewer` for GitHub App JWT auth plus `HTTP 422` fallback when line numbers fall outside diff hunks.*
> *4. **No quality gate (and easy to swap models anyway):** Without our RAGAS batch job (`faithfulness >= 0.7`), you'd have no scientific way to tell if prompt edits helped or increased hallucinations. Plus, because LangGraph abstracts the LLM call, we can easily swap `gpt-4o-mini` for Claude on Security/Architecture agents later without changing the platform!"*

#### Q15: "How does `reviewer` attach comments to exact PR lines—does it edit the code file?"
> *"No—it **never** edits your source code or inserts `#` comments into files; your `.py` files stay 100% untouched.*
> *Here is how the exact line-pinning works across two services:*
> *1. `orchestrator` downloads the raw GitHub unified diff (`+++ b/auth.py` and `@@ +40,5 @@` line headers), so each agent returns JSON containing `file`, `line`, `severity`, and `message`.*
> *2. [`services/reviewer/main.py`](../services/reviewer/main.py) calls GitHub's **Pull Request Reviews API** (`POST /repos/{repo}/pulls/{pr_number}/reviews`) with `"event": "COMMENT"`, a top-level `"body": summary` built by `_build_summary()` (shown on the Conversation tab), and a `"comments"` array built by `inline_comments.append(...)`.*
> *3. Each item in `"comments"` sets `"path"`, `"line"`, `"side": "RIGHT"` (meaning the new `+` green side of the diff rather than deleted `LEFT` red lines), and `"body"` (the comment Markdown). GitHub stores those in its own database and renders a UI comment box directly underneath that exact line in the **Files changed** tab—all batched into one clean review instead of spamming one email notification per comment."*

#### Q16: "CodeRabbit, Copilot Code Review, and other SaaS tools already exist—why is your project needed and how does it stand out?"
> *"That's a fair question! I didn't build this to out-market CodeRabbit—I built it both to solve real enterprise constraints that SaaS tools struggle with and to engineer the full production system from scratch:*
> *1. **100% Self-Hosted VPC Control & Privacy (No Per-Seat SaaS Lock-In):** SaaS tools clone or process repositories on third-party clouds and charge per developer seat. Regulated fintech or healthcare teams want code review infrastructure inside their **own AWS VPC** (`EKS`, `RDS`, `ElastiCache`). Because our platform runs via Terraform in our own AWS account, we own the data—and swapping `gpt-4o-mini` in [`services/orchestrator/graph.py`](../services/orchestrator/graph.py) for AWS Bedrock or an internal private LLM takes one code change.*
> *2. **Full Observability & Measurable Quality Gates (`RAGAS` + `Langfuse` + `Prometheus`):** Commercial tools are black boxes—you can't audit prompt changes scientifically. Our platform tracks per-agent token cost and latency in Langfuse, scrapes service health in Prometheus, and enforces an automated **RAGAS** batch gate (`faithfulness >= 0.7`) so prompt updates never silently increase hallucinations.*
> *3. **Custom Team Memory & Modular Upgrades:** Our `learner` + PostgreSQL `patterns` pipeline captures recurring `warning`/`error` findings automatically when PRs merge, and because the agents are modular LangGraph nodes, we can easily plug in deterministic scanners (`Gitleaks`/`Semgrep`) or one-click GitHub `suggestion` fixes tailored to company security rules.*
> *4. **Real Systems Ownership:** Most importantly, it proves I don't just plug into third-party AI tools—I know how to architect HMAC edge security, beat 10s webhook timeouts with Redis/Celery, avoid database migration deadlocks on Kubernetes, and automate cloud infrastructure with Terraform."*

#### Q17: "What makes this a 'distributed architecture,' and what distributed-system challenges did you have to solve?"
> *"A distributed architecture means your application isn't one big monolith sharing memory on one computer—instead, multiple independent processes run across multiple servers and communicate strictly over a network while behaving like one unified system.*
> *In our platform, 5 FastAPI services (`gateway`, `webhook`, `orchestrator`, `reviewer`, `learner`) and 2 Celery workers (`webhook-worker`, `learner-worker`) run in separate Docker containers across 3 `t3.small` EC2 nodes spanning 2 AWS Availability Zones, backed by separate managed servers for RDS PostgreSQL (`5432`) and ElastiCache Redis (`6379`).*
> *Splitting software across machines creates classic distributed-system problems, which we addressed directly:*
> *1. **Ephemeral IPs & Service Discovery:** Pods crash, scale, and get new IPs every deployment—so services talk via permanent Kubernetes `ClusterIP` CoreDNS names (`http://orchestrator:8002`) instead of Pod IPs.*
> *2. **Partial Failures & Timeouts:** Any network hop can stall or fail, so every HTTP boundary enforces explicit `httpx` timeouts (`10s`/`30s`/`60s`/`120s`) and `reviewer` degrades gracefully from inline comments (`422`) to a summary review.*
> *3. **Duplicate Events & Concurrent Races:** Webhooks can be retried over the internet, so `webhook` deduplicates on `head_sha` in Postgres—and schema migrations run inside an isolated `db-migrate` Job instead of racing across multiple Pod startups."*

#### Q18: "If `hpa.yaml` scales Pods up, do your EC2 machines (`min_size=1, max_size=3`) automatically scale too?"
> *"They are **two completely independent scaling layers** in Kubernetes:*
> *1. **Layer 1 — Pod Scaling ([`infra/k8s/hpa.yaml`](../infra/k8s/hpa.yaml)):** Each `t3.small` EC2 node (`2 vCPU / 2 GiB RAM`, ~`1.37 GiB` allocatable) fits ~4–5 microservice Pods (since each requests `200m CPU / 256Mi RAM`, max 11 pods/node). When CPU exceeds 70%, HPA scales `orchestrator` (`2 -> 6` Pods) and the Kubernetes Scheduler packs those new Pods onto free space inside your existing 3 EC2 machines first.*
> *2. **Layer 2 — EC2 Machine Scaling ([`infra/terraform/main.tf`](../infra/terraform/main.tf#L127-L141)):** Terraform sets the AWS Auto Scaling Group bounds (`min_size = 2`, `desired_size = 3`, `max_size = 5`) during provisioning and then stops—**Kubernetes never talks to Terraform!** Right now, if all 3 EC2 nodes fill up, extra Pods wait in `Pending` (`Insufficient cpu/memory`). To automatically scale EC2 machines in production, you install **Cluster Autoscaler** (or **Karpenter**) inside EKS with IAM permissions so Kubernetes watches `Pending` Pods and calls AWS Auto Scaling APIs directly to spin up nodes #4–5—and drains/removes them when idle."*

#### Q19: "How do your Kubernetes YAML files on GitHub actually execute inside AWS EKS?"
> *"GitHub itself is just file storage—AWS EKS never pulls or executes `.yaml` manifests from GitHub automatically. Execution happens in **two phases**:*
> *1. **One-Time Initial Bootstrap (From CLI):** First, we authenticate `kubectl` to the new EKS cluster using `aws eks update-kubeconfig`, then apply our [`infra/k8s/`](../infra/k8s/) manifests in dependency order: `configmap.yaml` and `secret.yaml` first (so env vars exist in `etcd`), then `migration-job.yaml` (creates Postgres tables once), then all 7 API/worker Deployments + Services, `ingress.yaml` (triggers AWS Load Balancer Controller to build the ALB), and `hpa.yaml`—excluding raw `evaluate-job.yaml` because it contains `image: IMAGE_PLACEHOLDER`.*
> *2. **Continuous CI/CD Rollouts ([`.github/workflows/`](../.github/workflows)):** Whenever Python code changes on `main`, GitHub Actions logs into AWS via OIDC, runs `pytest`, pushes a new Docker image tagged `$GITHUB_SHA` to ECR, runs `aws eks update-kubeconfig`, and executes `kubectl set image` (including `extra_deployment` for Celery workers) to trigger zero-downtime rolling updates. Meanwhile, `evaluate.yml` uses `sed` to swap `IMAGE_PLACEHOLDER` and runs the RAGAS job weekly."*

#### Q20: "Why does your RDS Security Group allow `egress` to `0.0.0.0/0` when `ingress` is locked to `10.0.0.0/16`?"
> *"Looking at [`infra/terraform/main.tf`](../infra/terraform/main.tf#L159-L176): `ingress` strictly locks port `5432` to our VPC CIDR (`10.0.0.0/16`), meaning **only** internal EKS Pods and Jobs (`webhook`, `orchestrator`, `reviewer`, `learner`, `db-migrate`, `evaluate`) can open a connection to PostgreSQL—every external IP is dropped by the AWS firewall.*
> *The `egress { cidr_blocks = ["0.0.0.0/0"] }` block is simply standard Terraform boilerplate restoring AWS's default outbound rule (because Terraform clears AWS's default egress unless specified).*
> *In practice, RDS doesn't actually need public `0.0.0.0/0` egress for two reasons: AWS Security Groups are **stateful** (so RDS can always return SQL results to our Pods without any egress rule), and because `publicly_accessible = false` with no NAT Gateway, RDS has no internet route anyway! Unlike RDS, our **EKS worker Pods** genuinely do need `0.0.0.0/0` egress to reach OpenAI, GitHub, and Langfuse. For strict banking/SOC2 audits, you can delete RDS `egress` or restrict it to `10.0.0.0/16`."*

#### Q21: "Why do you need both `webhook.yaml` and `webhook-worker.yaml` (and `learner.yaml` + `learner-worker.yaml`) if they share the same Docker image?"
> *"Even though both use the exact same ECR image (`webhook:latest`) so we don't duplicate builds, ECR repos, or `models.py`, they run **two completely different processes** inside Kubernetes:*
> *1. **Different Entrypoints & Network Roles:** [`webhook.yaml`](../infra/k8s/webhook.yaml) runs the default `CMD` (`uvicorn main:app --port 8001`) behind a `ClusterIP` Service (`http://webhook:8001`) with HTTP `/health` readiness and liveness probes. [`webhook-worker.yaml`](../infra/k8s/webhook-worker.yaml) overrides `command:` to `["celery", "-A", "worker", "worker", "-Q", "webhook"]`, opens **zero HTTP ports** (and has no `Service`), and uses a CLI `exec` liveness probe (`celery inspect ping`).*
> *2. **Independent Scaling & Failure Isolation:** Keeping them as separate Deployments lets us scale background workers (`2 -> 10` Pods) during heavy PR spikes without scaling the fast HTTP intake Pods—and if a Celery worker crashes or gets `OOMKilled` on a huge PR, `webhook` keeps answering GitHub in `< 150ms`! (And because both share one ECR image while being separate K8s Deployments, our CI/CD uses `extra_deployment` so both restart on code pushes.)"*

#### Q22: "Why not put FastAPI and Celery in the same container, or as two containers inside the same Pod?"
> *"Both single-Deployment shortcuts create operational headaches in Kubernetes:*
> *1. **Option A — Two processes inside one container:** Kubernetes only tracks and restarts the container's single primary process (PID 1). Stuffing both Uvicorn and Celery into one container forces you to run a process supervisor (like `supervisord`), tangles `/health` vs `celery inspect ping` probes, and kills your web API whenever a heavy worker process leaks memory.*
> *2. **Option B — Two containers inside one Pod (Sidecar):** In Kubernetes, the **Pod is the unit of scaling** (`replicas` duplicates the entire Pod). Putting FastAPI and Celery in one Pod locks them into 1-to-1 scaling forever—you couldn't run `learner` at `2` replicas while keeping `learner-worker` at `1` replica (our exact setup in [`learner.yaml`](../infra/k8s/learner.yaml) and [`learner-worker.yaml`](../infra/k8s/learner-worker.yaml)), or scale `webhook-worker` up independently when PR reviews queue up. Two Deployments sharing one ECR image gives clean isolation, independent scaling, and simpler debugging."*

#### Q23: "Why does `gateway` read `await request.body()` instead of `request.json()`, and why use `hmac.compare_digest` instead of `==`?"
> *"There are two specific security reasons in [`services/gateway/main.py`](../services/gateway/main.py):*
> *1. **Exact raw bytes (`await request.body()`):** When GitHub signs a webhook, it runs `HMAC-SHA256(secret, exact_http_bytes)` and puts the result in `X-hub-Signature-256`. If FastAPI parses the JSON into a Python dictionary via `request.json()` and re-serializes it with `json.dumps()`, even one extra space, newline, or changed key order produces a **completely different SHA-256 hash**, causing valid GitHub webhooks to fail with `401 Unauthorized`. Also, in FastAPI/ASGI, reading `await request.body()` buffers the stream cleanly in memory so we can both hash the raw bytes AND forward `content=body` intact to `http://webhook:8001/events`.*
> *2. **Constant-time check (`hmac.compare_digest`):** Regular Python `==` exits early as soon as it sees the first mismatched character. In theory, an attacker sending thousands of requests can measure nanosecond/microsecond timing differences to guess the signature character by character (a **timing attack**). `hmac.compare_digest` checks the entire string in constant time regardless of where a mismatch occurs, eliminating that leak."*

#### Q24: "Why use a GitHub App (RS256 JWT) instead of a Personal Access Token (PAT), and why `.replace('\\n', '\n')`?"
> *"In production, a Personal Access Token (PAT) is risky for three reasons: it's tied to one human's personal account (if that engineer leaves the company, the bot breaks), it often grants overly broad permissions across every repo that person owns, and it doesn't rotate automatically every hour.*
> *Instead, a **GitHub App** gives us an official bot identity scoped strictly to the repositories where it's installed:*
> *1. Both [`orchestrator`](../services/orchestrator/main.py) (to download diffs) and [`reviewer`](../services/reviewer/main.py) (to post reviews) load our `GITHUB_APP_ID` and 2048-bit RSA Private Key (`GITHUB_APP_PRIVATE_KEY`).*
> *2. They sign a short **10-minute RS256 JWT** (`iat = now - 60` to tolerate minor clock skew, `exp = now + 600`) using `PyJWT` and call `POST /app/installations/{installation_id}/access_tokens`.*
> *3. GitHub returns an **Installation Access Token** that automatically expires in **1 hour** and works only on that specific GitHub org/repo installation.*
> *And `.replace("\\n", "\n")` is a real-world Kubernetes fix: PEM private keys span 20+ lines (`-----BEGIN RSA PRIVATE KEY----- ...`), and when stored in `.env` files or single-line secrets, newlines often get escaped into literal `\n` characters. Without `.replace("\\n", "\n")`, `PyJWT`/`cryptography` crashes with `ValueError: Could not deserialize key data`."*

#### Q25: "Why does `gateway` forward to `webhook:8001` via HTTP instead of pushing straight to Redis itself?"
> *"Two reasons: **clean perimeter boundaries** and **database-backed deduplication before queuing**.*
> *1. **Zero DB/Redis exposure at the public edge:** `gateway` sits directly behind the public AWS ALB. Keeping `gateway` tiny and stateless—with no `DATABASE_URL`, no SQLAlchemy, and no Redis driver—minimizes its attack surface. Its sole job is cryptography (`HMAC`) and forwarding (`timeout=10.0`).*
> *2. **Filter and deduplicate before touching Redis:** GitHub sends lots of noisy events (`labeled`, `assigned`, `review_requested`) and occasional duplicate retries. `webhook` filters those out, queries PostgreSQL for duplicate `(repo_full_name, pr_number, head_sha)`, saves `"pending"` state, and **only then** pushes a clean job to Redis. If `gateway` pushed directly to Redis without checking Postgres first, noisy events and retries would flood Redis and trigger duplicate OpenAI runs."*

#### Q26: "What happens if one of your 4 LLM agents returns invalid text or markdown-wrapped JSON?"
> *"LLMs love wrapping JSON inside markdown fences like ```` ```json [...] ``` ```` or adding conversational text around it, which normally crashes `json.loads()` with `JSONDecodeError`.*
> *In [`services/orchestrator/graph.py`](../services/orchestrator/graph.py), `parse_json_response` handles this in two layers:*
> *1. **Regex extraction:** Uses `re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)` to strip out markdown code fences cleanly before parsing.*
> *2. **Graceful per-agent isolation:** Wraps `json.loads()` in `try/except` and returns `[]` if an agent still outputs malformed text. Because all 4 agents (`static_analysis`, `security`, `style`, `architecture`) run as separate nodes in LangGraph, one broken JSON output from `style` simply yields `[]` for `style` while the findings from `security`, `static_analysis`, and `architecture` still get merged, saved, and posted to GitHub cleanly."*

#### Q27: "Why use BOTH `operator.add` AND `merge_node`, and why `gpt-4o-mini` + `langfuse.openai.OpenAI`?"
> *"Each solves a different problem in [`services/orchestrator/graph.py`](../services/orchestrator/graph.py):*
> *1. **Why `Annotated[list[dict], operator.add]`?** In LangGraph, when 4 agents fan out in parallel using `Send(...)`, each node returns `{"findings": [...]}`. Without `operator.add`, LangGraph defaults to 'last-write-wins'—so whichever agent finishes 4th would wipe out the findings of the first 3 agents! `operator.add` tells LangGraph to concatenate (`list1 + list2 + list3 + list4`) instead of overwriting.*
> *2. **Why `merge_node` too?** `operator.add` only combines lists—it doesn't remove duplicates if two agents report the exact same issue on the same line. `merge_node` runs once after all 4 agents converge, building a `seen` set on `(file, line, agent, message)` to deduplicate before writing to PostgreSQL.*
> *3. **Why `gpt-4o-mini` + `langfuse.openai.OpenAI`?** Code reviews run on every PR push, so `gpt-4o-mini` keeps per-PR costs tiny and latency fast (~15–30s) while structured focused prompts keep accuracy high. And importing `OpenAI` from `langfuse.openai` instead of `openai` acts as a 1-line drop-in wrapper: every LLM call automatically logs input prompts, token usage, latency per agent, and dollar cost to Langfuse without mixing tracing code into our business logic."*

#### Q28: "How does GitHub Actions deploy to ECR and EKS without storing AWS passwords or access keys in GitHub?"
> *"Storing static `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` secrets in GitHub is a huge security risk if they ever leak or aren't rotated. Instead, we use **OpenID Connect (OIDC)** keyless federation across [`.github/workflows/service-ci.yml`](../.github/workflows/service-ci.yml) and [`infra/terraform/main.tf`](../infra/terraform/main.tf#L91-L103):*
> *1. **GitHub Mints a Signed JWT:** Declaring `permissions: id-token: write` lets GitHub mint a temporary, signed JWT identity token specifically for that workflow run (while `contents: read` gives `actions/checkout@v4` a read-only `GITHUB_TOKEN` to clone the repo automatically from built-in runner context—no imports needed).*
> *2. **AWS STS + Docker ECR Login:** `aws-actions/configure-aws-credentials@v4` exchanges that JWT with AWS STS to assume `secrets.AWS_ROLE_ARN` (`github-actions-ai-reviewer`, passed via `secrets: inherit` from callers). Right after, `aws-actions/amazon-ecr-login@v2` fetches a temporary 12-hour registry password and runs `docker login` so `docker push` can upload images to private ECR.*
> *3. **EKS `kubeconfig` + Rolling Update (`deploy` job):** Because `deploy` runs on a third fresh VM, it repeats the `push` + `main` `if:` guard, re-authenticates via OIDC, runs `aws eks update-kubeconfig` (writing the cluster API URL and `aws eks get-token` helper to `~/.kube/config`), and EKS trusts it via Terraform's `access_entries` (`AmazonEKSClusterAdminPolicy`). Finally, `kubectl set image` rolls out `$SERVICE` and `$EXTRA_DEPLOYMENT` cleanly."*

#### Q29: "Why build Docker images from the root `.` directory, tag both `:$GITHUB_SHA` and `:latest`, and watch `db/**` in `webhook.yml`?"
> *"Four practical details from our monorepo layout and [`.github/workflows/service-ci.yml`](../.github/workflows/service-ci.yml):*
> *1. **Why root `.` build context (`-f ./services/$SERVICE/Dockerfile .`):** Normally a Dockerfile only sees files inside its own folder. Look at [`services/webhook/Dockerfile`](../services/webhook/Dockerfile#L6): it runs `COPY db/ /db/` so the `webhook` image contains our SQLAlchemy models and Alembic migrations (allowing [`migration-job.yaml`](../infra/k8s/migration-job.yaml) to reuse `webhook:latest` for `alembic upgrade head`). Building from root `.` gives Docker access to both `services/<name>/` and `db/`.*
> *2. **Why `docker build`, `docker tag`, and 2x `docker push`?** `docker build` builds one image stamped with `:$GITHUB_SHA` (exact commit traceability). `docker tag` attaches `:latest` onto that same image without rebuilding anything, and the second `docker push` skips re-uploading already-stored layers and just updates ECR's `:latest` pointer.*
> *3. **Why callers use `inputs` (`required: true`) + `webhook.yml` watches `db/**`:** Callers pass `service` (`required: true` so missing service names fail validation immediately) and optional `extra_deployment` (`webhook-worker`/`learner-worker`). And `webhook.yml` watches `["services/webhook/**", "db/**"]` so adding a new Alembic migration still rebuilds `webhook:latest` automatically.*
> *4. **Why capital `Dockerfile`:** Windows ignores filename case, so lowercase `dockerfile` worked locally, whereas Ubuntu Linux runners in GitHub Actions are case-sensitive and crash if `-f ./services/$SERVICE/Dockerfile` doesn't match exact capitalization."*

#### Q30: "What does `alb.ingress.kubernetes.io/target-type: ip` do in `ingress.yaml`, and why tag subnets `kubernetes.io/role/elb = '1'`?"
> *"In AWS EKS, an Application Load Balancer can route traffic to Pods in two modes:*
> *1. **`instance` mode (Old/Default):** The ALB sends traffic to an EC2 node on a random `NodePort` (30000–32767). Then `kube-proxy` inside Linux has to inspect `iptables` and often bounce the packet across the network to a *second* EC2 node where the actual `gateway` Pod lives—adding extra latency and unnecessary cross-AZ traffic.*
> *2. **`ip` mode (Our setup in [`infra/k8s/ingress.yaml`](../infra/k8s/ingress.yaml)):** Because AWS EKS uses the **AWS VPC CNI**, every `gateway` Pod gets its own real VPC IP address (`10.0.1.45`). With `target-type: ip`, the AWS Load Balancer Controller registers those Pod IPs **directly** in the ALB Target Group—so traffic jumps straight from the AWS ALB into the `gateway` container on port `8000` in one single hop!*
> *And why the subnet tags? In [`infra/terraform/main.tf`](../infra/terraform/main.tf#L65-L68), `"kubernetes.io/role/elb" = "1"` and `"kubernetes.io/cluster/<name>" = "shared"` tell the AWS Load Balancer Controller **which subnets are public and allowed to host external ALBs** (so it never accidentally tries to create a public load balancer inside private database subnets)."*

#### Q31: "What do ECR `MUTABLE` + `force_delete = true` do in Terraform, and why does `evaluate.py` convert `asyncpg` to `psycopg2`?"
> *"Two subtle details that catch beginners off-guard:*
> *1. **ECR settings in [`infra/terraform/main.tf`](../infra/terraform/main.tf):** Setting `image_tag_mutability = "MUTABLE"` lets our CI pipeline push both an immutable commit tag (`$GITHUB_SHA`) AND overwrite the convenience `:latest` tag on every push (`IMMUTABLE` would reject overwriting `:latest`). Meanwhile, `force_delete = true` ONLY matters when you run `terraform destroy` to shut down the cluster and stop AWS billing—normally AWS blocks deleting an ECR repo if any images are inside (`RepositoryNotEmptyException`), whereas `force_delete = true` wipes it cleanly in one command. It **never** deletes images while Pods are running!*
> *2. **Driver swap in [`scripts/evaluate.py`](../scripts/evaluate.py):** All our web microservices use `postgresql+asyncpg://...` because FastAPI runs an async event loop. However, the RAGAS library (`evaluate()`) and batch script run **synchronously** from top to bottom inside a one-shot Kubernetes `Job` (so it doesn't waste EC2 RAM sitting idle 24/7). Since `psycopg2` only understands `postgresql://`, line 22 strips `+asyncpg` before connecting to RDS to fetch the latest 50 findings."*

#### Q32: "How does Prometheus monitor your 5 microservices (`monitoring/`)?"
> *"Observability happens in two places:*
> *1. **Inside every FastAPI service:** `gateway`, `webhook`, `orchestrator`, `reviewer`, and `learner` all initialize `Instrumentator().instrument(app).expose(app)`, which automatically tracks request totals (`http_requests_total`), status codes (`200`, `401`, `422`, `500`), and request latency buckets, exposing them at `/metrics`. Every Deployment YAML also carries `prometheus.io/scrape: "true"`, `port`, and `path: "/metrics"` annotations so in-cluster Prometheus agents can auto-discover Pods.*
> *2. **Central config ([`monitoring/prometheus.yml`](../monitoring/prometheus.yml) + [`grafana-dashboard.json`](../monitoring/grafana-dashboard.json)):** Prometheus is configured with `scrape_interval: 15s` targeting all 5 services (`gateway:8000`, `webhook:8001`, `orchestrator:8002`, `reviewer:8003`, `learner:8004`) on `/metrics`, giving Grafana real-time graphs of traffic spikes, latency, and `5xx` error rates. (To take observability further in production, I'd also add a Redis exporter to alert if `LLEN webhook` queue depth backs up.)"*

#### Q33: "Break-It Question: What happens if `webhook` commits `status='pending'` to PostgreSQL, and then Redis is down when pushing the Celery task?"
> *"That is a classic distributed-systems **dual-write split-brain** bug! Let's trace what happens right now in [`services/webhook/main.py`](../services/webhook/main.py#L101-L120):*
> *1. First, `await session.commit()` saves the new `PullRequest` row (`status = "pending"`) permanently in PostgreSQL.*
> *2. Two lines later, `analyze_pr.apply_async(...)` tries to push the job to Redis. If ElastiCache has a brief network blip or memory outage, `apply_async` throws an exception and returns `HTTP 500` to `gateway`/GitHub.*
> *3. **The subtle trap:** When GitHub automatically retries that webhook 1 minute later, our deduplication query checks PostgreSQL for `(repo_full_name, pr_number, head_sha)`, finds the orphaned `'pending'` row from step 1, and returns `{"status": "already_processing"}`—meaning the PR silently never gets reviewed!*
> *4. **How to fix it in production:** Either (a) wrap `apply_async` in `try/except` and mark/delete the row on broker failure so retries succeed, or better yet (b) use the **Transactional Outbox pattern**—insert an `outbox_events` row inside the exact same Postgres transaction, and have a lightweight sweeper re-enqueue any PR stuck in `'pending'` for more than 2 minutes."*

#### Q34: "Break-It Question: In `orchestrator/main.py`, what happens if `reviewer:8003` fails when forwarding findings?"
> *"In [`services/orchestrator/main.py`](../services/orchestrator/main.py#L81-L114), Orchestrator saves all AI `Finding` rows into PostgreSQL first, and then sends `POST http://reviewer:8003/post-review` inside a `try/except httpx.HTTPError` block. Right now, if `reviewer` is down or returns a `500`, Orchestrator prints `[WARN] Failed to forward to reviewer` and still returns `202 {"status": "accepted"}`!*
> *The upside is we don't lose the expensive LLM findings (they're already safely stored in RDS). The trade-off is that Celery thinks `analyze_pr` succeeded, nothing gets posted on GitHub, and `pull_requests.status` remains `'pending'` forever. In production, the cleanest fix is either letting transient `5xx` errors raise so Celery retries `analyze_pr` (or better: having `orchestrator` push a separate lightweight Celery task onto a `publish` queue so `reviewer` can retry posting without re-running the expensive 4-agent OpenAI call!)."*

#### Q35: "Walk me through how the 6 layers in `infra/terraform/main.tf` connect to each other."
> *"Terraform builds the dependency graph automatically by passing one resource's `id`, `name`, `arn`, or `subnet_ids` into another—and then the runtime layers connect through `outputs.tf`, Infisical, and Kubernetes:*
> ```text
> 1. module.vpc
>    ├── vpc_id ──────────────┬──► 2. module.eks (line 81)
>    │                        ├──► 3. aws_security_group.rds (line 153)
>    │                        └──► 3. aws_security_group.elasticache (line 185)
>    ├── public_subnets ──────┬──► 2. module.eks (line 82)
>    │                        ├──► 4. aws_db_subnet_group.main (line 219) ──► postgres (line 236)
>    │                        └──► 4. aws_elasticache_subnet_group.main (line 247) ──► redis (line 260)
>    ├── cidr "10.0.0.0/16" ──────► 3. SG ingress rules (lines 165, 196)  [lets EKS Pods reach DB/Redis]
>    └── public_subnet_tags ──────► ALB Controller discovers public subnets for ALBs (lines 61–64)
>
> 3. Security Groups
>    ├── aws_security_group.rds.id ─────────► 4. aws_db_instance.postgres (line 237)
>    └── aws_security_group.elasticache.id ─► 4. aws_elasticache_cluster.redis (line 261)
>
> 5. IAM Policy (LBC)
>    └── aws_iam_policy.lbc.arn + module.eks node iam_role_name
>        └──► aws_iam_role_policy_attachment.lbc (lines 314–317)  [connects 5 ──► 2]
>
> 6. S3 & 6 ECR Repos (standalone in Terraform)
>    └── Not referenced by other Terraform blocks; connected later by CI/CD & K8s manifests.
> ```
> *1. **Inside Terraform:** `module.vpc` feeds `vpc_id` and `public_subnets` into `module.eks` ([`main.tf#L81-L82`](../infra/terraform/main.tf#L81-L82)), both Security Groups ([`#L153`](../infra/terraform/main.tf#L153), [`#L185`](../infra/terraform/main.tf#L185), ingress `10.0.0.0/16` at [`#L165`](../infra/terraform/main.tf#L165) & [`#L196`](../infra/terraform/main.tf#L196)), and the DB/Redis subnet groups ([`#L219`](../infra/terraform/main.tf#L219), [`#L247`](../infra/terraform/main.tf#L247)). Those subnet groups and SG IDs wire into Postgres ([`#L236-L237`](../infra/terraform/main.tf#L236-L237)) and Redis ([`#L260-L261`](../infra/terraform/main.tf#L260-L261)), and `aws_iam_role_policy_attachment.lbc` ([`#L314-L317`](../infra/terraform/main.tf#L314-L317)) attaches the ALB Controller policy to the EKS node role.*
> *2. **Outside Terraform (runtime/CI):** Pods reach RDS/Redis via [`outputs.tf`](../infra/terraform/outputs.tf) → Infisical (`DATABASE_URL`, `REDIS_URL`) → `app-secrets`; GitHub Actions deploys to EKS/ECR via `access_entries` ([`#L91-L103`](../infra/terraform/main.tf#L91-L103)) and `infra/k8s/*.yaml`; and the ALB Controller discovers subnets via `public_subnet_tags` ([`#L61-L64`](../infra/terraform/main.tf#L61-L64))."*

#### Q36: "Every service has a `Dockerfile`, but `gateway.yaml` only has one `image:` line—how does AWS know what to build, where to store it, and how EKS pulls it?"
> *"AWS never reads our `Dockerfile`s directly—three separate steps connect `Dockerfile` → ECR → EKS:*
> ```text
> 1. BUILD & PUSH (GitHub Actions: service-ci.yml)
>    services/gateway/Dockerfile
>       │  docker build -t <ID>.dkr.ecr.us-east-1.amazonaws.com/gateway:$GITHUB_SHA
>       ▼
>    AWS ECR (repo named "gateway", created by main.tf)
>
> 2. POINT EKS AT THAT EXACT ADDRESS (K8s manifest + CI)
>    gateway.yaml line 80: ${AWS_ACCOUNT_ID}.dkr.ecr.us-east-1.amazonaws.com/gateway:latest
>       │  (replaced with real 12-digit ID on apply; later updated to :$GITHUB_SHA by CI)
>       ▼
>    EKS Control Plane schedules Pod onto an EC2 worker node
>
> 3. AUTHENTICATE & PULL (EC2 Worker Node → ECR)
>    kubelet on EC2 node reads the full `image:` URL
>       │  uses the node's IAM Role (auto-attached AmazonEC2ContainerRegistryReadOnly)
>       ▼
>    Pulls layers from private ECR → starts container on port 8000
> ```
> *1. **Build & Push:** Each thin workflow like [`gateway.yml`](../.github/workflows/gateway.yml#L16-L20) calls [`service-ci.yml`](../.github/workflows/service-ci.yml#L69-L80), which logs into ECR (`amazon-ecr-login@v2`), builds `-f ./services/$SERVICE/Dockerfile .` on the Ubuntu runner, and pushes both `:$GITHUB_SHA` and `:latest` into the matching ECR repo created in [`main.tf#L332-L340`](../infra/terraform/main.tf#L332-L340).*
> *2. **Exact Address:** That single `image:` line in [`gateway.yaml#L80`](../infra/k8s/gateway.yaml#L80) encodes everything—account ID (substituted at apply time), region (`us-east-1`), repo name (`gateway`), and tag (`:latest`, then updated live to `:$GITHUB_SHA` by `kubectl set image` at [`service-ci.yml#L110-L113`](../.github/workflows/service-ci.yml#L110-L113)).*
> *3. **Passwordless Pull:** No `imagePullSecrets` is needed because `terraform-aws-modules/eks/aws` ([`main.tf#L74-L139`](../infra/terraform/main.tf#L74-L139)) auto-attaches `AmazonEC2ContainerRegistryReadOnly` to our EC2 worker node IAM role, so `kubelet` fetches temporary ECR credentials automatically and pulls the image layers."*

---

### Stage 5B: System Design Questions Around This Project

If your interviewer switches into **System Design mode** (*"Let's design or scale this on a whiteboard"*), follow this calm structure—**Scale Math $\rightarrow$ Bottlenecks $\rightarrow$ Concrete Fixes**:

#### SD1: Back-of-the-Envelope Estimation (Suppose Traffic Grows to 10,000 PRs/day)
> *"Interviewers love seeing simple, grounded numbers instead of guesses. At **10,000 PRs/day**:*
> * **1. Request Rate (QPS):** `10,000 / 86,400 seconds` $\approx$ `0.12 PRs/sec` on average. Assuming heavy burst traffic before end-of-day standups (20x spike), peak intake is only **2–3 webhooks/sec**—easily handled by our 2 FastAPI `gateway`/`webhook` Pods.*
> * **2. Redis Queue Memory:** Because we do NOT store git diffs in Redis—only 5 small fields (~500 bytes per Celery JSON message)—even if **5,000 PRs** queued up during an OpenAI outage, Redis only uses `5,000 × 500 bytes` $\approx$ **2.5 MB** inside our `0.5 GB` (`500 MB`) ElastiCache node.*
> * **3. PostgreSQL Storage Growth:** Assuming ~10 findings per PR at ~1 KB each = ~10 KB/PR. `10,000 × 10 KB` = **100 MB/day** (~3 GB/month). Our starter `20 GB` RDS disk fills up in ~6 months, so we'd enable RDS storage autoscaling and archive old findings (>90 days) to **S3**.*
> * **4. Worker Compute Math:** If 1 AI review takes ~30 seconds, 1 worker thread completes 2 reviews/minute. At peak 3 PRs/sec (`180 PRs/minute`), we'd need ~90 concurrent worker slots—which works nicely on small EC2 nodes if Celery uses lightweight async/thread pools (`-P threads`) because workers spend 95% of their time waiting on OpenAI/GitHub network I/O rather than crunching CPU."*

#### SD2: Multi-Tenant "Noisy Neighbor" Problem (1 Giant Repo Sends 500 PRs at Once)
> *"If 50 companies share our platform and one huge monorepo runs an automated dependency bot that opens **500 PRs in 1 minute**, all 500 jobs pile into our single `"webhook"` Redis list. Every other customer's urgent 10-line bugfix PR would be stuck waiting for hours!*
> *How I'd redesign this:*
> * **1. Per-Tenant Rate Limiting:** Track active jobs per `installation_id` in Redis (token bucket or sliding window). Once one org hits e.g. 10 concurrent in-flight reviews, throttle or defer excess PRs.*
> * **2. Separate Priority / Fast-Lane Queues:** Route small diffs (`< 300 lines`) to a dedicated `webhook-fast` queue (2s–10s turnaround) and massive diffs to `webhook-heavy`, so small PRs never wait behind huge refactors.*
> * **3. Fair-Share Queuing:** Instead of one global FIFO list, partition queues or dispatch round-robin across `installation_id` so every customer gets fair worker slots."*

#### SD3: Handling Huge PRs (50,000-Line Diffs or `package-lock.json`)
> *"Right now `fetch_diff` passes the entire raw unified diff straight into `gpt-4o-mini`. If a developer runs `npm install` and commits a **50,000-line `package-lock.json`**, two things break: the prompt overflows the LLM's context window (throwing `400 Bad Request`), and even if it fits, you burn massive OpenAI tokens reviewing auto-generated JSON!*
> *How I'd fix it in `orchestrator`:*
> * **1. Deterministic Diff Filtering First:** Parse the unified diff by `diff --git` file headers and automatically skip lockfiles (`package-lock.json`, `poetry.lock`, `yarn.lock`), build artifacts (`dist/`), and binary files.*
> * **2. File-Level Chunking + Token Budget:** If the remaining code diff still exceeds e.g. 15,000 tokens, group changes file-by-file into chunks, run the LangGraph agents on each chunk within a strict per-PR cost/file cap, and merge/rank the top findings by severity (`error` > `warning` > `info`) before posting (capping GitHub inline comments at e.g. top 20 so we don't spam the PR)."*

#### SD4: Guaranteeing "No Lost Reviews" End-to-End (Reliability Architecture)
> *"To guarantee zero silently dropped PR reviews even if Pods crash, Redis restarts, or OpenAI throttles us, I'd combine four layers:*
> * **1. Strict DB Idempotency:** Add `UNIQUE (repo_full_name, pr_number, head_sha)` in `pull_requests` so simultaneous duplicate webhooks cannot race into two reviews.*
> * **2. Transactional Outbox / Stuck-PR Sweeper:** Either write an outbox record inside the DB transaction or run a lightweight Kubernetes CronJob every 5 minutes checking `WHERE status = 'pending' AND created_at < NOW() - INTERVAL '5 minutes'` to re-enqueue orphaned PRs.*
> * **3. Broker + Worker Guarantees:** Configure Redis `maxmemory-policy: noeviction`, set Celery `task_acks_late = True` + `worker_prefetch_multiplier = 1`, and separate Orchestrator from Reviewer via a `publish` queue so a GitHub outage doesn't force re-running OpenAI.*
> * **4. Dead Letter Queue (DLQ) + User Visibility:** After 5 failed exponential-backoff retries, move the job to a DLQ and update GitHub with a neutral message letting the developer know automated review failed rather than leaving them waiting indefinitely."*

#### SD5: Moving From "Diff-Only" to Full-Repo Awareness (Code Graph / RAG)
> *"Reading only the PR diff has a clear blind spot: if someone changes a function signature `def charge_user(amount, currency)` inside `billing.py`, the diff doesn't show the 6 other files (`checkout.py`, `refunds.py`) calling `charge_user(amount)` with the old signature!*
> *To close that gap toward enterprise CodeRabbit quality:*
> * **1. Ephemeral Repo Clone / AST Indexing:** Clone the repo into an isolated container (no `app-secrets` mounted!) or fetch caller files via Tree-sitter AST parsing.*
> * **2. Vector + Call-Graph Retrieval (RAG):** Index function signatures and docstrings per repo commit in `pgvector` (an extension right inside PostgreSQL!) or Qdrant. When a PR changes `charge_user`, retrieve its callers and inject those snippets into LangGraph alongside the diff.*
> * **3. Hybrid Deterministic Scanners:** Run fast, zero-hallucination tools (`Semgrep`, `Gitleaks`, `Ruff`) first and pass their exact hits to the LLM to explain or suggest fixes—reducing false positives dramatically."*

#### SD6: Better Developer UX (GitHub Checks API, Interactive Replies & One-Click Fixes)
> *"Right now, a developer opens a PR and sees nothing for 30 seconds until comments suddenly appear. Three product upgrades transform the UX:*
> * **1. Instant Progress via GitHub Checks API:** As soon as `webhook` accepts the PR, call `POST /repos/{owner}/{repo}/check-runs` with `status: "in_progress"` so GitHub shows a yellow spinning check (*"AI Code Review running..."*), then mark `completed` (`success` or `action_required`) when `reviewer` finishes.*
> * **2. One-Click Fix Suggestions:** Have `orchestrator` output `suggested_code` + `start_line`/`line` and have `reviewer` wrap it in GitHub ```` ```suggestion ```` blocks so developers fix bugs in 1 click without switching editors.*
> * **3. Two-Way Conversational Learning:** Listen to `pull_request_review_comment` webhooks so developers can reply `@ai-reviewer why is this unsafe?` or *"We intentionally allow this pattern"*—feeding real developer rejections directly into `learner`'s `patterns` table instead of only learning passively on merge."*

---

### Stage 6: Three Short STAR Stories (Simple & Real)

Use **Situation $\rightarrow$ Task $\rightarrow$ Action $\rightarrow$ Result** whenever an interviewer says *"Tell me about a tough bug or design challenge you solved."*

#### Story 1: Fixing "Two Bills" in Kubernetes Load Balancing
* **Situation:** While setting up public access on AWS EKS, our [`gateway.yaml`](../infra/k8s/gateway.yaml) had both a `ClusterIP` service (used by `gateway-ingress`) and a `type: LoadBalancer` service (`gateway-lb`).
* **Task:** Avoid spinning up duplicate AWS load balancers that point to the exact same pods.
* **Action:** Audited every workflow and manifest across the repo to confirm `gateway-lb` wasn't referenced anywhere in production routing, then documented and commented it out in `gateway.yaml`, routing all traffic cleanly through the single AWS ALB Ingress.
* **Result:** Eliminated redundant Layer-4 load balancer charges while keeping a clear, well-documented manifest.

#### Story 2: Stopping Parallel LangGraph Agents From Overwriting Each Other
* **Situation:** When wiring the 4 review agents (`static_analysis`, `security`, `style`, `architecture`) to run concurrently in LangGraph, parallel node outputs risked overwriting the shared `findings` field.
* **Task:** Combine findings from all 4 parallel agents safely and remove any duplicate comments.
* **Action:** Configured `findings: Annotated[list[dict], operator.add]` on `GraphState` in [`services/orchestrator/graph.py`](../services/orchestrator/graph.py) so lists append instead of overwriting, and added a `merge_node` after the parallel fan-out to deduplicate by `(file, line, agent, message)`.
* **Result:** All 4 specialists execute concurrently and cleanly produce one deduplicated list of findings.

#### Story 3: Making Database Migrations Safe Across Multiple Pods
* **Situation:** With microservices running 2+ replicas (`webhook`, `orchestrator`, `reviewer`, `learner`), putting `alembic upgrade head` inside container startup scripts risks simultaneous `ALTER TABLE` lock collisions.
* **Task:** Ensure schema changes always run once cleanly before new app containers start.
* **Action:** Built a dedicated Kubernetes batch Job (`db-migrate` in [`infra/k8s/migration-job.yaml`](../infra/k8s/migration-job.yaml)) reusing the `webhook:latest` image with `workingDir: /db` and `restartPolicy: Never`.
* **Result:** Deterministic, race-condition-free database migrations every deployment.

---

### Stage 7: Confident Closing Statement

> *"What I enjoyed most about this project was connecting all the layers—writing clean async Python services, orchestrating parallel AI agents safely, and putting real cloud infrastructure around them with Terraform and Kubernetes so the system is reliable, cost-aware, and easy to maintain."*
