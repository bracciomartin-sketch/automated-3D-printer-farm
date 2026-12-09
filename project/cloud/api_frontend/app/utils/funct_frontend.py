# COMMON LIBS

from common.backend_common.custom_exceptions import AppError, WorkflowError, DBError, APIError
from common.backend_common.flow_log import flow, ok, err, warn
from common.backend_common.step_logging import log_error
import common.backend_common.database_functions as Common_DB_fnct
from common.backend_common.tables import User, UserRoles
from common.backend_common.db import AsyncSessionLocal
from common.backend_common.utils import format_datetime_dd_mm_yy_hh_mm
from datetime import datetime, time, timedelta
# APP LIBS
ANY_OPTION_VALUE = "__any__"
from config import LOCAL_TZ, REGISTER_VERIFICATION_CODE_EXPIRES_HOURS, UPLOAD_DIR, get_async_session
import utils.funct_database as DB_fnct
import utils.funct_queue as to_Queue_funct
import utils.email_service as email_service
import utils.auth as auth
# PIP LIBS
from pathlib import Path as FilePath
from uuid import uuid4
import os
import shutil
from fastapi import Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional
import secrets

# ============================================================================
# AUTH FUNCTIONS
# ============================================================================
# -- Register --
async def register_user_service(email: str, password: str, db_session: AsyncSession):
    try:
        verification_code = secrets.token_hex(4).upper()  # 8-character code
        verification_code_expires = datetime.now(LOCAL_TZ) + timedelta(hours=REGISTER_VERIFICATION_CODE_EXPIRES_HOURS)
    except Exception as e:
        raise WorkflowError(error_message="Failed to generate verification code", 
                            error_code="AUTH_FAILED_TO_GENERATE_VERIFICATION_CODE", 
                            error=e)
    # 4. Create user object
    try:
        user = User(
            email = email,
            hashed_password = password,
            role = UserRoles.USER,
            email_verified = False,
            verification_code = verification_code,
            verification_code_expires = verification_code_expires
        )
    except Exception as e:
        raise WorkflowError(error_message="Failed to create user object", 
                            error_code="AUTH_FAILED_TO_CREATE_USER_OBJECT", 
                            error=e)
    new_user = await DB_fnct.register_user(user,db_session,commit=True)
    print("new_user", new_user)
    
    try:
        await email_service.send_verification_email(email, verification_code)
    except Exception as e:
        # Get db session
        db_session = await get_async_session()
        await rollback_user_registration(new_user.user_id, db_session)
        raise WorkflowError(error_message="Failed to send verification email", 
                            error_code="AUTH_FAILED_TO_SEND_VERIFICATION_EMAIL", 
                            error=e)

    return new_user

async def rollback_user_registration(user_id: int, db_session: AsyncSession):
    try:
        await DB_fnct.delete_user_row(user_id, db_session, commit=True)
    except Exception as e:
        raise WorkflowError(error_message="Failed to rollback user registration", 
                            error_code="AUTH_FAILED_TO_ROLLBACK_USER_REGISTRATION", 
                            error=e)

