from contextlib import asynccontextmanager


# PIP libs
from pathlib import Path

from fastapi import FastAPI, Depends
from starlette.middleware.sessions import SessionMiddleware
# from starlette.middleware.sessions import SessionMiddleware  # UNUSED: duplicate import
import asyncio
import utils.funct_database as DB_fnct
from sqlalchemy.ext.asyncio import AsyncSession
import httpx

#Custom libs
from config import get_async_session, AsyncSessionLocal  # STATIC_DIR UNUSED

# Custom Endpoints
from endpoints.system_endpoints import router as system_endpoint
from endpoints.telemetry_endpoints import router as telemetry_endpoint
from common.backend_common.step_logging import configure_step_logging, log_step
from common.backend_common.trace_middleware import TraceIdMiddleware

configure_step_logging(Path(__file__).resolve().parent / "logs" / "log_steps.jsonl")

# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================

async def timer_check_activities(SessionLocal=AsyncSessionLocal):
    time_delta = 10
    pass
    while True:
        try:
            async with SessionLocal() as db_session:
                await DB_fnct.check_activities(db_session)
            await asyncio.sleep(time_delta)  # ⏱ Sleep for 10 seconds
        except Exception as e:
            await asyncio.sleep(time_delta)  # Prevent crash loop


async def timer_cleanup_expired_jobs(SessionLocal=AsyncSessionLocal):
    """Run every 2 minutes: delete expired jobs and their Queue/File rows."""
    time_delta = 120  # 2 minutes
    while True:
        try:
            async with SessionLocal() as db_session:
                deleted = await DB_fnct.cleanup_expired_jobs(db_session)
                if deleted > 0:
                    await log_step(
                        "expired_jobs_cleaned_up",
                        phase="alive_timer",
                        success_code="OK",
                        details={"deleted_rows": deleted},
                    )
            await asyncio.sleep(time_delta)
        except Exception as e:
            await asyncio.sleep(time_delta)  # Prevent crash loop


@asynccontextmanager #modern way of 
async def lifespan(app: FastAPI):
    from common.backend_common.db import ensure_job_schedule_columns
    await ensure_job_schedule_columns()

    client = httpx.AsyncClient(
        timeout=httpx.Timeout(5.0),
        limits=httpx.Limits(max_connections=20),
    )
    app.state.httpx_client = client
    timer_check_activities_task = asyncio.create_task(timer_check_activities())
    timer_cleanup_expired_jobs_task = asyncio.create_task(timer_cleanup_expired_jobs())

    yield
    timer_check_activities_task.cancel()
    timer_cleanup_expired_jobs_task.cancel()
    try:
        await timer_check_activities_task
        pass
    except asyncio.CancelledError:
        pass
    try:
        await timer_cleanup_expired_jobs_task
    except asyncio.CancelledError:
        pass
    
    await client.aclose()

app = FastAPI(title="Fablab Alive", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key="<thedata>")
app.add_middleware(TraceIdMiddleware)
app.include_router(system_endpoint)
app.include_router(telemetry_endpoint)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True, log_level="info", access_log=True)
