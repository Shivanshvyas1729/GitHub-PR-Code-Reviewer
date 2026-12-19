import time
from typing import Any
import httpx
import jwt
from fastapi import FastAPI, HTTPException, status
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from models import Settings, Finding, Pattern, AnalyzeRequest
from graph import build_graph


# 1. Modern configuration & database setup

settings=Settings()

engine = create_async_engine(settings.database_url,pool_pre_ping=True)

AsyncSessionLocal  = async_sessionmaker(bind=engine,expire_on_commit=False)

graph = build_graph()


app = FastAPI(title="Orchestrator Service")
Instrumentator().instrument(app).expose(app)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


# Pipeline Steps:
# 1. Get installation token via GitHub App JWT
# 2. Fetch PR code diff from GitHub API
# 3. Fetch learned patterns from PostgreSQL
# 4. Invoke LangGraph multi-agent analysis (Static, Security, Style, Architecture)
# 5. Persist findings to PostgreSQL using SQLAlchemy 2.0
# 6. Forward findings to Reviewer Service

@app.post("/analyze", status_code=status.HTTP_202_ACCEPTED)
async def analyze(request: AnalyzeRequest) -> dict[str, str]:
    # 1. Generate GitHub App installation access token
    try:
        token = await get_installation_token(request.installation_id)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to authenticate with GitHub App: {e}",
        )

    # 2. Fetch the raw unified code diff from GitHub
    try:
        diff = await fetch_diff(request.repo_full_name, request.pr_number, token=token)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to fetch PR diff from GitHub: {exc}",
        )

    # 3. Fetch past learned team patterns for this repository (SQLAlchemy 2.0 select)
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Pattern.pattern_text)
            .where(Pattern.repo_full_name == request.repo_full_name)
            .order_by(Pattern.frequency.desc())
            .limit(10)
        )
        patterns: list[str] = list(result.scalars().all())

    # 4. Invoke LangGraph multi-agent execution
    initial_state = {
        "diff": diff,
        "patterns": patterns,
        "raw_findings": [],
        "findings": [],
    }
    final_state = await graph.ainvoke(initial_state)
    findings_data: list[dict[str, Any]] = final_state.get("findings", [])

    # 5. Persist findings to PostgreSQL
    async with AsyncSessionLocal() as session:
        for f in findings_data:
            session.add(
                Finding(
                    pr_id=request.pr_id,
                    file=f.get("file"),
                    line=f.get("line"),
                    code_snippet=f.get("code_snippet"),
                    severity=f.get("severity"),
                    message=f.get("message"),
                    agent=f.get("agent"),
                )
            )
        await session.commit()


    # 6. Forward findings to Reviewer Service to publish comments to GitHub
    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            response = await client.post(
                "http://reviewer:8003/post-review",
                json={
                    "pr_id": str(request.pr_id),
                    "repo_full_name": request.repo_full_name,
                    "pr_number": request.pr_number,
                    "installation_id": request.installation_id,
                    "findings": findings_data,
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            # We log downstream errors without failing the background acceptance
            print(f"[WARN] Failed to forward to reviewer: {exc}")
    return {"status": "accepted"}



async def get_installation_token(installation_id: int) -> str:
    """Signs an RS256 JWT using the GitHub App Private Key and exchanges it for a 1-hour access token."""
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




async def fetch_diff(repo_full_name: str, pr_number: int, token: str) -> str:
    """Fetches the raw unified diff for the Pull Request using GitHub API v3 diff media type."""
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.get(
            f"https://api.github.com/repos/{repo_full_name}/pulls/{pr_number}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github.v3.diff",
            },
        )
        response.raise_for_status()
        return response.text