# -- Verify --
async def verify_user_service(email: str, code: str, db_session: AsyncSession):
    try:
        normalized_email = (email or "").strip().lower()
        normalized_code = (code or "").strip().upper()

        user_row = await Common_DB_fnct.get_user_by_email(normalized_email, db_session)
        # Verify user exists
        if not user_row:
            raise WorkflowError(error_message="User not found", 
                                error_code="AUTH_USER_NOT_FOUND", 
                                error=None)
        # Verify is account already verified
        if user_row.email_verified:
            raise WorkflowError(error_message="Account already verified", 
                                error_code="AUTH_ACCOUNT_ALREADY_VERIFIED", 
                                error=None)
        
        # Verify verification code expired
        if user_row.verification_code_expires:
            expires = user_row.verification_code_expires
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=LOCAL_TZ)
            if datetime.now(LOCAL_TZ) > expires:
                raise WorkflowError(error_message="Verification code expired", 
                                    error_code="AUTH_VERIFICATION_CODE_EXPIRED", 
                                    error=None)
            
        # Verify verification code
        if user_row.verification_code != normalized_code:
            raise WorkflowError(error_message="Invalid verification code", 
                                error_code="AUTH_INVALID_VERIFICATION_CODE", 
                                error=None)
    except WorkflowError:
        raise
    except Exception as e:
        raise WorkflowError(error_message="Failed to verify user", 
                            error_code="AUTH_FAILED_TO_VERIFY_USER", 
                            error=e)

    # Verify/accept user
    try: 
        user_row.email_verified = True
        user_row.verification_code = None
        user_row.verification_code_expires = None
        await db_session.commit()
        return user_row
    except Exception as e:
        raise WorkflowError(error_message="Failed to verify user", 
                            error_code="AUTH_FAILED_TO_VERIFY_USER", 
                            error=e)

# -- Login --
async def login_user_service(email: str, password: str, db_session: AsyncSession):
    user_row = await Common_DB_fnct.get_user_by_email(email, db_session)
    if not user_row or user_row is None:
        raise WorkflowError(error_message="User not found", 
                            error_code="AUTH_USER_NOT_FOUND", 
                            error=None)
    if not user_row.email_verified:
        raise WorkflowError(error_message="User not verified", 
                            error_code="AUTH_USER_NOT_VERIFIED", 
                            error=None)
    if not auth.verify_password(password, user_row.hashed_password):
        raise WorkflowError(error_message="Invalid password", 
                            error_code="AUTH_INVALID_PASSWORD", 
                            error=None)
    return user_row

# ============================================================================
# UPLOAD JOB FLOW
# ============================================================================

# --- Helpers (upload job flow) ---
def get_unique_name(stlfile_base_name: str) -> str:
    #Ok
    # Will apply a 8 hex unique id to the base name to avoid collisions
    base_stlfilename = FilePath(stlfile_base_name).stem
    unique_id = uuid4().hex[:8]
    unique_name = f"{base_stlfilename}_{unique_id}"
    return unique_name

async def resolve_filament_selection(filament_type: str, filament_color: str, db_session: AsyncSession) -> tuple[int, int]:
    #OK
    """
    Resolve the filament selection based on the filament type and color chosen by user.
    Returns the filament type id and color id.
    If the user has selected "any" for either type or color, returns None for the corresponding id.
    """
    filament_options = await DB_fnct.get_available_filament_options(db_session)
    try:    
        type_name_to_id = filament_options.get("type_name_to_id") or {}
        color_name_to_id = filament_options.get("color_name_to_id") or {}
        selected_type_id = None if filament_type == ANY_OPTION_VALUE else type_name_to_id.get(filament_type)
        selected_color_id = None if filament_color == ANY_OPTION_VALUE else color_name_to_id.get(filament_color)
        if filament_type != ANY_OPTION_VALUE and selected_type_id is None:
            raise WorkflowError(
                error_message="Invalid filament type selection",
                error_code="INVALID_FILAMENT_TYPE",
                status_code=400,
                details={"filament_type": filament_type},
            )
        if filament_color != ANY_OPTION_VALUE and selected_color_id is None:
            raise WorkflowError(
                error_message="Invalid filament color selection",
                error_code="INVALID_FILAMENT_COLOR",
                status_code=400,
                details={"filament_color": filament_color},
            )
        return selected_type_id, selected_color_id
    except Exception as e:
        err("UPLOAD JOB", "Failed to resolve filament selection", error=str(e))
        raise WorkflowError(error_message="Failed to resolve filament selection",
                            error=e, 
                            error_code="WORKFLOW_ERROR_FAILED_RESOLVE_FILAMENT_SELECTION", step = "resolve_filament_selection",
                            details={"filament_type": filament_type, "filament_color": filament_color})
    
    
