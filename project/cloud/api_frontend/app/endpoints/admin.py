
# app/routers/admin.py
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.encoders import jsonable_encoder
from fastapi.templating import Jinja2Templates
from typing import List

#from models.database import LocalAPI, Printer, User, Job, File, Filament
from models.web import GlobalDashboardLocalAPI, GlobalDashboardPrinter, PrinterDashboard, PrinterDashboard_ONE, PrinterDashboard_Job, PrinterDashboard_File
#from models.localapi import Data_1sec, ConnectionStatus, PrinterForLocalAPI

templates = Jinja2Templates(directory="templates")
router = APIRouter(prefix="/admin")


@router.get("/tools")
def admin_tools(request: Request):
    user = request.session.get("user")
    return templates.TemplateResponse("tools.html", {"request": request, "user": user})


