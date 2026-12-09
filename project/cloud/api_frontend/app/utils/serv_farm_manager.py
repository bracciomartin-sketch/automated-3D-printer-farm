# Common 
from threading import local
from common.backend_common.custom_exceptions import AppError, APIError, DBError, WorkflowError
from common.backend_common.flow_log import flow, ok
from common.backend_common.tables import (
    LocalAPI,
    LocalAPIStatus,
    Raspberry,
    RaspberryStatus,
    PrinterModel,
    FilamentType,
    FilamentColor,
    FilamentSpool,
    OctoPrintAPI,
    OctoPrintAPIStatus,
    PrinterStatus,
    Arm,
    ArmStatus,
)
from common.backend_common.step_logging import log_step, log_error
import common.backend_common.database_functions as COMMON_dbfunctions
from common.backend_common.db import AsyncSessionLocal
# APP LIBS
import utils.funct_database as FRONTEND_dbfunctions
import utils.funct_local as to_LOCALAPI_functions

# PIP LIBS
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from starlette.status import HTTP_302_FOUND, HTTP_303_SEE_OTHER


def _localapi_sync_ok(response: dict | None) -> bool:
    return isinstance(response, dict) and response.get("status") == "success"


def _localapi_sync_error(response: dict | None, fallback: str = "LocalAPI synchronization failed") -> str:
    if not isinstance(response, dict):
        return fallback
    return str(response.get("error") or fallback)


def _result(status: str, message: str, status_code: int = HTTP_302_FOUND) -> dict:
    return {"status": status, "message": message, "status_code": status_code}





async def add_localapi_service(
    *,
    localapi_name: str,
    localapi_ip: str,
    localapi_port: int,
) -> dict:
    
    
    async def delete_localapi_from_db(localapi_id: int):
        async with AsyncSessionLocal() as session1:
            async with session1.begin():
                await FRONTEND_dbfunctions.delete_localapi(session1, localapi_id)
    
    
    # 1. Verify if LocalAPI ip already exists in the database
    async with AsyncSessionLocal() as session1:
        localapi_id = await COMMON_dbfunctions.get_localapi_id_by_ip(localapi_ip, session1)
    if localapi_id:
        await log_error(
            step="add localapi",
            success_code="ERR",
            message="LocalAPI already exists",
        )
        raise WorkflowError(error_message="LocalAPI already exists", 
                            error_code="DB_LOCALAPI_ALREADY_EXISTS",
                            status_code=409)

    localapi = LocalAPI(
                name=localapi_name,
                ip=localapi_ip,
                port=localapi_port,
                status=LocalAPIStatus.INITIALIZING,
            )  
    
    # 2. Add LocalAPI to the database
    async with AsyncSessionLocal() as session3:
        async with session3.begin():
           new_localapi = await FRONTEND_dbfunctions.add_localapi(localapi, session3, commit=False)
           localapi_id = new_localapi.localapi_id
       
    # 3. Send ping to LocalAPI to verify if it is reachable
    try:
        response = await to_LOCALAPI_functions.send_ping_to_localapi(localapi_ip, localapi_port)
        print("response is", response)
        if response["status"] == "success":
            async with AsyncSessionLocal() as session4:
                async with session4.begin():
                    await COMMON_dbfunctions.update_localapi_status(localapi_id, LocalAPIStatus.ONLINE, session4, commit=False)
            return _result("success", "LocalAPI added successfully", HTTP_302_FOUND)
        else:
            await delete_localapi_from_db(localapi_id)
            return _result("warning", "LocalAPI could not be reached.", HTTP_303_SEE_OTHER)
    except APIError as e:
        
        await delete_localapi_from_db(localapi_id)
        return _result("warning", "LocalAPI could not be reached.", HTTP_303_SEE_OTHER)