async def save_uploaded_file(stl_file: UploadFile) -> tuple[str, str, str]:
    # OK
    try:
        if not stl_file.filename:
            raise WorkflowError(
                error_message="Missing STL filename",
                error_code="INVALID_STL_FILENAME",
                status_code=422,
            )
        complete_stlfilename = stl_file.filename
        base_stlfilename = FilePath(complete_stlfilename).stem
        unique_name = get_unique_name(base_stlfilename)
        unique_folder_path = os.path.join(UPLOAD_DIR, unique_name)
        # 1.1 Verifies the path / filename does not exist yet. Otherwise create a new unique identifier
        while os.path.exists(unique_folder_path):
            unique_name = get_unique_name(base_stlfilename)
            unique_folder_path = os.path.join(UPLOAD_DIR, unique_name)        
        os.makedirs(unique_folder_path, exist_ok=False) # Will raise FileExistsError if folder already exists
        unique_stlfile_path = os.path.join(unique_folder_path, unique_name + ".stl") 
        with open(unique_stlfile_path, 'wb') as out_file:
            content = stl_file.file.read() 
            out_file.write(content) 
        # Return the *actual* saved STL path so downstream code can stat it safely.
        return unique_name, unique_folder_path, unique_stlfile_path
    except Exception as e:
        raise WorkflowError(error_message="Failed to save uploaded file", 
                            error_code="WORKFLOW_ERROR_FAILED_SAVE_UPLOADED_FILE",
                            status_code=500,
                            error=e, 
                            details={"stl_file": stl_file.filename})

async def _cleanup_upload_artifacts(
    *,
    file_id: int | None,
    folder_path: str | None,
    db_session: AsyncSession,
) -> None:
    # OK
    """
    Best-effort cleanup for failed uploads.
    - Remove DB file row (if created).
    - Remove upload folder (if created).
    """
    if file_id is not None:
        try:
            await DB_fnct.delete_file_row(file_id, db_session)
        except Exception as e:
            err("UPLOAD JOB", "Failed to delete file row during cleanup", error=str(e))
    if folder_path and os.path.exists(folder_path):
        try:
            shutil.rmtree(folder_path)
        except Exception as e:
            err("UPLOAD JOB", "Failed to delete upload folder during cleanup", error=str(e))
 
def user_visible_message_for_app_error(exc: AppError) -> str:
    """Map backend error codes to copy shown on the create-job page."""
    if exc.error_code == "WORKFLOW_ERROR_NO_SUITABLE_PRINTER_FOUND":
        d = exc.details or {}
        try:
            dx = float(d.get("dimension_x_mm") or 0)
            dy = float(d.get("dimension_y_mm") or 0)
            dz = float(d.get("dimension_z_mm") or 0)
        except (TypeError, ValueError):
            dx = dy = dz = 0.0
        if dx or dy or dz:
            return (
                f"No printer can fit this model ({dx:.1f}×{dy:.1f}×{dz:.1f} mm) "
                f"with the filament you selected. Try \"Any\" material/color, or scale the model."
            )
        return (
            "No printer can fit this job with the options you selected. Try \"Any\" material/color, or a smaller model."
        )
    return (exc.error_message or "").strip() or exc.error_code or "Something went wrong."


