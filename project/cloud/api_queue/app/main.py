from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator


from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware

from endpoints.frontend_endpoints import router as frontend_router
from endpoints.test_ import router as test_router
from endpoints.localapi_endpoints import router as localapi_router
from common.backend_common.api_error_handler_v2 import _trace_id
from common.backend_common.custom_exceptions import DBError, APIError
from common.backend_common.step_logging import configure_step_logging
from common.backend_common.trace_middleware import TraceIdMiddleware
#from common.backend_common.db_error_handler_v1 import api_error_handler, db_error_handler

configure_step_logging(Path(__file__).resolve().parent / "logs" / "log_steps.jsonl")

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from common.backend_common.db import ensure_job_schedule_columns
    await ensure_job_schedule_columns()
    yield




app = FastAPI(title="Fablab Queue", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key="<thedata>")
app.add_middleware(TraceIdMiddleware)

app.include_router(test_router)
app.include_router(frontend_router)
app.include_router(localapi_router)


    


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8001, reload=True, log_level="info", access_log=True)
