import uuid
from typing import Any
from datetime import datetime
from sqlalchemy import BigInteger, Integer, Text, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql import func
from pydantic import BaseModel
from pydantic_settings import BaseSettings , SettingsConfigDict



class Base(DeclarativeBase):
    pass


class PullRequest(Base):
    __tablename__ = "pull_requests"
    id:Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,

    )

    repo_full_name: Mapped[str] = mapped_column(Text, nullable=False)
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    head_sha: Mapped[str] = mapped_column(Text, nullable=False)
    installation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        server_default=func.now(),
        nullable=False,
    )




class ReviewRequest(BaseModel):
    pr_id: uuid.UUID
    repo_full_name: str
    pr_number: int
    installation_id: int
    findings: list[dict[str, Any]]


    
class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://user:password@localhost:5433/codereviewer"
    github_app_id: str = ""
    github_app_private_key: str = ""
    model_config = SettingsConfigDict(env_file=".env")


