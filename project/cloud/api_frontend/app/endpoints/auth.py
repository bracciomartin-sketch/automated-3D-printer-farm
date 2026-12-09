# COMMON LIBS
from common.backend_common.tables import User
from common.backend_common.tables import UserRoles
from common.backend_common.api_error_handler_v2 import _trace_id
import common.backend_common.database_functions as Com_DB_fnct
from common.backend_common.custom_exceptions import AppError, WorkflowError, DBError, APIError
# APP LIBS
import utils.funct_database as  DB_fnct
import utils.email_service as email_service
from config import templates, get_async_session, LOCAL_TZ, REGISTER_VERIFICATION_CODE_EXPIRES_HOURS
import utils.funct_frontend as Frontend_fnct

# PIP LIBS
from fastapi import APIRouter, Request, Depends
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.status import HTTP_302_FOUND, HTTP_400_BAD_REQUEST, HTTP_409_CONFLICT, HTTP_500_INTERNAL_SERVER_ERROR
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import datetime, timedelta
import secrets
from urllib.parse import quote, urlencode
from common.backend_common.flow_log import flow, ok, err, warn
from common.backend_common.step_logging import log_step

router = APIRouter(prefix="/auth")

@router.get("/register", response_class=HTMLResponse)
def register_form(request: Request):
    error_message = request.query_params.get("error")
    return templates.TemplateResponse("register.html", {"request": request,"error": error_message})

@router.post("/register",
             responses={
                200: {"description": "User registered successfully"},
                409: {"description": "Invalid domain", "code": "invalid_domain"},
                410: {"description": "Email already in use", "code": "email_in_use"},
                505: {"description": "Internal server error"},
                506: {"description": "Failed to send verification email"},
            })
async def register(request: Request,db_session: AsyncSession = Depends(get_async_session)):
        trace_id = _trace_id(request)
        def _popup_redirect(message_code: str, message: str, message_type: str = "error"):
            params = {
                "popup": "1",
                "popup_type": message_type,
                "popup_message": message,
                "popup_code": message_code
            }
            if trace_id:
                params["popup_trace_id"] = trace_id
            return RedirectResponse(
                url=f"/auth/register?{urlencode(params, quote_via=quote)}",
                status_code=HTTP_302_FOUND
            )
            
        # 1. Get form data
        try: 
            form_data = await request.form()
            email = form_data.get("email", "").strip().lower()
            password = form_data.get("password", "")
            if not email or not password:
                return _popup_redirect("missing_fields", "Email and password are required.")
        except Exception as e:
            return _popup_redirect("form_data_error", "Form data error")
        
        # 2. Validate email domain (@vub.be only)
        if not email.endswith("@vub.be"):
            return _popup_redirect("invalid_domain", "Only @vub.be email addresses are allowed.")

        # 3. Register user service
        try:
            new_user = await Frontend_fnct.register_user_service(email, password, db_session)
            await log_step(
                "user_registered_pending_verification",
                phase="frontend_auth",
                success_code="OK",
                trace_id=trace_id,
                user_id=getattr(new_user, "user_id", None),
                details={"email_domain": email.split("@")[-1] if "@" in email else ""},
            )
            return RedirectResponse(url=f"/auth/verify?email={quote(email)}", status_code=HTTP_302_FOUND)
        except AppError as e:
            print("AppError", e)
            return _popup_redirect(message_code=e.error_code, message=e.error_message)
        except Exception as e:
            print("Exception", e)
            print("Exception type", type(e))
            return _popup_redirect(message_code="internal_server_error", message="Internal server error", message_type="error")
        


@router.get("/verify", response_class=HTMLResponse)
async def verify_form(request: Request):
    trace_id = _trace_id(request)
    def _popup_redirect(message_code: str, message: str, message_type: str = "error"):
            params = {
                "popup": "1",
                "popup_type": message_type,
                "popup_message": message,
                "popup_code": message_code
            }
            if trace_id:
                params["popup_trace_id"] = trace_id
            return RedirectResponse(
                url=f"/error?{urlencode(params, quote_via=quote)}",
                status_code=HTTP_302_FOUND
            )
            
    # 1. Get email from query params
    email = request.query_params.get("email")
    if not email:
        return _popup_redirect("missing_fields", "Email is required.")
    error_message = request.query_params.get("error")
    return templates.TemplateResponse("verify.html", {"request": request, "email": email, "error": error_message})


@router.post("/verify")
async def verify_email(request: Request, db_session: AsyncSession = Depends(get_async_session)):
    trace_id = _trace_id(request)
    def _popup_redirect(message_code: str, message: str, message_type: str = "error"):
            params = {
                "popup": "1",
                "popup_type": message_type,
                "popup_message": message,
                "popup_code": message_code
            }
            if trace_id:
                params["popup_trace_id"] = trace_id
            return RedirectResponse(
                url=f"/auth/verify?{urlencode(params, quote_via=quote)}",
                status_code=HTTP_302_FOUND
            )
        
    # 1. Get form data
    try:       
        form_data = await request.form()
        email = form_data.get("email", "").strip().lower()
        code = form_data.get("code", "").strip().upper()
    except Exception as e:
        return _popup_redirect("form_data_error", "Form data error")
    
    # 2. Validate form data
    if not email or not code:
        return _popup_redirect("missing_fields", "Email and verification code are required.")
    
    # 3. Verify user service
    try:
        await Frontend_fnct.verify_user_service(email, code, db_session)
        await log_step(
            "user_email_verified",
            phase="frontend_auth",
            success_code="OK",
            trace_id=trace_id,
        )
        return RedirectResponse(url="/auth/login?verified=true", status_code=HTTP_302_FOUND)
    except AppError as e:
        return _popup_redirect(message_code=e.error_code, message=e.error_message)
    except Exception as e:
        return _popup_redirect(message_code="internal_server_error", message="Internal server error", message_type="error")

    
@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    verified = request.query_params.get("verified")
    return templates.TemplateResponse("login.html", {"request": request, "verified": verified})

@router.post("/login")
async def login(request: Request, db_session: AsyncSession = Depends(get_async_session)):
    trace_id = _trace_id(request)
    def _popup_redirect(message_code: str, message: str, message_type: str = "error"):
            params = {
                "popup": "1",
                "popup_type": message_type,
                "popup_message": message,
                "popup_code": message_code
            }
            if trace_id:
                params["popup_trace_id"] = trace_id
            return RedirectResponse(
                url=f"/auth/login?{urlencode(params, quote_via=quote)}",
                status_code=HTTP_302_FOUND
            )

    # 1. Get form data
    try: 
        form_data = await request.form()
        email = form_data["email"]
        password = form_data ["password"]
    except Exception as e:
        return _popup_redirect("form_data_error", "Form data error")

    # 2. Login user service
    try:
        
        user_row = await Frontend_fnct.login_user_service(email, password, db_session)
        if user_row :
            request.session["user"] = {"email": user_row.email, "type": user_row.role ,"id":user_row.user_id}
            await log_step(
                "user_login_success",
                phase="frontend_auth",
                success_code="OK",
                trace_id=trace_id,
                user_id=user_row.user_id,
            )
            return RedirectResponse(url="/", status_code=HTTP_302_FOUND)
        else:
            return _popup_redirect(message_code="invalid_email_or_password", message="Invalid email or password")
    except AppError as e:
        return _popup_redirect(message_code=e.error_code, message=e.error_message)
    except Exception as e:
        return _popup_redirect(message_code="internal_server_error", message="Internal server error", message_type="error")




@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/")
