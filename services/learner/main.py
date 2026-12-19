from fastapi import FastAPI, status
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from models import Settings, Finding, Pattern, LearnRequest

settings = Settings()
engine = create_async_engine(settings.database_url, pool_pre_ping=True)
AsyncSessionLocal = async_sessionmaker(bind=engine, expire_on_commit=False)

app = FastAPI(title="Learner Service")
Instrumentator().instrument(app).expose(app)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/learn", status_code=status.HTTP_200_OK)
async def learn(request: LearnRequest) -> dict[str, str]:
    async with AsyncSessionLocal() as session:
        # 1. Fetch all significant findings for this merged PR
        result = await session.execute(
            select(Finding).where(
                Finding.pr_id == request.pr_id,
                Finding.severity.in_(["warning", "error"]),
            )
        )
        findings = result.scalars().all()

        # 2. Upsert each finding into the patterns table
        for finding in findings:
            if not finding.message:
                continue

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
            await session.execute(stmt)

        await session.commit()

    return {"status": "ok"}
