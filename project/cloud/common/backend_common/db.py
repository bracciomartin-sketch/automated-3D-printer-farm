"""
Common database connection setup for all cloud APIs.
This module provides the database engine and session management.
"""
import os
from pathlib import Path
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy import text
from typing import AsyncGenerator

# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================

# Use DB_PATH from environment (set in docker-compose.yml)
DB_PATH = Path(os.getenv("DB_PATH", "/data/database.db"))
DATABASE_URL_ASYNC = f"sqlite+aiosqlite:///{DB_PATH}"

engine = create_async_engine(
    DATABASE_URL_ASYNC,
    echo=False,
    pool_pre_ping=True,
    connect_args={"timeout": 30},  # be patient on write locks
)

AsyncSessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

async def ensure_job_schedule_columns() -> None:
    """Add CP-scheduler columns on Jobs if this SQLite DB was created before they existed."""
    add_statements = (
        "ALTER TABLE Jobs ADD COLUMN created_at DATETIME",
        "ALTER TABLE Jobs ADD COLUMN job_type VARCHAR",
        "ALTER TABLE Jobs ADD COLUMN submitted_job_type VARCHAR",
        "ALTER TABLE Jobs ADD COLUMN deadline_at DATETIME",
        "ALTER TABLE Jobs ADD COLUMN requested_deadline_at DATETIME",
        "ALTER TABLE Jobs ADD COLUMN failed_at DATETIME",
    )
    async with engine.begin() as conn:
        table = await conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name='Jobs'")
        )
        if table.scalar_one_or_none() is None:
            return
        result = await conn.execute(text("PRAGMA table_info(Jobs)"))
        existing = {row[1] for row in result.fetchall()}
        # Previous revision used user_type; rename if that column is already present.
        if "user_type" in existing and "job_type" not in existing:
            await conn.execute(text("ALTER TABLE Jobs RENAME COLUMN user_type TO job_type"))
            existing.discard("user_type")
            existing.add("job_type")
        if "submitted_user_type" in existing and "submitted_job_type" not in existing:
            await conn.execute(text("ALTER TABLE Jobs RENAME COLUMN submitted_user_type TO submitted_job_type"))
            existing.discard("submitted_user_type")
            existing.add("submitted_job_type")
        for stmt in add_statements:
            column = stmt.split("ADD COLUMN ", 1)[1].split(" ", 1)[0]
            if column in existing:
                continue
            await conn.execute(text(stmt))


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """Get an async database session."""
    async with AsyncSessionLocal() as session:
        yield session