async def add_raspberry_service(
    *,
    raspberry_name: str,
    raspberry_ip: str,
    localapi_id: int,
) -> dict:
    
    
    async def delete_raspberry_from_db(raspberry_id: int):
        async with AsyncSessionLocal() as session1:
            async with session1.begin():
                await FRONTEND_dbfunctions.delete_raspberry(session1, raspberry_id, commit=False)
                
    await log_step(step="add raspberry service", message="Starting add raspberry")

    # 0. Define new Raspberry Object
    raspberry = Raspberry(
        name=raspberry_name,
        ip=raspberry_ip,
        localapi_id=localapi_id,
        status=RaspberryStatus.INITIALIZING,
    )
    # 1. Add raspberry to DB
    async with AsyncSessionLocal() as session1:
        async with session1.begin():
            raspberry_existing = await FRONTEND_dbfunctions.add_raspberry(raspberry, session1, commit=False)
            localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(localapi_id, session1)
            raspberry_payload = {
                "raspberry_id": raspberry_existing.raspberry_id,
                "ip": raspberry_existing.ip,
                "name": raspberry_existing.name,
            }

    # 2. Send API request to LocalAPI to add Raspberry
    try:
        response = await to_LOCALAPI_functions.add_raspberry(localapi_data, raspberry_payload)
        if not _localapi_sync_ok(response):
            await delete_raspberry_from_db(raspberry_existing.raspberry_id)
            raise AppError(
                error_message=_localapi_sync_error(response, "Failed to add Raspberry to LocalAPI"),
                status_code=HTTP_302_FOUND,
            )
        async with AsyncSessionLocal() as session2:
            async with session2.begin():
                await COMMON_dbfunctions.update_raspberry_status(raspberry_existing.raspberry_id, RaspberryStatus.ONLINE, session2)
        return _result("success", "Raspberry added successfully", HTTP_302_FOUND)
    except APIError as e:
        await delete_raspberry_from_db(raspberry_existing.raspberry_id)
        return _result("warning", "Raspberry added in DB but failed to sync to LocalAPI", HTTP_302_FOUND)
        
        

async def add_robot_arm_service(
    *,
    localapi_id: int,
    arm_port: int
) -> dict:
    log_step(step="add robot arm service", message="Starting add robot arm")
    arm = Arm(
        port=arm_port,
        status=ArmStatus.OFFLINE,
        localapi_id=localapi_id,
        current_cleanup_id=None,
        last_activity=None, )

    async with AsyncSessionLocal() as session1: 
        async with session1.begin():
            localapi = await COMMON_dbfunctions.get_localapi_by_id(localapi_id, session1)
            created = await FRONTEND_dbfunctions.add_robot_arm(arm, session1, commit=False)

    return _result("success", "Robot arm added successfully", HTTP_302_FOUND)

async def add_printer_model_service(
    *,
    name: str,
    max_x: str,
    max_y: str,
    max_z: str,
    max_bed_temperature: str,
    max_extuder_temperature: str,
) -> dict:
    await log_step(step="add printer model service", message="Starting add printer model")
        
        
    printer_model = PrinterModel(
        name=name,
        max_x_mm=max_x,
        max_y_mm=max_y,
        max_z_mm=max_z,
        max_bed_temperature=max_bed_temperature,
        max_extruder_temperature=max_extuder_temperature,
    )
    async with AsyncSessionLocal() as session2:
        async with session2.begin():
            printer_model_existing = await FRONTEND_dbfunctions.add_printer_model(printer_model, session2, commit=False)
            return _result("success", "Printer model added successfully", HTTP_302_FOUND)   



async def add_filament_service(
    filament_name: str,
    extruder_temp: float,
    bed_temp: float,
) -> dict:
    await log_step(step="add filament service", message="Starting add filament")
    filament = FilamentType(
            name=filament_name,
            extruder_temperature=extruder_temp,
            bed_temperature=bed_temp,
        ) 
    async with AsyncSessionLocal() as session2:
        async with session2.begin():
            filament_existing = await FRONTEND_dbfunctions.add_filament(filament, session2)
            return _result("success", "Filament added successfully", HTTP_302_FOUND)