# --- Service (upload job flow) ---
async def upload_job_service(
    request: Request,
    stl_file: UploadFile,
    filament_type: str,
    filament_color: str,
    job_type: str,
    deadline_at: Optional[datetime],
    use_earliest_deadline: bool = False,
):
    # OK
    user = request.session.get("user")
    if not user:
        err("1.", "User not logged in", user=user)
        raise WorkflowError(error_message="User not logged in", error_code="AUTH_REQUIRED", status_code=401)

    user_id = user["id"]  
    ok("1.", "User logged in", user_id=user_id)
    async with AsyncSessionLocal() as db_session1:
        selected_type_id, selected_color_id = await resolve_filament_selection(filament_type, filament_color, db_session1)
        ok("2.", "Filament selection resolved", selected_type_id=selected_type_id, selected_color_id=selected_color_id)
    # -------------------------
    # STEP 1 — save file
    # -------------------------
    unique_name, folder, stlfile_path = await save_uploaded_file(stl_file)
    ok("3.", "File saved to disk", unique_name=unique_name, folder=folder, stlfile_path=stlfile_path)
    # -------------------------
    # STEP 2 — DB insert
    # -------------------------
    #file_id: int | None = None
    
    try:
        async with AsyncSessionLocal() as db_session2:
            async with db_session2.begin():
                file_row = await DB_fnct.create_new_file_row(
                    {
                        "filename": f"{unique_name}.stl",
                        "path": unique_name,
                        "size_bytes": os.path.getsize(stlfile_path),
                    },
                    db_session2,
                )
        ok("4.", "File row created", file_id=file_row.file_id)
    except DBError as exc:
        err("4.", "Failed to create file row", error=str(exc))
        async with AsyncSessionLocal() as error_db_session:
            async with error_db_session.begin():
                #await _log_error_to_db()
                
                await _cleanup_upload_artifacts(file_id=None, folder_path=folder, db_session=error_db_session)
                err("4.1", "Cleanup upload artifacts", error=str(exc))
            #await _log_error_to_file()
        raise
    #file_id = 9
    #result = await Common_DB_fnct.get_file_by_id(file_row.file_id, db_session)
    #warn("--Service", "File row found", file_row=result)
    #await db_session.commit()
    # -------------------------
    # STEP 3 — Queue API
    # -------------------------
    try:
        queue_result = await to_Queue_funct.send_new_job(
            file_row.file_id,
            user_id,
            filament_type_id=selected_type_id,
            filament_color_id=selected_color_id,
            job_type=job_type,
            deadline_at=(
                None
                if use_earliest_deadline
                else deadline_at.isoformat(sep=" ", timespec="minutes")
            ),
            use_earliest_deadline=use_earliest_deadline,
        )
        ok("5.", "API request successful", )

    except APIError as exc:
        await log_error(
            step="API",
            error=exc,
            source="funct_frontend.upload_job_service.send_new_job",
            details={"file_id": file_row.file_id, "user_id": user_id},
        )
        err("5.", "API request failed", error=str(exc))
        async with AsyncSessionLocal() as error_db_session:
            async with error_db_session.begin():
                #await _log_error_to_db()
                
                await _cleanup_upload_artifacts(file_id=file_row.file_id, folder_path=folder, db_session=error_db_session)
            #await _log_error_to_file()
        raise 

    # -------------------------
    # SUCCESS
    # -------------------------
    

    return queue_result



async def confirm_job_service(job_id: int, accept: bool) -> dict:
    # OK
    
    # Send Response to Queue API
    try:
        resp = await to_Queue_funct.confirm_job(job_id, accept)
        return resp
    except APIError as e:
        await log_error(
            step="API",
            error=e,
            source="funct_frontend.confirm_job_service",
            details={"job_id": job_id, "accept": accept},
        )
        err("CONFIRM JOB", "Queue API request failed", error=e)
        raise
    except WorkflowError:
        raise
    except Exception as e:
        await log_error(
            step="WORKFLOW",
            message=str(e),
            source="funct_frontend.confirm_job_service",
            details={"job_id": job_id, "accept": accept},
            error=e,
        )
        err("CONFIRM JOB", "Failed to confirm job", error=str(e))
        raise WorkflowError(
            error_message="Failed to confirm job",
            error_code="CONFIRM_JOB_FAILED",
            status_code=500,
            error=e,
        )
        
_EMPTY_FILAMENT_OPTIONS = {
    "types": [],
    "colors": [],
    "type_to_colors": {},
    "color_to_types": {},
    "type_name_to_id": {},
    "color_name_to_id": {},
    "pairs": [],
}


