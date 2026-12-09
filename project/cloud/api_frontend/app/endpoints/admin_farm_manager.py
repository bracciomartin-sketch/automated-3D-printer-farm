# App Specific
from curses import def_prog_mode
from config import get_async_session, templates, AsyncSessionLocal
import utils.funct_database as FRONTEND_dbfunctions
import utils.serv_farm_manager as FarmManager_fnct

# Common
from common.backend_common.flow_log import flow, ok
from common.backend_common.custom_exceptions import AppError, APIError, DBError, WorkflowError
from common.backend_common.step_logging import log_step, log_error
from common.backend_common.trace_context import get_current_trace_id
# PIP libs
from fastapi import APIRouter, Request, Depends
from fastapi.responses import RedirectResponse
from starlette.status import HTTP_302_FOUND, HTTP_200_OK
from sqlalchemy.ext.asyncio import AsyncSession
from urllib.parse import quote, urlencode
from datetime import datetime, timezone
router = APIRouter(prefix="/admin/tools/farm-manager")

# UNUSED (auto-commented): get_web_page_data
# async def get_web_page_data():
    # async with AsyncSessionLocal() as session:
        # buf_items = await FRONTEND_dbfunctions.get_farm_manager_web_data(session) 
        # items = buf_items
    # return items

def _redirect_to_home(request: Request, user: dict):
    return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)




async def _redirect_with_result(request: Request, result: dict) -> RedirectResponse:
    redirect_url = result.get("redirect_url")
    status_code = result.get("status_code", HTTP_302_FOUND)
    if redirect_url:
        return RedirectResponse(redirect_url, status_code=status_code)
    status = result.get("status", "success")
    message = result.get("message", "")
    if message:
        return RedirectResponse(
            f"/admin/tools/farm-manager?{status}={quote(message)}",
            status_code=status_code,
        )
    return RedirectResponse("/admin/tools/farm-manager", status_code=status_code)
    
def _format_app_error_message(e: AppError) -> str:
    error_info = e.to_return_info()
    error_message = error_info.get("error_message") or "Unknown error"
    trace_id = error_info.get("trace_id") or ""
    timestamp = error_info.get("timestamp") or ""
    parts = [f"Error: {error_message}"]
    if trace_id:
        parts.append(f"Trace ID: {trace_id}")
    if timestamp:
        parts.append(f"Time: {timestamp}")
    return " | ".join(parts)

async def _redirect_app_error(request: Request, e: AppError) -> RedirectResponse:
    message = _format_app_error_message(e)
    return await _redirect_with_result(
        request,
        {"status": "error", "message": message, "status_code": HTTP_302_FOUND},
    )


def _redirect_exception(exc: Exception, status_code: int = 505) -> RedirectResponse:
    print("EXCEPTION ENDPOINT")
    print(exc)
    params = {
        "message": str(exc),
        "code": status_code,
        "trace_id": get_current_trace_id() or "",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return RedirectResponse(
        url=f"/error?{urlencode(params, quote_via=quote)}",
        status_code=HTTP_302_FOUND,
    )





@router.get("",
            responses={
                200: {"description": "Farm manager page"},
                409: {"description": "Forbidden role access"},
                505: {"description": "Internal server error"},
            })
async def tools_manage_farm(request: Request,session: AsyncSession = Depends(get_async_session)) :
    try:
        # 1. Check ADMIN properties
        user = request.session.get("user")  
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)

        # 2. Fetches data needed to render html page
        items = await FRONTEND_dbfunctions.get_farm_manager_web_data(session)
        if items is None:
            items = []
        #encoded = jsonable_encoder(items)
        #print("ITEMS", json.dumps(encoded, indent=2, default=str))
        
        # 3. Render the html page
        return templates.TemplateResponse(
            "tools_farm_manager_v2.html",
            {
                "request": request,
                "user": user,
                "items": items, 
                "error": None,
            },
            status_code=HTTP_200_OK,
        )
    except Exception as e:
        import traceback
        traceback.print_exc()
        return _redirect_exception(e)


@router.post("/add-localapi",
             responses={
                302: {"description": "LocalAPI added successfully"},
                303: {"description": "LocalAPI added successfully, but not connected"},
                409: {"description": "Forbidden role access"},
                410: {"description": "Body not correctly formatted"},
                412: {"description": "LocalAPI already exists"},
                505: {"description": "Internal server error"}})