async def add_filament_color_service(
    *,
    color_name: str,
) -> dict:

    new_color = FilamentColor(name=color_name)
    async with AsyncSessionLocal() as session2:
        async with session2.begin():
            result = await FRONTEND_dbfunctions.add_filament_color(new_color, session2,commit=False)
    return _result("success", "Filament color added successfully", HTTP_302_FOUND)


async def add_octoprint_service(
    octoprint_name: str,
    octoprint_port: int,
    octoprint_api_key: str,
    raspberry_id: str,

) -> dict:
    
    async def delete_octoprint_from_db(octoprint_id: int):
        async with AsyncSessionLocal() as session1:
            async with session1.begin():
                await FRONTEND_dbfunctions.delete_octoprint(octoprint_id, session1, commit=False)
                await log_error(
                    step="add octoprint service",
                    success_code="ERR",
                    message="OctoPrint deleted from DB",
                    error=None,
                )
    
    new_octoprint = {
        "octoprint_name": octoprint_name,
        "octoprint_port": octoprint_port,
        "octoprint_api_key": octoprint_api_key,
        "raspberry_id": raspberry_id,
    }
    
    # 1. Add OctoPrint to DB
    async with AsyncSessionLocal() as session1:
        async with session1.begin():
            localapi_id = await COMMON_dbfunctions.get_localapi_id_by_raspberry_id(int(raspberry_id), session1)
            localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(int(localapi_id), session1)
            octoprint = await FRONTEND_dbfunctions.add_octoprint(new_octoprint, session1, commit=False)
    #return _result("success", "OctoPrint added successfully", HTTP_302_FOUND)

    # 2. Sync OctoPrint to LocalAPI
    octoprint_payload = {
                    "raspberry_id": int(raspberry_id),
                    "octoprint_id": int(octoprint.octoprint_id),
                    "port": int(octoprint_port),
                    "api-key": octoprint_api_key,
                }
    try: 
        post_response = await to_LOCALAPI_functions.add_octoprint(localapi_data, octoprint_payload)
        print("post_response is", post_response)
        if (post_response.get("status") == "error"):
            print("delete1")
            await delete_octoprint_from_db(octoprint.octoprint_id)
            return _result(
                "warning",
                _localapi_sync_error(post_response),
                HTTP_302_FOUND,
            )
        elif (post_response.get("status") == "online"):
            async with AsyncSessionLocal() as session2:
                async with session2.begin():
                    print("delete2")
                    await COMMON_dbfunctions.update_octoprint_status(int(octoprint.octoprint_id), OctoPrintAPIStatus.ONLINE, session2)
            return _result("success", "OctoPrint added successfully", HTTP_302_FOUND)
        else:
            await delete_octoprint_from_db(octoprint.octoprint_id)
            return _result("warning", "Unknown error adding OctoPrint", HTTP_302_FOUND)
    except APIError as e:
        await delete_octoprint_from_db(octoprint.octoprint_id)
        return _result("warning", "Octoprint API could not be reached.", HTTP_302_FOUND)
    except Exception as e:
        await delete_octoprint_from_db(octoprint.octoprint_id)
        return _result("warning", "Error adding OctoPrint", HTTP_302_FOUND)




