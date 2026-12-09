# COMMON LIBS
from common.backend_common.custom_exceptions import DBError
from common.backend_common.tables import (
    User, Job, Printer, PrinterModel, Queue, LocalAPI, OctoPrintAPI,
    Raspberry, FilamentType, FilamentColor, FilamentSpool, PrinterStatus, 
    OctoPrintAPIStatus, CleanupTask, CleanupStatus, Arm, ArmStatus, File, QueueStatus, LocalAPIStatus, RaspberryStatus
)
from common.backend_common.flow_log import err, ok, warn, flow
# PIP LIBS
from sqlalchemy import select, update, insert, delete, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, joinedload, load_only, with_loader_criteria
from typing import Optional, List, Dict, Any
from sqlalchemy.exc import SQLAlchemyError
async def get_all_localapis(db_session: AsyncSession) -> List[Dict[str, Any]]:
    """Get all LocalAPIs from the database."""
    try:
        query = select(
            LocalAPI.localapi_id,
            LocalAPI.ip,
            LocalAPI.name,
            LocalAPI.port,
            LocalAPI.status
        )
        result = await db_session.execute(query)
        return result.mappings().all()
    except Exception as e:
        raise DBError(
            error_message="Failed getting all localapis",
            error=e,
            error_code="DB_GET_ALL_LOCALAPIS_FAILED",
        ) from e
async def get_all_raspberrys(db_session: AsyncSession) -> List[Dict[str, Any]]:
    """Get all Raspberries from the database."""
    try:
        query = select(
            Raspberry.raspberry_id,
            Raspberry.name,
            Raspberry.localapi_id,
            Raspberry.status
        )
        result = await db_session.execute(query)
        return result.mappings().all()
    except Exception as e:
        raise DBError(
            error_message="Failed getting all raspberrys",
            error=e,
            error_code="DB_GET_ALL_RASPBERRYS_FAILED",
        ) from e

