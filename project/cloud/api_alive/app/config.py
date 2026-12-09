import sys
from pathlib import Path
from fastapi import Request
import httpx
import os
from zoneinfo import ZoneInfo
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import sessionmaker
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from typing import AsyncGenerator


# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================


# --- DOCKER ENVIRONMENT VARIABLES ---
APP_NAME = os.getenv("APP_NAME", "App")
DB_PATH = Path(os.getenv("DB_PATH", "/data/database.db"))
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", "/uploads"))
SQLITE_JOURNAL_MODE = os.getenv("SQLITE_JOURNAL_MODE", "wal")  # optional

DATABASE_URL_ASYNC = f"sqlite+aiosqlite:///{DB_PATH}"  # for SQLAlchemy
FRONTEND_WEBAPP_URL = os.getenv("FRONTEND_WEBAPP_URL", "http://<thedata>:8000")
QUEUE_WEBAPP_URL = os.getenv("QUEUE_WEBAPP_URL", "http://<thedata>:8001")

FRONTEND_WEBAPP_URL    = "http://<thedata>:8000"
QUEUE_WEBAPP_URL    = "http://<thedata>:8001"


# --- STATIC VARIABLES ---


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

LOCAL_TZ = ZoneInfo("Europe/Berlin")


# --- HTTPX API REQUESTS ---
httpx_client: httpx.AsyncClient | None = None
async def get_httpx_client() -> httpx.AsyncClient:
    global httpx_client
    if httpx_client is None:
        httpx_client = httpx.AsyncClient()
    return httpx_client

async def close_httpx_client():
    global httpx_client
    if httpx_client is not None:
        await httpx_client.aclose()
        httpx_client = None

# --- DATABASE --- CLIENT
# Import from common backend (copied to /app/common/backend_common in Docker)
from common.backend_common.db import get_async_session, engine, AsyncSessionLocal