async def add_printer_service(
    octoprint_id: str,
    printer_name: str,
    serial_port: str,
    baudrate: int,
    model_id: str,
    printer_position: str,
) -> dict:
    async def _delete_printer_from_db(printer_id: int) -> None:
        async with AsyncSessionLocal() as session:
            async with session.begin():
                await FRONTEND_dbfunctions.delete_printer(printer_id, session, commit=False)
                await log_error(
                    step="add printer service",
                    success_code="ERR",
                    message="Printer deleted from DB",
                    error=None,
                )
    printer_payload = {
            "octoprint_id": octoprint_id,
            "name": printer_name,
            "serial_port": serial_port,
            "baudrate": int(baudrate),
            "model_id": model_id,
            "position": printer_position,
        }
    
    # 1. Add printer to DB
    async with AsyncSessionLocal() as session1:
        async with session1.begin():
            print('octoprint_id', octoprint_id)
            octoprint_row = await COMMON_dbfunctions.get_octoprint_by_id(int(octoprint_id), session1)
            if octoprint_row is None:
                raise DBError(error_message="OctoPrint not found for LocalAPI sync", error=None, error_code="DB_OCTOPRINT_NOT_FOUND")
            raspberry_row = await COMMON_dbfunctions.get_raspberry_by_id(octoprint_row.raspberry_id, session1)
            if raspberry_row is None:
                raise DBError(error_message="Raspberry not found for LocalAPI sync", error=None, error_code="DB_RASPBERRY_NOT_FOUND")
            print("raspberry id", raspberry_row.raspberry_id)
            localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(raspberry_row.localapi_id, session1)
            if localapi_data is None:
                raise DBError(error_message="LocalAPI connection data not found", error=None, error_code="DB_LOCALAPI_CONNECTION_DATA_NOT_FOUND")
            #print("localapi id", localapi_data["localapi_id"])
            printer = await FRONTEND_dbfunctions.add_printer_to_octoprint(printer_payload, session1, commit=False)
            print("printer is", printer)
            printer_id = printer.printer_id
            
            
    printer_payload["printer_id"] = printer_id
    
    
    # Sync printer to LocalAPI
    localapi_response: dict | None = None
    try:
        localapi_response = await to_LOCALAPI_functions.add_printer(localapi_data, printer_payload)
        print("localapi_response is", localapi_response)
        """if not _localapi_sync_ok(localapi_response):
            await _delete_printer_from_db(printer_id)
            return _result(
                "warning",
                _localapi_sync_error(localapi_response),
                HTTP_302_FOUND,
            )"""
        async with AsyncSessionLocal() as session2:
            async with session2.begin():
                await COMMON_dbfunctions.update_printer_status(printer_id, PrinterStatus.ONLINE, session2)
        print("localapi_response is", localapi_response)
        await log_step(step="add printer service", success_code="OK", message="Printer added successfully")
        return _result("success", "Printer added successfully", HTTP_302_FOUND)  
    except APIError as e:
        await _delete_printer_from_db(printer_id)
        return _result(
            "warning",
            _localapi_sync_error(localapi_response),
            HTTP_302_FOUND,
        )


    
    """if not _localapi_sync_ok(localapi_response) :
        await _delete_printer_from_db(printer_id)
        return _result(
            "warning",
            _localapi_sync_error(localapi_response),
            HTTP_302_FOUND,
        )

    async with AsyncSessionLocal() as session2:
        async with session2.begin():
            await COMMON_dbfunctions.update_printer_status(
                printer_id,
                PrinterStatus.ONLINE,
                session2)
    return _result("success", "Printer added successfully", HTTP_302_FOUND)"""
    
    
    
    
    
    """
    try:
        printer_payload = {
            "octoprint_id": octoprint_id,
            "name": printer_name,
            "serial_port": serial_port,
            "baudrate": int(baudrate),
            "model_id": model_id,
            "position": printer_position,
        }
        async with AsyncSessionLocal() as session1:
            async with session1.begin():
                printer, duplicate_reason = await FRONTEND_dbfunctions.add_printer_to_octoprint(printer_payload, session1)
        if printer is None:
            reason_map = {
                "octoprint_not_found": "Selected OctoPrint does not exist.",
                "octoprint_has_printer": "Selected OctoPrint already has a printer.",
                "serial_invalid": "Serial port must be one of /dev/ttyUSB0-3.",
                "serial_conflict": "This serial port is already used on the selected Raspberry.",
                "printer_position": "A printer already occupies this position on the selected LocalAPI.",
                "printer_unique": "A printer with this name/serial already exists on this OctoPrint.",
                None: "Failed to add printer.",
            }
            raise DBError(
                error_message=reason_map.get(duplicate_reason, reason_map[None]),
                error=None,
                error_code="DB_PRINTER_NOT_ADDED",
            )
    except DBError as e:
        raise
    except Exception as e:  
        raise AppError(error_message="Error adding printer to DB", status_code=HTTP_302_FOUND, error=e)

    try:
        async with AsyncSessionLocal() as session2:
            async with session2.begin():
                octoprint_row = await COMMON_dbfunctions.get_octoprint_by_id(int(octoprint_id), session2)
                if octoprint_row is None:
                    raise DBError(error_message="OctoPrint not found for LocalAPI sync", error=None, error_code="DB_OCTOPRINT_NOT_FOUND")
                raspberry_row = await COMMON_dbfunctions.get_raspberry_by_id(octoprint_row.raspberry_id, session2)
                if raspberry_row is None:
                    raise DBError(error_message="Raspberry not found for LocalAPI sync", error=None, error_code="DB_RASPBERRY_NOT_FOUND")
                localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(raspberry_row.localapi_id, session2)
                if localapi_data is None:
                    raise DBError(error_message="LocalAPI connection data not found", error=None, error_code="DB_LOCALAPI_CONNECTION_DATA_NOT_FOUND")

        printer_payload = {
            "octoprint_id": int(octoprint_id),
            "printer_id": printer.printer_id,
            "name": printer_name,
            "serial_port": serial_port,
            "baudrate": int(baudrate),
            "position": str(printer_position),
        }
        
    except DBError as e:
        raise
    
    try:
        localapi_response = await to_LOCALAPI_functions.add_printer(localapi_data, printer_payload)
        if not _localapi_sync_ok(localapi_response):
            return _result(
                "warning",
                _localapi_sync_error(localapi_response, "Printer added in DB but failed to sync to LocalAPI"),
                HTTP_302_FOUND,
            )

        printer_status = str((localapi_response.get("data") or {}).get("status", "")).lower()
        resolved_printer_status = PrinterStatus.ONLINE
        
        
        if printer_status == "offline":
            resolved_printer_status = PrinterStatus.OFFLINE
        async with AsyncSessionLocal() as session3:
            async with session3.begin():
                await COMMON_dbfunctions.update_printer_status(
                    printer.printer_id,
                    resolved_printer_status,
                    session3,
                )
    except AppError:
        raise
    except Exception as e:
        raise AppError(
            error_message="Printer added in DB but failed to sync to LocalAPI",
            status_code=HTTP_302_FOUND,
            error=e,
        )

    return _result("success", "Printer added successfully", HTTP_302_FOUND)
    """