async def get_all_octoprintapis(db_session: AsyncSession) -> List[Dict[str, Any]]:
    """Get all OctoPrintAPIs from the database."""
    try:
        query = select(
            OctoPrintAPI.octoprint_id,
            OctoPrintAPI.name,
            OctoPrintAPI.ip,
            OctoPrintAPI.port,
            OctoPrintAPI.api_key,
            OctoPrintAPI.status,
            OctoPrintAPI.last_activity,
            OctoPrintAPI.raspberry_id,
            Printer.name.label("printer_name")
        ).outerjoin(Printer, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
        result = await db_session.execute(query)
        rows = result.all()
        return [
            {
                "octoprint_id": row.octoprint_id,
                "name": row.name,
                "ip": row.ip,
                "port": row.port,
                "api_key": row.api_key,
                "status": row.status,
                "last_activity": row.last_activity,
                "raspberry_id": row.raspberry_id,
                "printer": {"name": row.printer_name} if row.printer_name else {"name": "None"}
            }
            for row in rows
        ]
    except Exception as e:
        raise DBError(
            error_message="Failed getting all octoprintapis",
            error=e,
            error_code="DB_GET_ALL_OCTOPRINTAPIS_FAILED",
        ) from e

async def get_all_printers(db_session: AsyncSession) -> List[Dict[str, Any]]:
    """Get all printers from the database."""
    try:
        query = select(
            Printer.printer_id,
            Printer.name,
            Printer.serial_port,
            Printer.baudrate,
            Printer.status,
            Printer.queue_enabled,
            Printer.last_activity,
            Printer.printer_model_id,
            Printer.bed_temperature_c,
            Printer.extruder_temperature_c  ,
            Printer.position,
            Printer.octoprint_id,
            FilamentSpool.filament_spool_id,
            
        )
        query = query.join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
        query = query.outerjoin(FilamentSpool, FilamentSpool.octoprint_id == OctoPrintAPI.octoprint_id)
        result = await db_session.execute(query)
        return result.mappings().all()
    except Exception as e:
        raise DBError(
            error_message="Failed getting all printers",
            error=e,
            error_code="DB_GET_ALL_PRINTERS_FAILED",
        ) from e

async def get_all_printer_models(db_session: AsyncSession) -> List[Dict[str, Any]]:
    """Get all printer models from the database."""
    try:
        query = select(PrinterModel.printer_model_id, PrinterModel.name)
        result = await db_session.execute(query)
        return result.mappings().all()
    except Exception as e:
        raise DBError(
            error_message="Failed getting all printer models",
            error=e,
            error_code="DB_GET_ALL_PRINTER_MODELS_FAILED",
        ) from e

async def get_all_filaments(session: AsyncSession) -> List[Dict[str, Any]]:
    """Get all filaments from the database."""
    try:
        query = select(
        FilamentType.filament_type_id,
        FilamentType.name,
        FilamentType.extruder_temperature,
        FilamentType.bed_temperature
        )
        result = await session.execute(query)
        return result.mappings().all()
    except Exception as e:
        raise DBError(
            error_message="Failed getting all filaments",
            error=e,
            error_code="DB_GET_ALL_FILAMENTS_FAILED",
        ) from e

async def get_all_filament_colors(db_session: AsyncSession) -> List[Dict[str, Any]]:
    """Get all filament colors from the database."""
    try:
        query = select(FilamentColor.filament_color_id, FilamentColor.name)
        result = await db_session.execute(query)
        return result.mappings().all()
    except Exception as e:
        raise DBError(
            error_message="Failed getting all filament colors",
            error=e,
            error_code="DB_GET_ALL_FILAMENT_COLORS_FAILED",
        ) from e

async def get_user_by_email(email: str, db_session: AsyncSession) -> Optional[User]:
    """Get a user by their email address."""
    try:
        query = select(User).where(User.email == email)
        result = await db_session.execute(query)
        return result.scalar_one_or_none()
            
    except Exception as e:
        err("DB_ERROR", "Failed to get user by email", error=str(e))
        raise DBError(error_message="Failed to get user by email", 
                      error_code="DB_GET_USER_BY_EMAIL_FAILED", 
                      error=e) from e

async def get_job_row(job_id: int, db_session: AsyncSession) -> Optional[Job]:
    """Get a job row by job_id."""
    try:
        
        stmt = select(Job).where(Job.job_id == job_id)
        result = await db_session.execute(stmt)
        job_row = result.scalar_one_or_none()
        if job_row is None:
            raise DBError(
                error_message=f"Job not found for job_id: {job_id}",
                error=None,
                error_code="DB_JOB_NOT_FOUND",
                status_code=404,
            )
        return job_row
    
    except Exception as e:
        raise DBError(
            error_message="Failed getting job by id",
            error_code="DB_GET_JOB_BY_ID_FAILED",
            error=e,
        ) from e

async def get_queue_row_by_job_id(job_id: int, db_session: AsyncSession) -> Optional[Queue]:
    """Get the queue row for a job. Returns None if not found."""
    try:
        stmt = select(Queue).where(Queue.job_id == job_id).limit(1)
        result = await db_session.execute(stmt)
        queue_row = result.scalar_one_or_none()
        if queue_row is None:
            raise DBError(
                error_message="Queue row not found",
                error=None,
                error_code="DB_QUEUE_ROW_NOT_FOUND",
                status_code=404,
            )
        return queue_row
    except Exception as e:
        raise DBError(
            error_message="Failed getting queue row by job id",
            error=e,
            error_code="DB_GET_QUEUE_ROW_BY_JOB_ID_FAILED",
        ) from e
        
async def get_user_by_id(user_id: int, db_session: AsyncSession) -> Optional[User]:
    """Get a user by their user_id."""
    try:
        query = select(User).where(User.user_id == user_id)
        result = await db_session.execute(query)
        user = result.scalar_one_or_none()
        if user is None:
            return None
        return user
    except Exception as e:
        raise DBError(
            error_message="Failed getting user by id",
            error=e,
            error_code="DB_GET_USER_BY_ID_FAILED",
        ) from e

async def get_printer_model_name_by_printer_id(printer_id: int, db_session: AsyncSession) -> Optional[str]:
    """Get printer model name by printer_id. Returns None if not found or no model assigned."""
    try:
        stmt = (
        select(PrinterModel.name)
        .select_from(Printer)
        .outerjoin(PrinterModel, Printer.printer_model_id == PrinterModel.printer_model_id)
        .where(Printer.printer_id == printer_id)
    )
        result = await db_session.execute(stmt)
        printer_model_name = result.scalar_one_or_none()
        if printer_model_name is None:
            raise DBError(
                error_message="Printer model name not found",
                error=None,
                error_code="DB_PRINTER_MODEL_NAME_NOT_FOUND",
            )
        return printer_model_name
    except Exception as e:
        raise DBError(
            error_message="Failed getting printer model name by printer id",
            error=e,
            error_code="DB_GET_PRINTER_MODEL_NAME_BY_PRINTER_ID_FAILED",
        ) from e


async def get_filament_type_name_by_id(filament_type_id: int, db_session: AsyncSession) -> Optional[str]:
    """Get filament type name by id. Returns None if id is None or not found."""
    try:

        stmt = select(FilamentType.name).where(FilamentType.filament_type_id == filament_type_id)
        result = await db_session.execute(stmt)
        filament_type_name = result.scalar_one_or_none()
        
        if filament_type_name is None:
            raise DBError(
                error_message="Filament type name not found",
                error=None,
                error_code="DB_FILAMENT_TYPE_NAME_NOT_FOUND",
            )
        return filament_type_name
    except Exception as e:
        raise DBError(
            error_message="Failed getting filament type name by id",
            error=e,
            error_code="DB_GET_FILAMENT_TYPE_NAME_BY_ID_FAILED",
        ) from e


async def get_filament_color_name_by_id(filament_color_id: int, db_session: AsyncSession) -> Optional[str]:
    """Get filament color name by id. Returns None if id is None or not found."""
    try:
        stmt = select(FilamentColor.name).where(FilamentColor.filament_color_id == filament_color_id)
        result = await db_session.execute(stmt)
        filament_color_name = result.scalar_one_or_none()
        if filament_color_name is None:
            raise DBError(
                error_message="Filament color name not found",
                error=None,
                error_code="DB_FILAMENT_COLOR_NAME_NOT_FOUND",
            )
        return filament_color_name
    except Exception as e:
        raise DBError(
            error_message="Failed getting filament color name by id",
            error=e,
            error_code="DB_GET_FILAMENT_COLOR_NAME_BY_ID_FAILED",
        ) from e

async def get_file_by_id(file_id: int, db_session: AsyncSession):
    """Get file row by file_id. Returns None if not found."""
    try:
        
        stmt = select(File).where(File.file_id == file_id).limit(1)
        result = await db_session.execute(stmt)
        res = result.scalar_one_or_none()
        if res is None:
            raise DBError(
                error_message=f"File not found for file_id: {file_id}",
                error=None,
                error_code="DB_FILE_NOT_FOUND",
                status_code=404,
            )
        return res
    except Exception as e:
        raise DBError(
            error_message="Failed getting file by id",
            error=e,
            error_code="DB_GET_FILE_BY_ID_FAILED",
        ) from e

async def get_localapi_id_by_ip(localapi_ip: str, db_session: AsyncSession) -> Optional[int]:
    """
    Look up the LocalAPI ID for a given IP, or return None if no match.
    """
    try:
        result = await db_session.execute(
        select(LocalAPI.localapi_id)
        .where(LocalAPI.ip == localapi_ip)
        .limit(1)
    )
        return result.scalar_one_or_none()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting localapi id by ip",
            error=e,
            error_code="DB_GET_LOCALAPI_ID_BY_IP_FAILED",
        ) from e
    
    
