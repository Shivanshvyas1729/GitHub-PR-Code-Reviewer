#https://docs.github.com/en/webhooks/webhook-events-and-payloads
from sqlalchemy.ext.asyncio import AsyncSession

from worker import trigger_learning , analyze_pr
from models import PullRequest
from sqlalchemy.orm import sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine
from fastapi import FastAPI , Request 

from prometheus_fastapi_instrumentator import Instrumentator 

from sqlalchemy import select 

from models import Settings

settings = Settings()

engine = create_async_engine(settings.database_url)
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

app = FastAPI(title = "Webhook Service")

Instrumentator().instrument(app).expose(app)

@app.get("/health")
async def health():
    return {"status":"ok"}


# {
#   "action": "closed",
#   "number": 42,
#   "pull_request": {
#     "id": 123456789,
#     "number": 42,
#     "state": "closed",
#     "merged": true,
#     "merged_at": "2026-03-25T14:30:00Z",
#     "merged_by": {
#       "login": "octocat"
#     },
#     "head": {
#       "sha": "6dcb09b5b57875f334f61aebed695e2e4193db5e"
#     }
#   },
#   "repository": {
#     "name": "Hello-World",
#     "full_name": "octocat/Hello-World"
#   },
#   "installation": {
#     "id": 9876543
#   }
# }

@app.post("/events",status_code=202)
async def receive_event(request:Request):
    body = await request.json()
    action = body.get("action","")
    pull_request = body.get("pull_request",{})
    # 1. Event: PR Merged ───► Trigger Learning Service

    if action == "closed" and pull_request.get("merged"):
        pr_number = pull_request.get("number")
        repo_full_name = body.get("repository", {}).get("full_name", "")
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(PullRequest).where(
                    PullRequest.repo_full_name==repo_full_name,
                    PullRequest.pr_number == pr_number
                )
            )
            pr = result.scalar_one_or_none()

            if pr:
                trigger_learning.apply_async(args=[repo_full_name,str(pr.id)],queue="learning")
        return {"status": "accepted"}

    # 2. Only process PR events: opened, reopened, or synchronize (new commit pushed)
    if action not in ("opened", "reopened", "synchronize"):
        return {"status": "skipped"}
    pr_number = pull_request.get("number")
    repo_full_name = body.get("repository", {}).get("full_name", "")
    head_sha = pull_request.get("head", {}).get("sha", "")
    installation_id = body.get("installation", {}).get("id", 0)


    # 3. Deduplication Check: don't analyze the exact same commit twice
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


        # 4. Insert new PR record
        pr_record = PullRequest(
            repo_full_name=repo_full_name,
            pr_number=pr_number,
            head_sha=head_sha,
            installation_id=installation_id,
            status="pending",
        )
        session.add(pr_record)
        await session.commit()
        await session.refresh(pr_record)
        pr_id = str(pr_record.id)



    # 5. Dispatch async task to Redis Queue
    analyze_pr.apply_async(
        args=[pr_id, pr_number, repo_full_name, head_sha, installation_id],
        queue="webhook",
    )
    return {"status": "accepted"}