async def add_printer_filament_service(
    *,
    octoprint_id: str,
    filament_type_id: str,
    filament_color_id: str,
    grams_value: float | None,
    use_filament_plugin: bool,
) -> dict:
    octoprint_id_int = int(octoprint_id)
    requested_grams = 1 if use_filament_plugin else int(grams_value or 0)

    try:
        async with AsyncSessionLocal() as db_session:
            async with db_session.begin():
                spool = await FRONTEND_dbfunctions.assign_filament_to_octoprint(
                    octoprint_id=octoprint_id_int,
                    filament_type_id=int(filament_type_id),
                    filament_color_id=int(filament_color_id),
                    filament_grams=requested_grams,
                    use_filament_plugin=use_filament_plugin,
                    db_session=db_session,
                    commit=False,
                )
                localapi_data = await FRONTEND_dbfunctions.get_localapi_data_for_octoprint(
                    octoprint_id_int,
                    db_session,
                )
                spool_id = spool.filament_spool_id
    except DBError as e:
        await log_error(step="add printer filament service", success_code="ERR", message="Error adding filament to DB", error=e)
        raise AppError(error_message=str(e), status_code=HTTP_302_FOUND, error=e)

    filament_payload = {
        "octoprint_id": octoprint_id_int,
        "spool_id": int(spool_id),
        "filament_type_id": int(filament_type_id),
        "filament_color_id": int(filament_color_id),
        "filament_grams": requested_grams,
        "plugin_actif": bool(use_filament_plugin),
    }

    try:
        localapi_response = await to_LOCALAPI_functions.add_printer_filament(localapi_data, filament_payload)
        # update filament grams from plugin to db


        
    except APIError as e:
        await delete_filament_spool_from_db(spool_id)
        raise APIError(error_message="Failed to sync filament to LocalAPI", error=e)
        
    if not _localapi_sync_ok(localapi_response):
        await delete_filament_spool_from_db(spool_id)
        raise APIError(error_message=_localapi_sync_error(localapi_response, "LocalAPI sync failed"))
    if use_filament_plugin:
        plugin_grams = localapi_response["filament_grams"]
        async with AsyncSessionLocal() as db_session:
                async with db_session.begin():
                    await FRONTEND_dbfunctions.update_filament_spool_grams(
                        spool_id=spool_id,
                        filament_grams=plugin_grams,
                        db_session=db_session,
                    )
                
    async def delete_filament_spool_from_db(spool_id: int):
        async with AsyncSessionLocal() as db_session:
            async with db_session.begin():
                await FRONTEND_dbfunctions.delete_filament_spool(spool_id, db_session, commit=False)
                await log_error(step="add printer filament service", success_code="ERR", message="Filament spool deleted from DB", error=None)
        

        
    return _result("success", "Printer filament assigned successfully", HTTP_302_FOUND)

    
    
    
    """octoprint_id_int = int(octoprint_id)
    requested_grams = 1 if use_filament_plugin else int(grams_value or 0)
    async with AsyncSessionLocal() as db_session:
        async with db_session.begin():
            spool = await FRONTEND_dbfunctions.assign_filament_to_printer(
                octoprint_id=octoprint_id_int,
                filament_type_id=int(filament_type_id),
                filament_color_id=int(filament_color_id),
                filament_grams=requested_grams,
                use_filament_plugin=use_filament_plugin,
                db_session=db_session,
            )
            buf = 
                octoprint_id_int,
                db_session,
            )
            print("buf is", buf)
            localapi_data = buf
            spool_id = spool.filament_spool_id

    try:
        filament_payload = {
            "octoprint_id": int(octoprint_id),
            "spool_id": int(spool_id),
            "filament_type_id": int(filament_type_id),
            "filament_color_id": int(filament_color_id),
            "filament_grams": requested_grams,
            "plugin_actif": bool(use_filament_plugin),
        }
        localapi_response = await to_LOCALAPI_functions.add_printer_filament(localapi_data, filament_payload)
        resp = True
    except APIError as e:
        resp = False
        pass
    
    try:
        
        if use_filament_plugin:
            if resp == True:
                localapi_data_payload = localapi_response.get("data") or {}
                plugin_grams = localapi_data_payload.get("filament_grams")
                if plugin_grams is not None:
                    async with AsyncSessionLocal() as db_session:
                        async with db_session.begin():
                            await FRONTEND_dbfunctions.update_filament_spool_grams(
                                spool_id=spool_id,
                                filament_grams=int(plugin_grams),
                                db_session=db_session,
                            )

            plugin_error = localapi_data_payload.get("plugin_error")
            if plugin_error:
                return _result(
                    "warning",
                    "Filament saved, but plugin grams could not be fetched from LocalAPI",
                    HTTP_302_FOUND,
                )
    except AppError:
        raise

    return _result("success", "Printer filament assigned successfully", HTTP_302_FOUND)
    """


