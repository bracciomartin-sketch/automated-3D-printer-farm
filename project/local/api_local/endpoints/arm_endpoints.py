from __future__ import annotations

# Flow logging

from utils.flow_log import flow, ok, err, warn, flow_end

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from config import get_httpx_client
from utils.localapi_functions import send_error_cleanup, send_complete_cleanup

router = APIRouter(prefix="/arm", tags=["arm"])


@router.get("/status")
async def arm_status(request: Request) -> dict:
    flow("ACTION", "==========Arm Status==========")
    ok("LocalAPI", "arm-status RECEIVED from Cloud")
    
    local_api = request.app.state.local_api
    if local_api.robot_arm is None:
        return {"status": "offline", "error": "No robot arm configured"}
    try:
        client = await get_httpx_client()
        data = await local_api.robot_arm.status(client)
        ok("LocalAPI", "arm-status SUCCESS", data=data)
        flow_end("ACTION", "==========Arm Status==========")
        return {"status": "ok", "data": data}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


class ErrorCleanupBody(BaseModel):
    cleanup_id: int
    error_code: int
    error_message: str


@router.post("/error_cleanup")
async def error_cleanup(request: Request, body: ErrorCleanupBody):
    flow("ACTION", "==========Error Cleanup==========")
    ok("LocalAPI", "error-cleanup RECEIVED from Cloud", cleanup_id=body.cleanup_id, error_code=body.error_code, error_message=body.error_message)
    try:
        await send_error_cleanup(body.cleanup_id, body.error_code, body.error_message)
    except Exception as e:
        return {"message": "Error sending error cleanup", "status": "error"}
    ok("LocalAPI", "error-cleanup SUCCESS", cleanup_id=body.cleanup_id, error_code=body.error_code, error_message=body.error_message)
    flow_end("ACTION", "==========Error Cleanup==========")
    return {"message": "Error cleanup", "status": "success"}


class CompleteCleanupBody(BaseModel):
    cleanup_id: int
    stock_position: str


@router.post("/complete_cleanup")
async def complete_cleanup(request: Request, body: CompleteCleanupBody):
    flow("ACTION", "==========Complete Cleanup==========")
    ok("LocalAPI", "complete-cleanup RECEIVED from Cloud", cleanup_id=body.cleanup_id, stock_position=body.stock_position)
    try:
        await send_complete_cleanup(body.cleanup_id, body.stock_position)
    except Exception as e:
        return {"message": "Error sending complete cleanup", "status": "error"}
    ok("LocalAPI", "complete-cleanup SUCCESS", cleanup_id=body.cleanup_id, stock_position=body.stock_position)
    flow_end("ACTION", "==========Complete Cleanup==========")
    return {"message": "Complete cleanup", "status": "success"}