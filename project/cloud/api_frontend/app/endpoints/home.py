# app/routers/home.py
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from sqlalchemy.ext.asyncio import AsyncSession
from config import get_async_session
from fastapi import Depends
from fastapi.encoders import jsonable_encoder
import common.backend_common.database_functions as Com_DB_fnct


from config import templates
router = APIRouter()

@router.get("/", response_class=HTMLResponse)
async def home(request: Request, db_session: AsyncSession = Depends(get_async_session)):
    try:
        user = request.session.get("user")
        #available_printers = await dbapp.get_all_available_printers(db_session)        
        
        
        # First, let's see what LocalAPIs exist
        
        
        # Now check the hierarchy queries
        """system_hierarchy = await Com_DB_fnct.get_all_system_hierarchy(db_session)
        
        all_localapis = await Com_DB_fnct.get_all_localapis(db_session)
        # Pretty-print hierarchy as JSON for easier inspection
        try:
            import json
            encoded = jsonable_encoder(system_hierarchy)
        except Exception as json_err:
            pass
        
        # Check for each LocalAPI ID
        if all_localapis:
            for localapi in all_localapis:
                localapi_id = localapi.get("localapi_id")
                if localapi_id:
                    localapi_hierarchy = await Com_DB_fnct.get_all_from_localapi(db_session, localapi_id)
        else:
            pass"""
        
        
        #print("Available printers", available_printers)
        return templates.TemplateResponse("home.html", {"request": request, "user": user})
    except Exception as e:
        import traceback
        traceback.print_exc()
        return templates.TemplateResponse("home.html", {"request": request, "user": user})



@router.get("/error", response_class=HTMLResponse)
async def error_page(
    request: Request,
    message: str = "An error occurred",
    code: int = 500,
    trace_id: Optional[str] = None,
):
    """Renders error_page.html with error info. Redirect here from other pages:
    RedirectResponse(/error?message=...&code=500&trace_id=...)
    """
    user = request.session.get("user")
    error = {
        "code": code,
        "message": message,
        "trace_id": trace_id or "---",
        "datetime": datetime.now(timezone.utc).isoformat(),
    }
    # This route exists; keep HTTP 200 so logs/proxies don't treat /error as missing.
    # The original failure code is shown on the page.
    return templates.TemplateResponse(
        "error_page.html",
        {"request": request, "user": user, "error": error},
        status_code=200,
    )