async def delete_printer_filament_service(
    *,
    spool_id: int
) -> dict:
    flow("ACTION", "==========Delete Printer Filament==========")
    ok("ACTION", f"Spool ID: {spool_id}")
    
    async with AsyncSessionLocal() as db_session:
        async with db_session.begin():
            octoprint_id = await FRONTEND_dbfunctions.get_spool_octoprint_id(spool_id, db_session)
            localapi_id = await COMMON_dbfunctions.get_localapi_id_by_octoprint_id(octoprint_id, db_session)
            localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(localapi_id, db_session)
            delete_result = await FRONTEND_dbfunctions.delete_filament_spool(spool_id, db_session, commit=False)

           
           
    try:
        localapi_response = await to_LOCALAPI_functions.delete_printer_filament(localapi_data, octoprint_id)
        return _result("success", "Filament deleted from LocalAPI successfully", HTTP_302_FOUND)
    except APIError as e:
        log_error(step="delete printer filament service", success_code="ERR", message="Error deleting filament from LocalAPI", error=e)
        return _result("warning", "Filament deleted from DB but failed to delete from LocalAPI", HTTP_302_FOUND)
           
           
           
           
           
            
    try:
        octoprint_id = await FRONTEND_dbfunctions.get_spool_octoprint_id(spool_id, db_session)
        if octoprint_id is None:
            return _result(
                "warning",
                "No filament spool found for this spool ID in DB",
                HTTP_302_FOUND,
            )
        localapi_id = await COMMON_dbfunctions.get_localapi_id_by_octoprint_id(octoprint_id, db_session)
        if localapi_id is None:
            raise AppError(error_message="Failed to resolve LocalAPI for filament sync", status_code=HTTP_302_FOUND)
        localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(localapi_id, db_session)
        if localapi_data is None:
            raise AppError(error_message="LocalAPI connection data not found", status_code=HTTP_302_FOUND)
        localapi_response = await to_LOCALAPI_functions.delete_printer_filament(localapi_data, octoprint_id)
        if not _localapi_sync_ok(localapi_response):
            return _result(
                "warning",
                _localapi_sync_error(localapi_response, "Failed to delete filament from LocalAPI"),
                HTTP_302_FOUND,
            )
    except AppError:
        raise
    except Exception as e:
        return _result("warning", "Failed to delete filament from LocalAPI", HTTP_302_FOUND)

    try:
        delete_result, delete_error = await FRONTEND_dbfunctions.delete_filament_spool(spool_id, db_session)
        if not delete_result:
            if delete_error == "filament_spool_not_found":
                return _result(
                    "warning",
                    "No filament spool found for this spool ID in DB",
                    HTTP_302_FOUND,
                )
            raise AppError(error_message="Error deleting printer filament from DB", status_code=HTTP_302_FOUND)
    except AppError:
        raise
    except Exception as e:
        await db_session.rollback()
        raise AppError(error_message="Error deleting printer filament from DB", status_code=HTTP_302_FOUND, error=e)

    return _result("success", "Printer filament deleted successfully", HTTP_302_FOUND)


