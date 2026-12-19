import re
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


def _normalize_path(path: str | None) -> str:
    """Strips git diff prefixes (a/, b/) and leading slashes from file paths."""
    if not path:
        return ""
    cleaned = path.strip()
    if cleaned.startswith(("a/", "b/")):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _parse_valid_diff_lines(diff: str) -> dict[str, set[int]]:
    """Returns {file_path: {valid right-side line numbers}} from a unified git diff."""
    valid_lines: dict[str, set[int]] = {}
    current_file: str | None = None
    new_line: int | None = None
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

    for line in diff.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target == "/dev/null":
                current_file = None
            else:
                current_file = _normalize_path(target)
                valid_lines.setdefault(current_file, set())
            new_line = None
        elif line.startswith("@@ "):
            m = hunk_re.match(line)
            new_line = int(m.group(1)) if m else None
        elif current_file is not None and new_line is not None:
            if line.startswith("+") or line.startswith(" "):
                valid_lines[current_file].add(new_line)
                new_line += 1
            # Deleted '-' lines and '\ No newline' do not advance the right-side line counter.

    return valid_lines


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


@app.post("/post-review",status_code=status.HTTP_200_OK)
async def post_review(request:ReviewRequest):
    #case 1 no findings
    # if there is then get guthub installation token 
    # fetch PR diff to validate exact right-side line numbers
    # build inline comment for valid diff lines only (invalid stay in summary)
    # prepare github pull req. review payload 
    # post review to Github 
    #Update PR status to 'reviewed' in PostgreSQL

    # 1. No findings detected? Nothing to comment
    if not request.findings:
        return {"status":"ok","message":"No findings to post"}



    # 2. Get GitHub App Installation Token
    token = await get_installation_token(request.installation_id)

    # 3. Fetch PR diff so we drop only invalid inline comments instead of losing all of them on 422
    valid_diff_lines: dict[str, set[int]] | None = None
    try:
        diff = await fetch_diff(request.repo_full_name, request.pr_number, token)
        valid_diff_lines = _parse_valid_diff_lines(diff)
    except httpx.HTTPError as exc:
        print(f"[WARN] Could not fetch diff for line validation: {exc}")
    
    # 4. Build inline comments for specific valid diff lines
    inline_comments: list[dict[str, Any]] = []
    for f in request.findings:
        file_path = _normalize_path(f.get("file"))
        try:
            line = int(f.get("line") or 0)
        except (ValueError,TypeError):
            line=0

        if not file_path or line <= 0:
            continue

        if valid_diff_lines is not None and line not in valid_diff_lines.get(file_path, set()):
            print(f"[WARN] Skipping out-of-diff inline comment for {file_path}:{line}")
            continue

        severity=str(f.get("severity", "info")).upper()
        agent= f.get("agent","")
        message = f.get("message","")
        inline_comments.append({
            "path": file_path,
            "line": line,
            "side": "RIGHT",
            "body": f"**[{severity}]** ({agent})\n{message}",
        })
    # 5. Prepare GitHub Pull Request Review Payload
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.v3+json",
    }
    url = f"https://api.github.com/repos/{request.repo_full_name}/pulls/{request.pr_number}/reviews"
    summary = _build_summary(request.findings)


    # 6. Post Review to GitHub (with 422 fallback resiliency)
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            url,
            json={"event": "COMMENT", "body": summary, "comments": inline_comments},
            headers=headers,
        )



        # Resiliency Fallback: If GitHub still returns 422, log the exact reason
        # and fall back to posting the summary review without inline comments.
        if response.status_code == 422 and inline_comments:
            print(f"[WARN] GitHub returned 422 for inline comments ({response.text}), falling back to summary review")
            response = await client.post(
                url,
                json={"event": "COMMENT", "body": summary},
                headers=headers,
            )
        response.raise_for_status()


    # 7. Update PR status to 'reviewed' in PostgreSQL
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