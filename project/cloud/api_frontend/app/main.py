from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator


from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from config import STATIC_DIR, FRONTEND_HTTPX_TIMEOUT
#from endpoints.test_ import router as test_router
from endpoints.home import router as home_router
from endpoints.auth import router as auth_router
from endpoints.user import router as user_router

from endpoints.admin import router as admin_router
from endpoints.admin_farm_manager import router as farm_manager_router
#from endpoints.admin_user_manager import router as user_manager_router
from endpoints.admin_monitor_printer_dashboard import router as monitor_printer_router
from endpoints.admin_monitor_global_dashboard import router as monitor_global_router
from endpoints.admin_robot_arm_dashboard import router as robot_arm_router
#from endpoints.start_printing import router as start_printing_router
from endpoints.admin_queue_manager import router as queue_router
from endpoints.admin_db_viewer import router as db_viewer_router
# Viewer
from endpoints.model_viewer import router as model_viewer_router
#from endpoints.printer_queue_agenda import router as printer_queue_agenda_router
#from endpoints.printer_graph_data import router as printer_graph_data_router


from endpoints.start_printing import router as start_printing_router
import httpx
from common.backend_common.step_logging import configure_step_logging
from common.backend_common.trace_middleware import TraceIdMiddleware, UserIdMiddleware

configure_step_logging(Path(__file__).resolve().parent / "logs" / "log_steps.jsonl")

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from common.backend_common.db import ensure_job_schedule_columns
    await ensure_job_schedule_columns()
    async with httpx.AsyncClient(timeout=FRONTEND_HTTPX_TIMEOUT) as client:
        app.state.http_client = client
        yield  # cleanup happens automatically


app = FastAPI(title="Fablab Frontend", lifespan=lifespan)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.add_middleware(UserIdMiddleware)
app.add_middleware(SessionMiddleware, secret_key="<thedata>", max_age=60 * 60 * 24 * 7)
# Outermost: one trace id per request (ContextVar + X-Trace-ID on responses)
app.add_middleware(TraceIdMiddleware)
#app.include_router(test_router) # Just to test
app.include_router(home_router) # Basic home router
app.include_router(auth_router) # Router to login/register
app.include_router(user_router) # Router for user profile
#app.include_router(start_printing_router)

app.include_router(admin_router) # /admin
app.include_router(farm_manager_router) # /admin/farm_manager
#app.include_router(user_manager_router) # /admin/user_manager
app.include_router(monitor_printer_router) # /admin/monitor_printer_page
app.include_router(monitor_global_router) # /admin/monitor_global_page
app.include_router(robot_arm_router) # /admin/robot_arm_dashboard
app.include_router(queue_router) # /admin/tools/queue-manager
app.include_router(db_viewer_router) # admin/tools/db-viewer
# STL/G-code viewer
app.include_router(model_viewer_router)
#app.include_router(printer_queue_agenda_router) # /admin/printer_queue_agenda
#app.include_router(printer_graph_data_router) # /admin/printer_graph_data

app.include_router(start_printing_router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True, log_level="info", access_log=True)
