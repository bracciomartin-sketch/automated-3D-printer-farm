from fastapi import APIRouter, Request, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from urllib.parse import quote, urlencode

from config import get_async_session, templates
import utils.funct_database as DB_fnct
from common.backend_common.custom_exceptions import AppError
from common.backend_common.flow_log import err

router = APIRouter(prefix="/user")

@router.get("/profile", response_class=HTMLResponse)
async def user_profile(request: Request, db_session: AsyncSession = Depends(get_async_session)):
    user_session = request.session.get("user")
    if not user_session:
        return RedirectResponse("/auth/login")

    user_id = user_session.get("id") or user_session.get("user_id")
    user_email = user_session.get("email")

    try:
        # Fetch the user profile data using funct_database function
        profile_data = await DB_fnct.get_user_profile_data(
            user_id=user_id, 
            user_email=user_email, 
            db_session=db_session
        )
    except AppError as e:
        if getattr(e, "error_code", "") == "DB_USER_NOT_FOUND":
            err(
                "PROFILE",
                "Session user not in database; requiring login",
                user_id=user_id,
                user_email=user_email,
                trace_id=getattr(e, "trace_id", ""),
            )
            request.session.clear()
            params = {
                "popup": "1",
                "popup_type": "error",
                "popup_message": "Your session is no longer valid. Please log in again.",
                "popup_code": "DB_USER_NOT_FOUND",
            }
            if getattr(e, "trace_id", None):
                params["popup_trace_id"] = e.trace_id
            return RedirectResponse(
                url=f"/auth/login?{urlencode(params, quote_via=quote)}",
                status_code=302,
            )
        params = {
            "message": getattr(e, "error_message", str(e)),
            "code": getattr(e, "status_code", 500),
            "trace_id": getattr(e, "trace_id", "")
        }
        return RedirectResponse(
            url=f"/error?{urlencode(params, quote_via=quote)}",
            status_code=302
        )
    except Exception as e:
        params = {
            "message": "An unexpected error occurred while fetching your profile",
            "code": 500
        }
        return RedirectResponse(
            url=f"/error?{urlencode(params, quote_via=quote)}",
            status_code=302
        )

    # Compile the final context with the fetched data
    context = {
        "request": request,
        "user": user_session,
        "user_info": profile_data["user_info"],
        "stats": profile_data["stats"],
        "completed_jobs": profile_data["completed_jobs"],
        "pending_jobs": profile_data["pending_jobs"]
    }

    return templates.TemplateResponse("user.html", context)