async def get_cleanup_task_by_id(cleanup_task_id: int, db_session: AsyncSession, commit: bool = False) -> Optional[CleanupTask]:

    try:
        stmt = select(CleanupTask).where(CleanupTask.cleanup_id == cleanup_task_id)
        result = await db_session.execute(stmt)
        cleanup_task_row = result.scalar_one_or_none()
        if cleanup_task_row is None:
            raise DBError(
                error_message="Cleanup task not found",
                error=None,
                error_code="DB_CLEANUP_TASK_NOT_FOUND",
            )
        return cleanup_task_row
    except Exception as e:
        raise DBError(
            error_message="Failed getting cleanup task by id",
            error=e,
            error_code="DB_GET_CLEANUP_TASK_BY_ID_FAILED",
        ) from e

   

async def get_localapi_by_id(localapi_id: int, session: AsyncSession) -> Optional[LocalAPI]:
    """Get a LocalAPI by its ID."""
    try:
        
        result = await session.execute(
            select(LocalAPI)
            .where(LocalAPI.localapi_id == localapi_id)
            .limit(1)
        )
        localapi_row = result.scalar_one_or_none()
        if localapi_row is None:
            raise DBError(
                error_message="Localapi row not found",
                error=None,
                error_code="DB_LOCALAPI_ROW_NOT_FOUND",
            )
        return localapi_row

    except Exception as e:
        raise DBError(
            error_message="Failed getting localapi by id",
            error=e,
            error_code="DB_GET_LOCALAPI_BY_ID_FAILED",
        ) from e


