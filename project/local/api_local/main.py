from __future__ import annotations

# PIP libs
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException

#
import asyncio
import json
import secrets
from contextlib import asynccontextmanager

# App Specific
from config import (
    API_HOST,
    API_PORT,
    API_RELOAD,
    LOCAL_API_API_KEY,
    REQUIRE_WIREGUARD,
    close_httpx_client,
    ARM_API_IP,
    ARM_API_PORT,
    ARM_API_KEY,
)
from endpoints.command_endpoints import router as commands_router, frontend_router
from endpoints.system_endpoints import router as system_router
from endpoints.leoplugin_endpoints import router as leoplugin_router
from endpoints.arm_endpoints import router as arm_router
from endpoints.telemetry_endpoints import router as telemetry_router
# from endpoints.test_endpoints import router as test_router  # UNUSED: test_endpoints.txt exists, .py not present
from utils.initiation import get_wireguard_info, setup_local_api, print_localapi_setup
from utils.system_objects import LocalAPI, RobotArm
from utils.telemetry_service import run_telemetry_loop
from utils.step_logging import configure_step_logging
from utils.trace_middleware import TraceIdMiddleware

# Custom Common
configure_step_logging(
    Path(__file__).resolve().parent / "logs" / "flow_steps.jsonl",
    default_service="LocalAPI",
)


async def verify_api_key(x_api_key: str | None = Header(default=None, alias="X-Api-Key")) -> None:
    if not LOCAL_API_API_KEY:
        return
    if not x_api_key or not secrets.compare_digest(x_api_key, LOCAL_API_API_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


# ---------------- lifespan ----------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    vpn_info = get_wireguard_info()

    if REQUIRE_WIREGUARD and not vpn_info.get("active", False):
        raise RuntimeError(
            "WireGuard VPN is not active. Start WireGuard tunnel before launching Local API."
        )
        
    local_api = LocalAPI()
    robot_arm = RobotArm(ip=ARM_API_IP, port=ARM_API_PORT, api_key=ARM_API_KEY)
    local_api.add_robot_arm(robot_arm)
    app.state.local_api = local_api
    await setup_local_api(local_api)
    await print_localapi_setup(local_api)
    stop = asyncio.Event()
    telemetry_task = asyncio.create_task(run_telemetry_loop(local_api, stop))
    try:
        yield
    finally:
        stop.set()
        if telemetry_task:
            try:
                await telemetry_task
            except asyncio.CancelledError:
                pass
        await close_httpx_client()


app = FastAPI(dependencies=[Depends(verify_api_key)])
app.router.lifespan_context = lifespan
app.add_middleware(TraceIdMiddleware)

app.include_router(system_router)
app.include_router(commands_router)
app.include_router(frontend_router)
app.include_router(leoplugin_router)
app.include_router(arm_router)
app.include_router(telemetry_router)
#app.include_router(test_router)
if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host=API_HOST, port=API_PORT, reload=API_RELOAD, access_log=False)