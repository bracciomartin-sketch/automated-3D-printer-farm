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
PROFILES_PATH = Path(os.getenv("PROFILES_PATH", "/profiles"))
SQLITE_JOURNAL_MODE = os.getenv("SQLITE_JOURNAL_MODE", "wal")  # optional

DATABASE_URL_ASYNC = f"sqlite+aiosqlite:///{DB_PATH}"  # for SQLAlchemy
#print("App name:",APP_NAME)
#print("Database path:",DB_PATH)
#print("Upload dir:",UPLOAD_DIR)
#print("Profiles Path URL:",PROFILES_PATH)

# --- STATIC VARIABLES ---

# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
templates_dir = BASE_DIR / "templates"

templates = Jinja2Templates(directory=str(templates_dir))
PUBLIC_FRONTEND_WEBAPP_URL    = "http://<thedata>:8000"
FRONTEND_WEBAPP_URL    = "http://<thedata>:8000"
QUEUE_WEBAPP_URL = os.getenv("QUEUE_WEBAPP_URL", "http://queue:8000")
# Must match api_queue FILAMENT_DELTA_GRAMS (safety margin for filament checks).
FILAMENT_DELTA_GRAMS = int(os.getenv("FILAMENT_DELTA_GRAMS", "10"))
ALIVE_WEBAPP_URL    = "http://alive:8000"
LOCAL_TZ = ZoneInfo("Europe/Berlin")
AXIS_SPEED_MOVE = 500
LOCAL_API_API_KEY = os.getenv("LOCAL_API_API_KEY", "<thedata>")
FRONTEND_HTTPX_TIMEOUT  = 5.0 # seconds

REGISTER_VERIFICATION_CODE_EXPIRES_HOURS = 24 # hours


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