async def get_queue_row_by_job_id(job_id: int, db_session: AsyncSession) -> Optional[Queue]:
    try:
        stmt = select(Queue).where(Queue.job_id == job_id)
        result = await db_session.execute(stmt)
        queue_row = result.scalar_one_or_none()
        if queue_row is None:
            raise DBError(
                error_message="Queue row not found",
                error=None,
                error_code="DB_QUEUE_ROW_NOT_FOUND",
            )
        return queue_row
    except Exception as e:
        raise DBError(
            error_message="Failed getting queue row by job id",
            error=e,
            error_code="DB_GET_QUEUE_ROW_BY_JOB_ID_FAILED", 
        ) from e

async def fetch_apirequestdata_to_localapi_from_octoprint_id(octoprint_id: int, db_session: AsyncSession) -> Optional[Dict[str, Any]]:
    """
    Get the required data to communicate with a localapi.
    Input: octoprint_id
    Returns: {"localapi_ip": str, "localapi_port": int} or None
    """
    try: 
        stmt = (
            select(LocalAPI.ip, LocalAPI.port)
            .join(Raspberry, LocalAPI.localapi_id == Raspberry.localapi_id)
            .join(OctoPrintAPI, Raspberry.raspberry_id == OctoPrintAPI.raspberry_id)
            .where(OctoPrintAPI.octoprint_id == octoprint_id)
        )
        result = await db_session.execute(stmt)
        row = result.one_or_none()
        if row is None:
            raise DBError(
                error_message="Localapi not found",
                error=None,
                error_code="DB_LOCALAPI_NOT_FOUND",
            )
        return {"localapi_ip": row[0], "localapi_port": row[1]}
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting apirequestdata to localapi from printer id",
            error=e,
            error_code="DB_GET_APIREQUESTDATA_TO_LOCALAPI_FROM_PRINTER_ID_FAILED",
        ) from e

async def get_spool_by_octoprint_id(octoprint_id: int, db_session: AsyncSession) -> Optional[FilamentSpool]:
    """Get a single FilamentSpool row by octoprint_id. Returns None if not found."""
    try:
        stmt = select(FilamentSpool).where(FilamentSpool.octoprint_id == octoprint_id).limit(1)
        result = await db_session.execute(stmt)
        filament_spool_row = result.scalar_one_or_none()
        return filament_spool_row
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting filament spool row by octoprint id",
            error=e,
            error_code="DB_GET_FILAMENT_SPOOL_ROW_BY_OCTOPRINT_ID_FAILED",
        ) from e
async def get_printer_row(printer_id: int, db_session: AsyncSession) -> Optional[Printer]:
    """Get a printer row by printer_id."""
    try:
        stmt = select(Printer).where(Printer.printer_id == printer_id)
        result = await db_session.execute(stmt)
        printer_row = result.scalar_one_or_none()
        if printer_row is None:
            raise DBError(
                error_message="Printer row not found",
                error=None,
                error_code="DB_PRINTER_ROW_NOT_FOUND",
            )
        return printer_row
    except Exception as e:
        raise DBError(
            error_message="Failed getting printer row by printer id",
            error=e,
            error_code="DB_GET_PRINTER_ROW_BY_PRINTER_ID_FAILED",
        ) from e