async def delete_printer_service(
    printer_id: int,
) -> dict:
    
    async with AsyncSessionLocal() as session1:
        async with session1.begin():
            localapi_id = await COMMON_dbfunctions.get_localapi_id_by_printer_id(printer_id, session1)
            if localapi_id is None:
                raise AppError(error_message="Failed to resolve LocalAPI for printer", status_code=HTTP_302_FOUND)
            localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(localapi_id, session1)
            if localapi_data is None:
                raise AppError(error_message="LocalAPI connection data not found", status_code=HTTP_302_FOUND)
            result = await FRONTEND_dbfunctions.delete_printer(printer_id, session1,commit=False)

       
    try:
        print("localapi_data is", localapi_data)
        localapi_response = await to_LOCALAPI_functions.delete_printer(localapi_data, printer_id)
        return _result("success", "Printer deleted successfully", HTTP_302_FOUND)
    except APIError as e:
        log_error(step="delete printer service", success_code="ERR", message="Error deleting printer from LocalAPI", error=e)
        return _result("warning", "Printer deleted from DB but failed to delete from LocalAPI", HTTP_302_FOUND)




async def delete_octoprint_service(
    octoprint_id: int,
) -> dict:
    
    
    async with AsyncSessionLocal() as session1:
        async with session1.begin():
            localapi_id = await COMMON_dbfunctions.get_localapi_id_by_octoprint_id(octoprint_id, session1)
            print("localapi_id is", localapi_id)
            localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(localapi_id, session1)
            print("localapi_data is", localapi_data)
            reason = await FRONTEND_dbfunctions.delete_octoprint(octoprint_id, session1, commit=False)
            print("reason is", reason)
    
    
    
    try:
        localapi_response = await to_LOCALAPI_functions.delete_octoprint(localapi_data, octoprint_id)
        response = True
        return _result("success", "OctoPrint deleted successfully", HTTP_302_FOUND)
    except APIError as e:
        response = False
        log_error(step="delete octoprint service", success_code="ERR", message="Error deleting OctoPrint from LocalAPI", error=e)
        return _result("warning", "Octoprint deleted from DB but failed to delete from LocalAPI", HTTP_302_FOUND)
    


