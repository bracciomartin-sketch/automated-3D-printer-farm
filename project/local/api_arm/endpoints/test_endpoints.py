# UNUSED in production: Test endpoints for simulating error_cleanup/complete_cleanup without robot.
from __future__ import annotations

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from utils.localapi_functions import send_error_cleanup, send_complete_cleanup
router = APIRouter(prefix="/test", tags=["test"])


class ErrorCleanupBody(BaseModel):
    error_code: int
    
@router.post("/error_cleanup")  
async def clear_printer(request: Request, body: ErrorCleanupBody):
    # WHat errors are possible? 
    # 
    if body.error_code == 1:
        error_message = "ARM not responding"
    elif body.error_code == 2:
        error_message = "Impossible to remove object from printer"
    elif body.error_code == 3:
        error_message = "Impossible to remove object from stock"
    else:
        error_message = "Unknown error"
        return {"message": "Unknown error code  ", "status": "error"}
    
    #error_msg = {"error_code": 1, "error_message": "ARM not responding"}
    #error_msg = {"error_code": 2, "error_message": "Impossible to remove object from printer"}
    #error_msg = {"error_code": 3, "error_message": "Impossible to remove object from stock"}
    
    try:
        response = await send_error_cleanup(body.error_code, error_message)
        if response.status_code == 200:
            return {"message": "Error cleanup request received", "status": "success"}
        else:
            return {"message": "Error sending error cleanup", "status": "error"}
    except Exception as e:
        return {"message": "Error sending error cleanup", "status": "error"}
    

class CompleteCleanupBody(BaseModel):
    cleanup_id: int
    status: str
    stock_position: str # WHere the ARM has stored the object

@router.post("/complete_cleanup")  
async def complete_cleanup(request: Request, body: CompleteCleanupBody):
    try:
        response = await send_complete_cleanup(body.cleanup_id, body.stock_position)
        if response.status_code == 200:
            return {"message": "Complete cleanup request received", "status": "success"}
        else:
            return {"message": "Error sending complete cleanup", "status": "error"}
    except Exception as e:
        return {"message": "Error sending complete cleanup", "status": "error"}