async def fetch_apirequestdata_to_printer(printer_id: int, db_session: AsyncSession, trace_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Get the required data to communicate with a printer.
    
    Input: printer_id
    Output: {"localapi_ip": str, "localapi_port": int, "printer_id": int} or None
    
    Required data to communicate with a printer.
    Localapi_ip and localapi_port are used to communicate with the localapi.
    Printer_id is used by LocalAPI to identify the printer.
    """
    try:
        
        stmt = (
            select(LocalAPI.ip, LocalAPI.port, Printer.printer_id)
            .join(Raspberry, LocalAPI.localapi_id == Raspberry.localapi_id)
            .join(OctoPrintAPI, Raspberry.raspberry_id == OctoPrintAPI.raspberry_id)
            .join(Printer, OctoPrintAPI.octoprint_id == Printer.octoprint_id)
            .where(Printer.printer_id == printer_id)
        )
        result = await db_session.execute(stmt)
        
        row = result.one_or_none()
        if row is None:
            raise DBError(
                error_message="Printer not found",
                error=None,
                error_code="DB_PRINTER_NOT_FOUND",
            )
        
        return {
            "localapi_ip": row[0],
            "localapi_port": row[1],
            "printer_id": row[2],
        }
    except Exception as e:
        # print the actual error
        raise DBError(
            error_message="Failed to fetch api request data to printer",
            error=e,
            error_code="DB_FETCH_API_REQUEST_DATA_TO_PRINTER_FAILED",
        ) from e
        
        
async def get_filament_type_and_color_by_printer_id(printer_id: int, db_session: AsyncSession) -> Optional[Dict[str, Any]]:
    """Get filament type and color by printer_id. Returns None if not found."""
    try:
        stmt = (
            select(FilamentType.name, FilamentColor.name)
            .join(FilamentSpool, FilamentSpool.filament_type_id == FilamentType.filament_type_id)
            .join(FilamentColor, FilamentSpool.filament_color_id == FilamentColor.filament_color_id)
            .join(OctoPrintAPI, FilamentSpool.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(Printer, OctoPrintAPI.octoprint_id == Printer.octoprint_id)
            .where(Printer.printer_id == printer_id)
        )
        result = await db_session.execute(stmt)
        row = result.one_or_none()
        if row is None:
            return None
        data_dict = {
            "filament_type_name": row[0],
            "filament_color_name": row[1],
        }
        return data_dict
    except Exception as e:
        raise DBError(
            error_message="Failed getting filament type and color by printer id",
            error=e,
            error_code="DB_GET_FILAMENT_TYPE_AND_COLOR_BY_PRINTER_ID_FAILED",
        ) from e
async def get_arm_row_from_localapi_ip(ip: str, db_session: AsyncSession) -> Optional[Arm]:
    """Get the full Arm row for a given localapi IP. Returns None if not found."""
    try:
        stmt = (
            select(Arm)
            .join(LocalAPI, Arm.localapi_id == LocalAPI.localapi_id)
            .where(LocalAPI.ip == ip)
            .limit(1)
        )
        result = await db_session.execute(stmt)
        return result.scalar_one_or_none() 
    except Exception as e:
        raise DBError(
            error_message="Failed getting arm row from localapi ip",
            error=e,
            error_code="DB_GET_ARM_ROW_FROM_LOCALAPI_IP_FAILED",
        ) from e
        
async def get_arm_row_by_id(arm_id: int, db_session: AsyncSession) -> Optional[Arm]:
    """Get the full Arm row for a given arm_id. Returns None if not found."""
    try:
        stmt = select(Arm).where(Arm.arm_id == arm_id).limit(1)
        result = await db_session.execute(stmt)
        return result.scalar_one_or_none()
    except Exception as e:
        raise DBError(
            error_message="Failed getting arm row by id",
            error=e,
            error_code="DB_GET_ARM_ROW_BY_ID_FAILED",
        ) from e

async def fetch_apirequestdata_to_localapi(localapi_id: int, db_session: AsyncSession) -> Optional[Dict[str, Any]]:
    """
    Get the required data to communicate with a localapi.
    Input: localapi_id
    Returns: {"localapi_ip": str, "localapi_port": int} or None
    """
    try:      
        stmt = select(LocalAPI).where(LocalAPI.localapi_id == localapi_id)
        result = await db_session.execute(stmt)
        localapi = result.scalar_one_or_none()
        if not localapi:
            raise DBError(
                error_message=f"Localapi not found for localapi_id: {localapi_id}",
                error=None,
                error_code="DB_LOCALAPI_NOT_FOUND",
                status_code=404,
            )
        return {
            "localapi_ip": localapi.ip,
            "localapi_port": localapi.port
        }
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting apirequestdata to localapi",
            error=e,
            error_code="DB_GET_APIREQUESTDATA_TO_LOCALAPI_FAILED",
        ) from e


async def fetch_apirequestdata_to_localapi_from_printer_id(printer_id: int, db_session: AsyncSession) -> Optional[Dict[str, Any]]:
    """
    Get the required data to communicate with a localapi.
    Input: printer_id
    Returns: {"localapi_ip": str, "localapi_port": int} or None
    """
    try:    
        
        stmt = select(LocalAPI.ip, LocalAPI.port
                    ).join(Raspberry, LocalAPI.localapi_id == Raspberry.localapi_id
                        ).join(OctoPrintAPI, Raspberry.raspberry_id == OctoPrintAPI.raspberry_id
                                ).join(Printer, OctoPrintAPI.octoprint_id == Printer.octoprint_id).where(Printer.printer_id == printer_id)
        result = await db_session.execute(stmt)
        row = result.one_or_none()
        if row is None:
            raise DBError(
                error_message="Localapi not found",
                error=None,
                error_code="DB_LOCALAPI_NOT_FOUND",
            )
        return {"localapi_ip": row[0], "localapi_port": row[1]}
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting apirequestdata to localapi from printer id",
            error=e,
            error_code="DB_GET_APIREQUESTDATA_TO_LOCALAPI_FROM_PRINTER_ID_FAILED",
        ) from e

        
async def get_raspberry_by_id(raspberry_id: int, session: AsyncSession) -> Optional[Raspberry]:
    """Get a Raspberry by its ID."""
    try:
        result = await session.execute(
        select(Raspberry)
        .where(Raspberry.raspberry_id == raspberry_id)
        .limit(1)
        )
        return result.scalar_one_or_none()
    except Exception as e:
        raise DBError(
            error_message="Failed getting raspberry by id",
            error=e,
            error_code="DB_GET_RASPBERRY_BY_ID_FAILED",
        ) from e

async def update_localapi_status(localapi_id: int, status: LocalAPIStatus, db_session: AsyncSession, commit: bool = True) -> bool:
    """Update the status of a localapi."""
    try:
        stmt = update(LocalAPI).where(LocalAPI.localapi_id == localapi_id).values(status=status)
        result = await db_session.execute(stmt)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return result.rowcount > 0
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating localapi status",
            error=e,
            error_code="DB_UPDATE_LOCALAPI_STATUS_FAILED",  
            status_code=500,
        ) from e
async def update_raspberry_status(raspberry_id: int, status: RaspberryStatus, db_session: AsyncSession, commit: bool = True) -> bool:
    """Update the status of a raspberry."""
    try:
        stmt = update(Raspberry).where(Raspberry.raspberry_id == raspberry_id).values(status=status)
        result = await db_session.execute(stmt)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return result.rowcount > 0
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating raspberry status",
            error=e,
            error_code="DB_UPDATE_RASPBERRY_STATUS_FAILED",
            status_code=500,
        ) from e

async def update_octoprint_status(octoprint_id: int, status: OctoPrintAPIStatus, db_session: AsyncSession) -> bool:
    """Update the status of a octoprint."""
    try:
        stmt = update(OctoPrintAPI).where(OctoPrintAPI.octoprint_id == octoprint_id).values(status=status)
        result = await db_session.execute(stmt)
        await db_session.commit()
        return result.rowcount > 0
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating octoprint status",
            error=e,
            error_code="DB_UPDATE_OCTOPRINT_STATUS_FAILED",
            status_code=500,
        ) from e
        
        
async def update_printer_status(printer_id: int, status: PrinterStatus, db_session: AsyncSession) -> bool:
    """Update the status of a printer."""
    try:
        stmt = update(Printer).where(Printer.printer_id == printer_id).values(status=status)
        result = await db_session.execute(stmt)
        await db_session.commit()
        return result.rowcount > 0
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating printer status",
            error=e,
            error_code="DB_UPDATE_PRINTER_STATUS_FAILED",
            status_code=500,
        ) from e
        
async def get_octoprint_by_id(octoprint_id: int, db_session: AsyncSession) -> Optional[OctoPrintAPI]:
    """
    Look up the OctoPrintAPI by ID, or return None if no match.
    """
    try:
        result = await db_session.execute(
            select(OctoPrintAPI)
            .where(OctoPrintAPI.octoprint_id == octoprint_id)
            .limit(1)
        )
        return result.scalar_one_or_none()
    
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting octoprint by id",
            error=e,
            error_code="DB_GET_OCTOPRINT_BY_ID_FAILED",
        ) from e
        
    
async def get_localapi_id_by_octoprint_id(octoprint_id: int, db_session: AsyncSession) -> Optional[int]:
    """Get the localapi_id for a given octoprint_id."""
    try:
        stmt = (
            select(LocalAPI.localapi_id)
            .join(Raspberry, LocalAPI.localapi_id == Raspberry.localapi_id)
            .join(OctoPrintAPI, Raspberry.raspberry_id == OctoPrintAPI.raspberry_id)
            .where(OctoPrintAPI.octoprint_id == octoprint_id)
            .limit(1)
        )
        result = await db_session.execute(stmt)
        localapi_id = result.scalar_one_or_none()
        if localapi_id is None:
            raise DBError(
                error_message="Localapi id not found",
                error=None,
                error_code="DB_LOCALAPI_ID_NOT_FOUND",
            )
        return localapi_id
    except Exception as e:
        raise DBError(
            error_message="Failed getting localapi id by octoprint id",
            error=e,
            error_code="DB_GET_LOCALAPI_ID_BY_OCTOPRINT_ID_FAILED",
        ) from e


async def get_localapi_id_by_printer_id(printer_id: int, db_session: AsyncSession) -> Optional[int]:
    """Get the localapi_id for a given printer_id."""
    try:
        stmt = (
            select(LocalAPI.localapi_id)
            .join(Raspberry, LocalAPI.localapi_id == Raspberry.localapi_id)
            .join(OctoPrintAPI, Raspberry.raspberry_id == OctoPrintAPI.raspberry_id)
            .join(Printer, OctoPrintAPI.octoprint_id == Printer.octoprint_id)
            .where(Printer.printer_id == printer_id)
            .limit(1)
        )
        result = await db_session.execute(stmt)
        localapi_id = result.scalar_one_or_none()
        if localapi_id is None:
            raise DBError(
                error_message="Localapi id not found",
                error=None,
                error_code="DB_LOCALAPI_ID_NOT_FOUND",
            )
        return localapi_id
    except Exception as e:
        raise DBError(
            error_message="Failed getting localapi id by printer id",
            error=e,
            error_code="DB_GET_LOCALAPI_ID_BY_PRINTER_ID_FAILED",
        ) from e

async def get_localapi_id_by_octoprint_id(octoprint_id: int, db_session: AsyncSession) -> Optional[int]:
    """Get the localapi_id for a given octoprint_id."""
    try:
        stmt = (
            select(LocalAPI.localapi_id)
            .join(Raspberry, LocalAPI.localapi_id == Raspberry.localapi_id)
            .join(OctoPrintAPI, Raspberry.raspberry_id == OctoPrintAPI.raspberry_id)
            .where(OctoPrintAPI.octoprint_id == octoprint_id)
            .limit(1)
        )
        result = await db_session.execute(stmt)
        localapi_id = result.scalar_one_or_none()
        if localapi_id is None:
            raise DBError(
                error_message="Localapi id not found",
                error=None,
                error_code="DB_LOCALAPI_ID_NOT_FOUND",
            )
        return localapi_id
    except Exception as e:
        raise DBError(
            error_message="Failed getting localapi id by octoprint id",
            error=e,
            error_code="DB_GET_LOCALAPI_ID_BY_OCTOPRINT_ID_FAILED",
        ) from e

async def get_localapi_id_by_raspberry_id(raspberry_id: int, db_session: AsyncSession) -> Optional[int]:
    """Get the localapi_id for a given raspberry_id."""
    try:
        stmt = select(Raspberry.localapi_id).where(Raspberry.raspberry_id == raspberry_id).limit(1)
        result = await db_session.execute(stmt)
        localapi_id = result.scalar_one_or_none()
        if localapi_id is None:
            raise DBError(
                error_message="Localapi id not found",
                error=None,
                error_code="DB_LOCALAPI_ID_NOT_FOUND",
            )
        return localapi_id
    except Exception as e:
        raise DBError(
            error_message="Failed getting localapi id by raspberry id",
            error=e,
            error_code="DB_GET_LOCALAPI_ID_BY_RASPBERRY_ID_FAILED",
        ) from e


# UNUSED (auto-commented): get_arm_row_from_id
# async def get_arm_row_from_id(arm_id: int, db_session: AsyncSession) -> Optional[Arm]:
    # """Get an arm row by arm_id."""
    # try:
        # stmt = select(Arm).where(Arm.arm_id == arm_id)
        # result = await db_session.execute(stmt)
        # localapi_id = result.scalar_one_or_none()
        # if localapi_id is None:
            # raise DBError(
                # error_message="Localapi id not found",
                # error=None,
                # error_code="DB_LOCALAPI_ID_NOT_FOUND",
            # )
        # return localapi_id
    # except Exception as e:
        # raise DBError(
            # error_message="Failed getting localapi id by raspberry id",
            # error=e,
            # error_code="DB_GET_LOCALAPI_ID_BY_RASPBERRY_ID_FAILED",
        # ) from e

