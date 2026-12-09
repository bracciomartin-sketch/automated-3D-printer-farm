from fastapi import APIRouter, Request, Depends, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession
from common.backend_common.api_error_handler_v2 import _trace_id
from common.backend_common.flow_log import ok, err
import utils.funct_database as DB_fnct
import common.backend_common.database_functions as Com_DB_fnct
import utils.funct_queue as Queue_fnct
from config import get_async_session
from urllib.parse import quote
from common.backend_common.custom_exceptions import AppError
templates = Jinja2Templates(directory="templates")
router = APIRouter(prefix="/admin/robot_arm_dashboard")

@router.get("/{localapi_id}/{arm_id}",
            responses={
                200: {"description": "Robot Arm dashboard page"},
                409: {"description": "Forbidden role access"},
                505: {"description": "Internal server error"},
            })
async def robot_arm_dashboard(request: Request, localapi_id: int, arm_id: int, db_session: AsyncSession = Depends(get_async_session)):
    try:
        trace_id = _trace_id(trace_id=None)
    except Exception as e:
        err("F->P", "robot_arm_dashboard FAILED to get trace id", localapi_id=localapi_id, arm_id=arm_id, error=str(e))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote(str(e))}", status_code=302)
        
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)
    except Exception as e:
        err("F->P", "robot_arm_dashboard FAILED to get user", localapi_id=localapi_id, arm_id=arm_id, error=str(e))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote(str(e))}&trace_id={trace_id}", status_code=302)
        
    try:
        # Get arm details
        data = await DB_fnct.get_robot_arm_dashboard_data(arm_id, db_session)
        if not data:
            return RedirectResponse(f"/admin/global_dashboard/v4?error={quote('Robot Arm not found')}&trace_id={trace_id}", status_code=302)
        
        return templates.TemplateResponse("robot_arm_dashboard.html", {
            "request": request,
            "user": user,
            "arm": data["arm"],
            "queued_tasks": data["queued_tasks"],
            "history_tasks": data["history_tasks"],
            "localapi_id": localapi_id
        }, status_code=200)
    except Exception as e:
        err("F->P", "robot_arm_dashboard FAILED", localapi_id=localapi_id, arm_id=arm_id, error=str(e))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote(str(e))}&trace_id={trace_id}", status_code=302)

@router.post('/unblock_arm/{localapi_id}/{arm_id}')
async def unblock_arm_endpoint(request: Request, localapi_id: int, arm_id: int, db_session: AsyncSession = Depends(get_async_session)):
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})

    try:
        # Get localapi_ip
        localapi_row = await Com_DB_fnct.get_localapi_by_id(localapi_id, db_session)

            
        success = await Queue_fnct.unblock_arm_queue(arm_id, localapi_row.localapi_ip, localapi_id)
        if not success:
            return RedirectResponse(
                f"/admin/robot_arm_dashboard/{localapi_id}/{arm_id}?error={quote('Failed to unblock arm in Queue API')}&trace_id={trace_id}",
                status_code=302,
            )
    except AppError as e:
        err("APPERROR", "unblock_arm queue error", arm_id=arm_id, error=str(e))
        print("Error message:", str(e))
        print("Error code:", e.error_code)
        print("Error type:", e.error_type)
        print("Error status code:", e.status_code)
        return RedirectResponse(
            f"/admin/robot_arm_dashboard/{localapi_id}/{arm_id}?error={quote(f'Queue error while unblocking arm: {str(e)}')}&trace_id={trace_id}",
            status_code=302,
        )
    except Exception as exc:
        print("Error message:", str(e))
        err("EXCEPTION", "unblock_arm queue error", arm_id=arm_id, error=str(exc))
        return RedirectResponse(
            f"/admin/robot_arm_dashboard/{localapi_id}/{arm_id}?error={quote(f'Queue error while unblocking arm: {str(exc)}')}&trace_id={trace_id}",
            status_code=302,
        )

    return RedirectResponse(f"/admin/robot_arm_dashboard/{localapi_id}/{arm_id}?success={quote('Arm unblocked and queue resumed successfully')}", status_code=302)
