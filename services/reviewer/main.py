import time
from typing import Any
import httpx
import jwt
from fastapi import FastAPI, HTTPException, status
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from models import Settings, PullRequest, ReviewRequest

settings = Settings()

engine = create_async_engine(settings.database_url, pool_pre_ping=True)
AsyncSessionLocal = async_sessionmaker(bind=engine,expire_on_commit=False)


app = FastAPI(title="Reviewer Service")
Instrumentator().instrument(app).expose(app)

@app.get("/health")
async def health()->dict[str,str]:
    return {"status":"ok"}


def _finding_summary_line(f: dict[str, Any]) -> str:
    severity = str(f.get("severity", "info")).upper()
    file_path = f.get("file", "unknown")
    line = f.get("line", "?")
    agent = f.get("agent", "")
    message = f.get("message", "")
    return f"**[{severity}]** `{file_path}:{line}` ({agent})\n{message}\n"


def _build_summary(findings: list[dict[str, Any]]) -> str:
    lines = ["## 🤖 AI Code Review Summary\n"] + [_finding_summary_line(f) for f in findings]
    return "\n".join(lines)


@app.post("/post-review",status_code=status.HTTP_200_OK)
async def post_review(request:ReviewRequest):
    #case 1 no findings
    # if there is then get guthub installation token 
    # build inline comment for specific diff lines
    # prepare github pull req. reviwe payload 
    # post review to Github 
    #Update PR status to 'reviewed' in PostgreSQL

    # 1. No findings detected? Nothing to comment
    if not request.findings:
        return {"status":"ok","message":"No findings to post"}



    # 2. Get GitHub App Installation Token
    token = await get_installation_token(request.installation_id)
    
    # 3. Build inline comments for specific diff lines
    inline_comments: list[dict[str, Any]] = []
# take the line and all other things( severity, agent , message,) append them in list
    for f in request.findings:
        try:
            line = int(f.get("line") or 0)
        except (ValueError,TypeError):
            line=0

        if f.get("file") and line>0:
            severity=str(f.get("severity", "info")).upper()
            agent= f.get("agent","")
            message = f.get("message","")
            inline_comments.append({
                "path": f.get("file"),
                "line": line,
                "side": "RIGHT",
                "body": f"**[{severity}]** ({agent})\n{message}",
            })
    # 4. Prepare GitHub Pull Request Review Payload
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.v3+json",
    }
    url = f"https://api.github.com/repos/{request.repo_full_name}/pulls/{request.pr_number}/reviews"
    summary = _build_summary(request.findings)


    # 5. Post Review to GitHub (with 422 fallback resiliency)
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            url,
            json={"event": "COMMENT", "body": summary, "comments": inline_comments},
            headers=headers,
        )



        # Resiliency Fallback: If line numbers are outside the diff, GitHub returns 422.
        # Fall back to posting the summary review without inline comments!
        if response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY and inline_comments:
            print("[WARN] Inline comments outside diff, falling back to summary review")
            response = await client.post(
                url,
                json={"event": "COMMENT", "body": summary},
                headers=headers,
            )
        response.raise_for_status()


    # 6. Update PR status to 'reviewed' in PostgreSQL
    async with AsyncSessionLocal() as session:
        await session.execute(
            update(PullRequest)
            .where(PullRequest.id == request.pr_id)
            .values(status="reviewed")
        )
        await session.commit()
    return {"status": "ok"}



async def get_installation_token(installation_id: int) -> str:
    """Signs an RS256 JWT using the GitHub App Private Key and exchanges it for an access token."""
    now = int(time.time())
    payload = {
        "iat": now - 60,
        "exp": now + 600,
        "iss": settings.github_app_id,
    }
    private_key = settings.github_app_private_key.replace("\\n", "\n")
    encoded_jwt = jwt.encode(payload, private_key, algorithm="RS256")
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            f"https://api.github.com/app/installations/{installation_id}/access_tokens",
            headers={
                "Authorization": f"Bearer {encoded_jwt}",
                "Accept": "application/vnd.github.v3+json",
            },
        )
        response.raise_for_status()
        return response.json()["token"]