async def delete_localapi_service(
    *,
    localapi_id: str
) -> dict:
    
    # 0. Get LocalAPI data to send ping to
    async with AsyncSessionLocal() as session1:
        async with session1.begin():
            localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(localapi_id, session1)
            await log_step(step="fetch apirequestdata to localapi", message="LocalAPI data fetched")
    
    # 1. Sends Ping API request to LocalAPI to see if it is reachable
    try:
        response = await to_LOCALAPI_functions.send_ping_to_localapi(
            localapi_data["localapi_ip"], localapi_data["localapi_port"])
        await log_step(step="send ping to localapi", message="Ping sent to LocalAPI")
    except APIError as e:
        # 1.1 If not reachable, logs the error, deletes the LocalAPI from the database and returns a warning
        await log_error(
            step="send ping to localapi",
            message="Error pinging the LocalAPI",
            error=e,
        )
        # 1.2 Deletes the LocalAPI from the database
        async with AsyncSessionLocal() as session2:
            async with session2.begin():
                
                await FRONTEND_dbfunctions.delete_localapi(session2, localapi_id)
                await log_step(step="delete DB localapi", message="LocalAPI deleted from database")
        return _result(
            "warning",
            "LocalAPI removed from the database. LocalAPI could not be reached.",
            HTTP_303_SEE_OTHER  )

    async with AsyncSessionLocal() as session3:
        async with session3.begin():
            await FRONTEND_dbfunctions.delete_localapi(session3, localapi_id)
            await log_step(step="delete DB localapi", message="LocalAPI deleted from database")
    return _result(
        "success",
        "LocalAPI deleted successfully",
        HTTP_302_FOUND,
    )
    # ============================
 

async def delete_raspberry_service(
    raspberry_id: int,
) -> dict:
    # 1. Delete Raspberry from LocalAPI
    async with AsyncSessionLocal() as session1:
        async with session1.begin():
            localapi_id = await COMMON_dbfunctions.get_localapi_id_by_raspberry_id(raspberry_id, session1)
            localapi_data = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi(localapi_id, session1)
            result = await FRONTEND_dbfunctions.delete_raspberry(session1, raspberry_id, commit=False)

            
    # 2. Send API request to LocalAPI to delete Raspberry
    try:
        localapi_response = await to_LOCALAPI_functions.delete_raspberry(localapi_data, raspberry_id)
        return _result("success", "Raspberry deleted successfully", HTTP_302_FOUND)
    except APIError as e: 
        return _result("warning", "Raspberry deleted in DB but failed to sync to LocalAPI", HTTP_302_FOUND)

    


async def delete_robot_arm_service(
    *,
    arm_id: int
) -> dict:
    async with AsyncSessionLocal() as session1:
        async with session1.begin():
            result = await FRONTEND_dbfunctions.delete_robot_arm(arm_id, session1,commit=False)
    return _result("success", "Robot arm deleted successfully", HTTP_302_FOUND)
