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

# Remove duplicate DATABASE_URL_ASYNC since it's now in common.db
# DATABASE_URL_ASYNC is still needed here for backward compatibility, but engine is from common


# --- DOCKER ENVIRONMENT VARIABLES ---
APP_NAME = os.getenv("APP_NAME", "App")
DB_PATH = Path(os.getenv("DB_PATH", "/data/database.db"))
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", "/uploads"))
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)  # safe if already exists
PROFILES_PATH = Path(os.getenv("PROFILES_PATH", "/profiles"))
SQLITE_JOURNAL_MODE = os.getenv("SQLITE_JOURNAL_MODE", "wal")  # optional
PRUSASLICER_PATH = os.getenv("PRUSASLICER_PATH", "/usr/local/bin/prusa-slicer")
try:
    SLICER_MAX_PARALLEL = max(1, int(os.getenv("SLICER_MAX_PARALLEL", "3")))
except ValueError:
    SLICER_MAX_PARALLEL = 3


DATABASE_URL_ASYNC = f"sqlite+aiosqlite:///{DB_PATH}"  # for SQLAlchemy
#print("App name:",APP_NAME)
#print("Database path:",DB_PATH)
#print("Upload dir:",UPLOAD_DIR)
#print("Profiles Path URL:",PROFILES_PATH)

# --- STATIC VARIABLES ---
TIME_PREHEAT = 3 #minutes
TIME_ROBOT_ARM = 3 # minutes
LOCAL_API_API_KEY = os.getenv("LOCAL_API_API_KEY", "<thedata>")
USER_CONFIRMATION_MAX = 5 # minutes
JOB_ACCEPTED_EXPIRES_MINUTES = 5 # minutes
FILAMENT_DELTA_GRAMS = 10# grams
#BASE_DIR = Path(__file__).resolve().parent
#STATIC_DIR = BASE_DIR / "static"

LOCAL_TZ = ZoneInfo("Europe/Berlin")
#__all__ = ["BASE_DIR", "STATIC_DIR", "DATABASE_URL_ASYNC", "get_async_session"]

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