async def add_localapi(request: Request):

    await log_step(step="add localapi", message="Starting add localapi")
    #1. Check admin properties   
    try:
        user = request.session.get("user")
        if not user or user.get("type") != 'admin':
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)
        await log_step(step="verify admin type", success_code="OK", message="User is admin")
        
        # test to raise an exception
        #first = "hey"
        #second = 1
        #third = first + second
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    

    #2.2 Validate required form fields exist and are not empty
    try:
        form_data = await request.form()
        localapi_name = form_data["localapi_name"]
        localapi_ip = form_data["localapi_ip"] 
        localapi_port = int(form_data["localapi_port"])
        await log_step(step="get form data localapi", success_code="OK", message="Form data validated")
        if not localapi_name or not localapi_ip or not localapi_port:
            await log_error(step="get form data localapi", success_code="ERR", message="Missing required fields")
            return RedirectResponse(f"/admin/tools/farm-manager?error={quote('Missing required fields')}", status_code=HTTP_302_FOUND)
    except Exception as e:
        await log_error(step="get form data localapi", success_code="ERR", message="Error validating form data", error=e)
        return _redirect_exception(e)
        
        
    try:
        result = await FarmManager_fnct.add_localapi_service(
        localapi_name=localapi_name,
        localapi_ip=localapi_ip,
        localapi_port=localapi_port,            )
        await log_step(step="add localapi", success_code="OK", message="LocalAPI added successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="add localapi", success_code="ERR", message="Error adding localapi", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="add localapi", success_code="ERR", message="Error adding localapi", error=e)
        return _redirect_exception(e)
        
@router.post("/delete-localapi",
             responses={
                302: {"description": "LocalAPI deleted successfully"},
                303: {"description": "LocalAPI deleted successfully, but LocalAPI not aware of the deletion"},
                409: {"description": "Forbidden role access"},
                411: {"description": "LocalAPI does not exist"},
                505: {"description": "Internal server error"},
            })
async def delete_localapi(request:Request,db_session: AsyncSession = Depends(get_async_session)):
    await log_step(step="delete localapi", message="Starting delete localapi")
    try:
        # 1. Check ADMIN properties
        user = request.session.get("user")
        if not user or user.get("type") != 'admin':
            log_error(step="verify admin type",success_code="WARN",message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", message="User is admin")
    except Exception as e:
        log_error(step="verify admin type", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
        
    # 2. Get the FORM data
    try: 
        form_data = await request.form()
        localapi_id = form_data["delete_localapi_id"]
        await log_step(step="get form data", message="Form data received")
    except Exception as e:
        log_error(step="get form data", message="Error getting form data", error=e)
        return _redirect_exception(e)
    
    
    try:
        result = await FarmManager_fnct.delete_localapi_service(
            localapi_id=localapi_id,
        )
        await log_step(step="delete localapi", message="LocalAPI deleted successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        print("APP ERROR ENDPOINT")
        await log_error(
                step="delete localapi",
                message=e.error_message,
                error=e,
            )
        return await _redirect_app_error(request, e)
    except Exception as e:
        print("EXCEPTION ENDPOINT")
        await log_error(
            step="delete localapi",
            message="Error deleting localapi",
            error=e,
        )
        return _redirect_exception(e)
@router.post("/add-raspberry",
             responses={
                302: {"description": "Raspberry added successfully"},
                409: {"description": "Forbidden role access"},
                410: {"description": "Missing required arguments"},
                412: {"description": "Raspberry already exists"},
                413: {"description": "LocalAPI does not exist"},
                505: {"description": "Internal server error"}})
async def add_raspberry(request: Request):
    #1. Check admin properties
    await log_step(step="add raspberry", message="Starting add raspberry")
    try: 
        user = request.session.get("user")
        if not user or user.get("type") != 'admin':
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", success_code="OK", message="User is admin")
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    #2. Get form data RASPBERRY
    try : 
        form_data = await request.form()
        raspberry_name = form_data.get("raspberry_name", "").strip()
        localapi_id_str = form_data.get("localapi_id_add_raspberry", "").strip()
        raspberry_ip = form_data.get("raspberry_ip", "").strip()
        localapi_id = int(localapi_id_str)
        if not raspberry_name or not localapi_id_str or not raspberry_ip:
            await log_error(step="get form data raspberry", success_code="ERR", message="Missing required fields")
            return RedirectResponse(f"/admin/tools/farm-manager?error={quote('Missing required fields')}", status_code=410)
        await log_step(step="get form data raspberry", success_code="OK", message="Form data validated")
    except Exception as e:
        await log_error(step="get form data raspberry", success_code="ERR", message="Error getting form data", error=e)
        return _redirect_exception(e)

    try:
        result = await FarmManager_fnct.add_raspberry_service(
            raspberry_name=raspberry_name,
            raspberry_ip=raspberry_ip,
            localapi_id=localapi_id )
        await log_step(step="add raspberry", success_code="OK", message="Raspberry added successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        print("APP ERROR ENDPOINT")
        await log_error(step="add raspberry", success_code="ERR", message="Error adding raspberry", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        print("EXCEPTION ENDPOINT")
        await log_error(step="add raspberry", success_code="ERR", message="Error adding raspberry", error=e)
        return _redirect_exception(e)

@router.post("/delete-raspberry",
             responses={
                302: {"description": "Raspberry deleted successfully"},
                409: {"description": "Forbidden role access"},
                411: {"description": "Raspberry does not exist"},
                505: {"description": "Internal server error"},
            })
async def delete_raspberry(request:Request):
    flow("ACTION", "==========Delete Raspberry==========")
    await log_step(step="delete raspberry", message="Starting delete raspberry")
    #1. Check ADMIN properties
    try:
        user = request.session.get("user")
        if not user or user.get("type") != 'admin':
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", message="User is admin")
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    
    #2. Get the FORM data
    try:
        form_data = await request.form()
        raspberry_id = int(form_data["delete_raspberry_id"])
        await log_step(step="get form data", message="Raspberry ID: {raspberry_id}")
    except Exception as e:
        await log_error(step="get form data", success_code="ERR", message="Error getting raspberry form data", error=e)
        return _redirect_exception(e)

    try:
        result = await FarmManager_fnct.delete_raspberry_service(
            raspberry_id=raspberry_id
        )
        await log_step(step="delete raspberry", message="Raspberry deleted successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="delete raspberry", success_code="ERR", message="Error deleting raspberry", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="delete raspberry", success_code="ERR", message="Error deleting raspberry", error=e)
        return _redirect_exception(e)

@router.post("/add-robot-arm",
             responses={
                302: {"description": "Robot arm added successfully"},
                409: {"description": "Forbidden role access"},
                410: {"description": "Missing required arguments"},
                412: {"description": "LocalAPI already has a robot arm"},
                505: {"description": "Internal server error"},
            })
async def add_robot_arm(request: Request):
    await log_step(step="add robot arm", message="Starting add robot arm")
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", success_code="OK", message="User is admin")
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    try:
        form_data = await request.form()
        localapi_id_str = form_data.get("localapi_id_add_robot_arm", "").strip()
        arm_port_str = form_data.get("robot_arm_port", "").strip()
        localapi_id = int(localapi_id_str)
        arm_port = int(arm_port_str)
        if not localapi_id_str or not arm_port_str:
            await log_error(step="get form data robot arm", success_code="ERR", message="Missing required fields")
            return RedirectResponse(
                f"/admin/tools/farm-manager?error={quote('Missing required fields')}",
                status_code=410,
            )
        await log_step(step="get form data robot arm", success_code="OK", message="Form data validated")
    except Exception as e:
        await log_error(step="get form data robot arm", success_code="ERR", message="Error getting form data", error=e)
        return _redirect_exception(e)
    try:
        result = await FarmManager_fnct.add_robot_arm_service(
            localapi_id=localapi_id,
            arm_port=arm_port   )
        await log_step(step="add robot arm", success_code="OK", message="Robot arm added successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="add robot arm", success_code="ERR", message="Error adding robot arm", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="add robot arm", success_code="ERR", message="Error adding robot arm", error=e)
        return _redirect_exception(e)

@router.post("/add-octoprint",
             responses={
                302: {"description": "OctoPrint added successfully"},
                409: {"description": "Forbidden role access"},
                410: {"description": "Missing required arguments"},
                411: {"description": "OctoPrint already exists"},
                412: {"description": "Items conflict"},
                505: {"description": "Internal server error"},
            })
async def add_octoprint(request: Request):
    await log_step(step="add octoprint", message="Starting add octoprint")

    # 1. Check ADMIN properties
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            await log_error(step="add octoprint", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)

    #2. Get the FORM data
    try:
        form_data = await request.form()
        octoprint_name = form_data["octoprint_name"]
        octoprint_port = int(form_data["octoprint_port"])
        octoprint_api_key = form_data["octoprint_api_key"]
        #localapi_id = form_data["localapi_id_add_octoprint"]
        raspberry_id = form_data["raspberry_id_add_octoprint"]

        if not octoprint_name or not octoprint_port or not octoprint_api_key  or not raspberry_id:
            await log_error(step="get form data octoprint", success_code="ERR", message="Missing required fields")
            return RedirectResponse(
                f"/admin/tools/farm-manager?error={quote('Missing required fields')}",
                status_code=HTTP_302_FOUND,
            )    
        await log_step(step="get form data octoprint", success_code="OK", message="Form data validated")
    except Exception as e:
        await log_error(step="get form data octoprint", success_code="ERR", message="Error getting OctoPrint form data", error=e)
        return _redirect_exception(e)
    try:
        result = await FarmManager_fnct.add_octoprint_service(
            octoprint_name=octoprint_name,
            octoprint_port=octoprint_port,
            octoprint_api_key=octoprint_api_key,
            raspberry_id=raspberry_id,
        )
        await log_step(step="add octoprint", success_code="OK", message="OctoPrint added successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="add octoprint", success_code="ERR", message="Error adding OctoPrint", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="add octoprint", success_code="ERR", message="Error adding OctoPrint", error=e)
        return _redirect_exception(e)

@router.post("/add-printer",
             responses={
                302: {"description": "Printer added successfully"},
                409: {"description": "Forbidden role access"},
                410: {"description": "Missing required arguments"},
                411: {"description": "Printer already exists"},
                412: {"description": "Items conflict"},
                505: {"description": "Internal server error"},
            })
async def add_printer(request: Request,):
    await log_step(step="add printer", message="Starting add printer")
    #1. Check ADMIN properties
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", success_code="OK", message="User is admin")
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)

    #2. Get the FORM data
    try:
        form_data = await request.form()
        octoprint_id = form_data["octoprint_id_add_printer"]
        printer_name = form_data["printer_name"]
        serial_port = form_data["serial_port"]
        baudrate = form_data["baudrate"]
        model_id = form_data["printer_model_id"]
        printer_position = str(form_data["printer_position"]).strip()

        if not octoprint_id or not printer_name or not serial_port or not baudrate or not model_id or not printer_position:
            await log_error(step="get form data printer", success_code="ERR", message="Missing required fields")
            return RedirectResponse(
                f"/admin/tools/farm-manager?error={quote('Missing required fields')}",
                status_code=HTTP_302_FOUND,
            )
        await log_step(step="get form data printer", success_code="OK", message="Form data validated")
    except Exception as e:
        await log_error(step="get form data printer", success_code="ERR", message="Error getting printer form data", error=e)
        return _redirect_exception(e)
    try:
        result = await FarmManager_fnct.add_printer_service(
            octoprint_id=octoprint_id,
            printer_name=printer_name,
            serial_port=serial_port,
            baudrate=int(baudrate),
            model_id=model_id,
            printer_position=printer_position,
        )
        await log_step(step="add printer", success_code="OK", message="Printer added successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="add printer", success_code="ERR", message="Error adding printer", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        print("error", e)
        await log_error(step="add printer", success_code="ERR", message="Error adding printer", error=e)
        return _redirect_exception(e)

@router.post("/add-printer-model",
             responses={
                302: {"description": "Printer model added successfully"},
                409: {"description": "Forbidden role access"},
                410: {"description": "Missing required arguments"},
                411: {"description": "Printer model already exists"},
                505: {"description": "Internal server error"}
            })
async def add_printer_model(request: Request,db_session: AsyncSession = Depends(get_async_session)):
    await log_step(step="add printer model", message="Starting add printer model")
    try:
        # 1. Check ADMIN properties
        user = request.session.get("user")
        if not user or user.get("type") != 'admin':
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", success_code="OK", message="User is admin")
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    
    try:
        # 2. Get form data PRINTER MODEL
        form_data = await request.form()
        name = form_data["printer_model_name"]
        max_x = form_data["max_x"]
        max_y = form_data["max_y"]
        max_z = form_data["max_z"]
        max_bed_temperature = form_data["max_bed_temperature"]
        max_extuder_temperature = form_data["max_extuder_temperature"]

        # 3. Validate required form fields exist and are not empty
        if not name or not max_x or not max_y or not max_z or not max_bed_temperature or not max_extuder_temperature:
            await log_error(step="get form data printer model", success_code="ERR", message="Missing required fields")
            return RedirectResponse(f"/admin/tools/farm-manager?error={quote('Missing required fields')}", status_code=HTTP_302_FOUND)
        await log_step(step="get form data printer model", success_code="OK", message="Form data validated")
    except Exception as e:
        await log_error(step="get form data printer model", success_code="ERR", message="Error getting form data", error=e)
        return _redirect_exception(e)
    
    try:    
        result = await FarmManager_fnct.add_printer_model_service(
            name=name,
            max_x=max_x,
            max_y=max_y,
            max_z=max_z,
            max_bed_temperature=max_bed_temperature,
            max_extuder_temperature=max_extuder_temperature,
        )
        await log_step(step="add printer model", success_code="OK", message="Printer model added successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="add printer model", success_code="ERR", message="Error adding printer model", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="add printer model", success_code="ERR", message="Error adding printer model", error=e)
        return _redirect_exception(e)

@router.post("/add-filament",
             responses={
                302: {"description": "Filament added successfully"},
                409: {"description": "Forbidden role access"},
                410: {"description": "Missing required arguments"},
                411: {"description": "Filament already exists"},
                505: {"description": "Internal server error"},
            })
async def add_filament(request: Request):
    await log_step(step="add filament", message="Starting add filament")
    try:
        # 1. Check ADMIN properties
        user = request.session.get("user")
        if not user or user.get("type") != 'admin':
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", success_code="OK", message="User is admin")
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    try:
        form_data = await request.form()
        filament_name = form_data.get("filament_name", "").strip()
        extruder_temp_raw = form_data.get("filament_max_extruder_temp", "").strip()
        bed_temp_raw = form_data.get("filament_max_bed_temp", "").strip()
        await log_step(step="get form data filament", success_code="OK", message="Form data validated")
    except Exception as e:
        await log_error(step="get form data filament", success_code="ERR", message="Error getting form data", error=e)
        return _redirect_exception(e)
    
    try:    
        if not filament_name or not extruder_temp_raw or not bed_temp_raw:
            await log_error(step="add filament", success_code="ERR", message="Missing required fields")
            return RedirectResponse(f"/admin/tools/farm-manager?error={quote('Missing required fields')}", status_code=HTTP_302_FOUND)

        try:
            extruder_temp = float(extruder_temp_raw)
            bed_temp = float(bed_temp_raw)
        except ValueError:
            await log_error(step="add filament", success_code="ERR", message="Temperatures must be numbers")
            return RedirectResponse(f"/admin/tools/farm-manager?error={quote('Temperatures must be numbers')}", status_code=HTTP_302_FOUND)

    except Exception as e:
        await log_error(step="add filament", success_code="ERR", message="Error adding filament", error=e)
        return _redirect_exception(e)
    
    try:    
        result = await FarmManager_fnct.add_filament_service(
            filament_name=filament_name,
            extruder_temp=extruder_temp,
            bed_temp=bed_temp,
        )
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="add filament", success_code="ERR", message="Error adding filament", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="add filament", success_code="ERR", message="Error adding filament", error=e)
        return _redirect_exception(e)


@router.post("/add-filament-color",
             responses={
                302: {"description": "Filament color added successfully"},
                409: {"description": "Forbidden role access"},
                410: {"description": "Missing required arguments"},
                411: {"description": "Filament color already exists"},
                505: {"description": "Internal server error"},
            })
async def add_filament_color(request: Request):
    await log_step(step="add filament color", message="Starting add filament color")
    try:
        user = request.session.get("user")
        if not user or user.get("type") != 'admin':
            await log_error(step="add filament color", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
    except Exception as e:
        await log_error(step="add filament color", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    try:
        form_data = await request.form()
        color_name = form_data.get("filament_color_name", "").strip()

        if not color_name:
            await log_error(step="add filament color", success_code="ERR", message="Missing required fields")
            return RedirectResponse(f"/admin/tools/farm-manager?error={quote('Missing required fields')}", status_code=HTTP_302_FOUND)
        await log_step(step="get form data filament color", success_code="OK", message="Form data validated")
    except Exception as e:
        await log_error(step="add filament color", success_code="ERR", message="Error getting form data", error=e)
        return _redirect_exception(e)
    try:
        result = await FarmManager_fnct.add_filament_color_service(
            color_name=color_name,
        )
        await log_step(step="add filament color", success_code="OK", message="Filament color added successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="add filament color", success_code="ERR", message="Error adding filament color", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="add filament color", success_code="ERR", message="Error adding filament color", error=e)
        return _redirect_exception(e)


@router.post("/add-printer-filament",
             responses={
                302: {"description": "Printer filament assigned successfully"},
                409: {"description": "Forbidden role access"},
                410: {"description": "Missing required arguments"},
                411: {"description": "Printer does not exist"},
                505: {"description": "Internal server error"},
            })
@router.post("/add_printer_filament")
async def add_printer_filament(request: Request):
    await log_step(step="add printer filament", message="Starting add printer filament")
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)

    try:
        form_data = await request.form()
        octoprint_id = form_data.get("octoprint_id_add_filament", "").strip()
        filament_type_id = form_data.get("filament_type_id", "").strip()
        filament_color_id = form_data.get("filament_color", "").strip()
        filament_grams_raw = form_data.get("filament_grams_remaining", "").strip()
        use_filament_plugin = form_data.get("use_filament_plugin") == "1"

        if not octoprint_id or not filament_type_id or not filament_color_id:
            await log_error(step="get form data printer filament", success_code="ERR", message="Missing required fields")
            return RedirectResponse(
                f"/admin/tools/farm-manager?error={quote('Missing required fields')}",
                status_code=HTTP_302_FOUND,   
            )
        await log_step(step="get form data printer filament", success_code="OK", message="Form data validated")
    except Exception as e:
        await log_error(step="get form data printer filament", success_code="ERR", message="Error getting printer filament form data", error=e)
        return _redirect_exception(e)
    
    try:
        grams_value = None
        if not use_filament_plugin:
            if not filament_grams_raw:
                await log_error(step="get form data printer filament", success_code="ERR", message="Filament grams is required when plugin is not enabled")
                return RedirectResponse(
                    f"/admin/tools/farm-manager?error={quote('Filament grams is required when plugin is not enabled')}",
                    status_code=HTTP_302_FOUND,
                )
            try:
                grams_value = float(filament_grams_raw)
            except ValueError:
                await log_error(step="add printer filament", success_code="ERR", message="Filament grams must be a number", error=e)
                return RedirectResponse(
                    f"/admin/tools/farm-manager?error={quote('Filament grams must be a number')}",
                    status_code=HTTP_302_FOUND,
                )
    except Exception as e:
        await log_error(step="add printer filament", success_code="ERR", message="Error getting printer filament form data", error=e)
        return _redirect_exception(e)

    try:
        result = await FarmManager_fnct.add_printer_filament_service(
            octoprint_id=octoprint_id,
            filament_type_id=filament_type_id,
            filament_color_id=filament_color_id,
            grams_value=grams_value,
            use_filament_plugin=use_filament_plugin
        )
        await log_step(step="add printer filament", success_code="OK", message="Printer filament added successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="add printer filament", success_code="ERR", message="Error adding printer filament", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="add printer filament", success_code="ERR", message="Error adding printer filament", error=e)
        return _redirect_exception(e)

@router.post("/delete_printer_filament")
async def delete_printer_filament(request: Request, db_session: AsyncSession = Depends(get_async_session)):
    flow("ACTION", "==========Delete Printer Filament==========")
    await log_step(step="delete printer filament", message="Starting delete printer filament")
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            await log_error(step="delete printer filament", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)   
        await log_step(step="verify admin type", success_code="OK", message="User is admin")
    except Exception as e:
        await log_error(step="delete printer filament", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    try:
        form_data = await request.form()
        spool_id = int(str(form_data.get("delete_filament_spool_id", "")).strip())
        await log_step(step="delete printer filament", message="Spool ID: {spool_id}")
    except Exception as e:
        await log_error(step="delete printer filament", success_code="ERR", message="Error getting printer filament form data", error=e)
        return _redirect_exception(e)
    try:
        result = await FarmManager_fnct.delete_printer_filament_service(
            spool_id=spool_id,
        )
        await log_step(step="delete printer filament", success_code="OK", message="Printer filament deleted successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:   
        await log_error(step="delete printer filament", success_code="ERR", message="Error deleting printer filament", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="delete printer filament", success_code="ERR", message="Error deleting printer filament", error=e)
        return _redirect_exception(e)

@router.post("/delete-printer",
             responses={
                302: {"description": "Printer deleted successfully"},
                409: {"description": "Forbidden role access"},
                411: {"description": "Printer does not exist"},
                505: {"description": "Internal server error"},
            })
async def delete_printer(request:Request):
    await log_step(step="delete printer", message="Starting delete printer")
    # 1. Check ADMIN properties
    try: 
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", success_code="OK", message="User is admin")
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
        
        
    # 2. Get the FORM data
    try: 
        form_data = await request.form()
        
        printer_id = int(form_data["delete_printer_id"])
        
        await log_step(step="get form data printer", success_code="OK", message="Form data validated")
    except Exception as e:  
        await log_error(step="get form data printer", success_code="ERR", message="Error getting printer form data", error=e)
        return _redirect_exception(e)
        
    try:
        result = await FarmManager_fnct.delete_printer_service(
            printer_id=printer_id,
        )
        await log_step(step="delete printer", success_code="OK", message="Printer deleted successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="delete printer", success_code="ERR", message="Error deleting printer", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="delete printer", success_code="ERR", message="Error deleting printer", error=e)
        return _redirect_exception(e)

@router.post("/delete-octoprint",
             responses={
                302: {"description": "OctoPrint deleted successfully"},
                409: {"description": "Forbidden role access"},
                411: {"description": "OctoPrint does not exist"},
                412: {"description": "OctoPrint still has a linked printer"},
                505: {"description": "Internal server error"},
            })
async def delete_octoprint(request:Request):
    flow("ACTION", "==========Delete OctoPrint==========")
    log_step(step="delete octoprint", message="Starting delete octoprint")
    #1. Check ADMIN properties
    
    try:
        user = request.session.get("user")
        if not user or user.get("type") != 'admin':
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", message="User is admin")
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    
    #2.  fetch the localapi data
    try: 
        form_data = await request.form()
        
        octoprint_id = int(form_data["delete_octoprint_id"])
        await log_step(step="get form data", message="OctoPrint ID: {octoprint_id}")
    except Exception as e:
        await log_error(step="get form data", success_code="ERR", message="Error getting octoprint form data", error=e)
        return _redirect_exception(e)
    
    try:
        result = await FarmManager_fnct.delete_octoprint_service(
            octoprint_id=octoprint_id,
        )
        await log_step(step="delete octoprint", message="OctoPrint deleted successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:   
        await log_error(step="delete octoprint", success_code="ERR", message="Error deleting octoprint", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="delete octoprint", success_code="ERR", message="Error deleting octoprint", error=e)
        return _redirect_exception(e)
    
    


    


@router.post("/delete-robot-arm",
             responses={
                302: {"description": "Robot arm deleted successfully"},
                409: {"description": "Forbidden role access"},
                411: {"description": "Robot arm not found"},
                505: {"description": "Internal server error"},
            })
async def delete_robot_arm(request: Request):
    flow("ACTION", "==========Delete Robot Arm==========")
    await log_step(step="delete robot arm", message="Starting delete robot arm")
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            await log_error(step="verify admin type", success_code="WARN", message="User is not admin")
            return _redirect_to_home(request, user)
        await log_step(step="verify admin type", message="User is admin")
    except Exception as e:
        await log_error(step="verify admin type", success_code="ERR", message="Error verifying admin type", error=e)
        return _redirect_exception(e)
    try:
        form_data = await request.form()
        arm_id = int(form_data["delete_robot_arm_id"])
        await log_step(step="get form data", message="Robot Arm ID: {arm_id}")
    except Exception as e:
        await log_error(step="get form data", success_code="ERR", message="Error getting robot arm form data", error=e)
        return _redirect_exception(e)
    try:
        result = await FarmManager_fnct.delete_robot_arm_service(
            arm_id=arm_id,
        )
        await log_step(step="delete robot arm", message="Robot Arm deleted successfully")
        return await _redirect_with_result(request, result)
    except AppError as e:
        await log_error(step="delete robot arm", success_code="ERR", message="Error deleting robot arm", error=e)
        return await _redirect_app_error(request, e)
    except Exception as e:
        await log_error(step="delete robot arm", success_code="ERR", message="Error deleting robot arm", error=e)
        return _redirect_exception(e)
