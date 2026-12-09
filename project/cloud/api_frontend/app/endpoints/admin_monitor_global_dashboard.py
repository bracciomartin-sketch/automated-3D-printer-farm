
# app/routers/admin.py
from fastapi import APIRouter, Request, Depends
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from typing import List
from starlette.status import HTTP_302_FOUND
from common.backend_common.tables import LocalAPI, Printer, PrinterModel, Raspberry
import json 
from common.backend_common.api_error_handler_v2 import _trace_id
#from models.localapi import Data_1sec, ConnectionStatus, PrinterForLocalAPI
import utils.funct_database as DB_fnct


from sqlalchemy.ext.asyncio import AsyncSession
from config import get_async_session 
templates = Jinja2Templates(directory="templates")
router = APIRouter(prefix="/admin/global_dashboard")


# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================


"""@router.get("", 
            responses={
                200: {"description": "Global dashboard page"},
                409: {"description": "Forbidden role access"},
                505: {"description": "Internal server error"},
            })
async def global_dashboard(request: Request,db_session: AsyncSession = Depends(get_async_session)):
    # verifies admin properties
    try: 
        # 1. Verify if the user is an admin
        user = request.session.get("user")  
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)

        # Fetches data needed to render html page
        items = await FRONTEND_dbfunctions.get_global_dashboard_web_data_v2(db_session)
        # Ensure items is always a list (even if empty) to avoid template iteration errors
        if items is None:
            items = []
        print("items of global_dashboard", items)
        print_json_with_indent(items)
        #print("strop")
        return templates.TemplateResponse("global_dashboard_v2.html", {
            "request": request, "user": user, "items": items
        }, status_code=200)
    except Exception as e:
        import traceback
        traceback.print_exc()
        user = request.session.get("user")
        return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=505)
"""
@router.get("/v4",
            responses={
                200: {"description": "Global dashboard v4 page"},
                409: {"description": "Forbidden role access"},
                505: {"description": "Internal server error"},
            })
async def global_dashboard_v4(request: Request, db_session: AsyncSession = Depends(get_async_session)):
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)

        items = await DB_fnct.get_global_dashboard_web_data_v2(db_session)
        if items is None:
            items = []
        return templates.TemplateResponse("global_dashboard_v4.html", {
            "request": request, "user": user, "items": items
        }, status_code=200)
    except Exception as e:
        import traceback
        traceback.print_exc()
        user = request.session.get("user")
        return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=505)


@router.get("/get_data",
            responses={
                200: {"description": "Global dashboard data"},
                409: {"description": "Forbidden role access"},
                505: {"description": "Internal server error"},
            })
async def get_global_dashboard_data(request: Request, db_session: AsyncSession = Depends(get_async_session)) :
    """
    Fetches all LocalAPI and Printer data for the global dashboard.
    """
    try:
        # 1. Verify if the user is an admin
        user = request.session.get("user")  
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)
        
        data = await DB_fnct.get_global_dashboard_web_data_v2(db_session)
        if data is None:
            data = []
        # Convert ORM to JSON-safe dicts to avoid RecursionError from circular refs
        json_data = DB_fnct._global_dashboard_orm_to_json(data)
        return JSONResponse(content=json_data)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=505)