async def display_data_service(
    job_id: int,
    resp: dict,
    user_id: int,
    user_email: Optional[str] = None,
) -> dict:
    # Enrich with display data from DB (user email, printer model, filament type/color)
    display_data: dict = {}
    try:
        async with AsyncSessionLocal() as db_session:
            display_data = await DB_fnct.get_confirm_job_display_data(
                job_id,
                db_session,
                fallback_user_id=user_id,
                fallback_email=user_email,
            )
    except Exception as e:
        err("CONFIRM JOB", "Failed to load display data", error=e)
        display_data = {}

    try:
        resp["user_email"] = display_data.get("user_email") or user_email
        resp["printer_model_name"] = display_data.get("printer_model_name")
        resp["filament_type_name"] = display_data.get("filament_type_name")
        resp["filament_color_name"] = display_data.get("filament_color_name")
        resp["job_type"] = display_data.get("job_type") or resp.get("job_type")
        resp["deadline_at"] = display_data.get("deadline_at") or resp.get("deadline_at")
        resp["requested_deadline_at"] = display_data.get("requested_deadline_at") or resp.get("requested_deadline_at")
        resp["estimated_finish_formatted"] = format_datetime_dd_mm_yy_hh_mm(resp.get("estimated_finish_datetime"))
        resp["deadline_formatted"] = format_datetime_dd_mm_yy_hh_mm(resp.get("deadline_at"))
        resp["requested_deadline_formatted"] = format_datetime_dd_mm_yy_hh_mm(resp.get("requested_deadline_at"))
        resp["earliest_possible_formatted"] = format_datetime_dd_mm_yy_hh_mm(
            resp.get("earliest_possible_at") or resp.get("deadline_at")
        )
        # Pickable at: next day 9:00 AM
        est_finish = resp.get("estimated_finish_datetime")
        if est_finish:
            if isinstance(est_finish, str):
                est_finish = datetime.fromisoformat(est_finish.replace("Z", "+00:00"))
            next_day = est_finish.date() + timedelta(days=1)
            pickable_at = datetime.combine(next_day, time(9, 0))
            resp["pickable_at_formatted"] = format_datetime_dd_mm_yy_hh_mm(pickable_at)
    except Exception as e:
        err("CONFIRM JOB", "Failed to format display data", error=e)
        resp.setdefault("user_email", user_email)

    filament_options = dict(_EMPTY_FILAMENT_OPTIONS)
    printers_with_filament: list = []
    can_upload = False
    try:
        async with AsyncSessionLocal() as db_session:
            filament_options = await DB_fnct.get_available_filament_options(db_session)
            printers_with_filament = await DB_fnct.get_printers_with_filament_for_display(db_session)
            can_upload = bool(printers_with_filament)
    except Exception as e:
        err("CONFIRM JOB", "Failed to load filament options for confirm page", error=e)

    try:
        await attach_job_preview_files(resp, user_id)
    except Exception as e:
        err("CONFIRM JOB", "Failed to attach preview files", error=e)
    return printers_with_filament, filament_options, can_upload, resp


async def attach_job_preview_files(resp: dict, user_id: int) -> dict:
    """Add owner-only STL/G-code URLs so the confirmation page can render 3D previews."""
    if not isinstance(resp, dict):
        return resp
    job_id = resp.get("job_id")
    if not job_id:
        return resp
    async with AsyncSessionLocal() as db_session:
        stl_meta = await DB_fnct.get_job_stl_path_for_owner(job_id, user_id, db_session)
        gcode_meta = await DB_fnct.get_job_gcode_path_for_owner(job_id, user_id, db_session)
    if stl_meta:
        resp["stl_filename"] = stl_meta[1]
        resp["stl_preview_url"] = f"/create-job/download-stl/{job_id}"
    if gcode_meta:
        resp["gcode_filename"] = gcode_meta[1]
        resp["gcode_preview_url"] = f"/create-job/download-gcode/{job_id}"
        resp["gcode_download_url"] = f"/create-job/download-gcode/{job_id}"
    resp.setdefault("preview_bed_size", 180)
    return resp

