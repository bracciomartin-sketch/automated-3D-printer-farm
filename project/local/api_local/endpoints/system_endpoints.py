from __future__ import annotations


from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from utils.flow_log import flow, ok, err, warn, flow_end
from config import get_httpx_client
from utils.initiation import get_wireguard_info
from utils.system_objects import FilamentPluginClient, OctoPrintInstance, Printer, Raspberry
from utils.initiation import print_localapi_setup
router = APIRouter(prefix="/system", tags=["system"])


@router.get("/ping")
async def ping() -> dict:
    print("ping received")
    return {"message": "Local API is running", "status": "success", "status_code": 200}


@router.get("/vpn-info")
async def vpn_info() -> dict:
    info = get_wireguard_info()
    return {"status": "success", "vpn": info}


class AddRaspberryBody(BaseModel):
    raspberry_id: int
    ip: str
    name: str
    max_instances: int = 4
    
@router.post("/add-raspberry")
async def add_raspberry(request: Request, body: AddRaspberryBody) -> dict:
    flow("ACTION", "==========Add Raspberry==========")
    ok("LocalAPI", "add-raspberry RECEIVED from Cloud", raspberry_id=body.raspberry_id, ip=body.ip, name=body.name, max_instances=body.max_instances)
    local_api = request.app.state.local_api
    try:
        rasp = Raspberry(
            raspberry_id=body.raspberry_id,
            ip=body.ip,
            name=body.name,
            max_instances=body.max_instances,
        )
        local_api.add_raspberry(rasp)
        await print_localapi_setup(local_api)
        ok("LocalAPI", "add-raspberry SUCCESS", raspberry_id=body.raspberry_id, ip=body.ip, name=body.name, max_instances=body.max_instances)
        flow_end("ACTION", "==========Add Raspberry==========")
        return {"message": "Raspberry added", "status": "success", "raspberry_id": body.raspberry_id}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to add raspberry: {exc}") from exc


class AddFilamentBody(BaseModel):
    type: str
    color: str
    remaining_g: int


class AddOctoBody(BaseModel):
    raspberry_id: int
    octoprint_id: int
    port: int
    api_key: str = Field(alias="api-key")

@router.post("/add-octoprint")
async def add_octoprint(request: Request, body: AddOctoBody) -> dict:
    flow("ACTION", "==========Add OctoPrint==========")
    ok("LocalAPI", "add-octoprint RECEIVED from Cloud", raspberry_id=body.raspberry_id, octoprint_id=body.octoprint_id, port=body.port, api_key=body.api_key)
    local_api = request.app.state.local_api
    try:
        raspberry = local_api.raspberries[body.raspberry_id]
        octo = OctoPrintInstance(
            octo_id=body.octoprint_id,
            ip=raspberry.ip,
            port=body.port,
            api_key=body.api_key,
        )
        local_api.add_octo_to_raspberry(body.raspberry_id, octo)
        # Get Octooprint status: 
        status = await octo.get_octoprint_status()
        await print_localapi_setup(local_api)
        ok("LocalAPI", "add-octoprint SUCCESS", raspberry_id=body.raspberry_id, octoprint_id=body.octoprint_id, port=body.port, api_key=body.api_key)
        flow_end("ACTION", "==========Add OctoPrint==========")
        return {"message": "OctoPrint added", "status": status.get("status"), "error": status.get("error"), "octoprint_id": body.octoprint_id}
    
    
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Raspberry not found for id={body.raspberry_id}") from exc
    except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to add OctoPrint: {exc}") from exc

class AddPrinterBody(BaseModel):
    octoprint_id: int
    printer_id: int
    name: str
    position: str
    serial_port: str
    baudrate: int


@router.post("/add-printer")
async def add_printer(request: Request, body: AddPrinterBody) -> dict:
    flow("ACTION", "==========Add Printer==========")
    ok("LocalAPI", "add-printer RECEIVED from Cloud", octoprint_id=body.octoprint_id, printer_id=body.printer_id, name=body.name, position=body.position, serial_port=body.serial_port, baudrate=body.baudrate)
    local_api = request.app.state.local_api
    try:
        octo = local_api.octos[body.octoprint_id]
        printer = Printer(
            printer_id=body.printer_id,
            name=body.name,
            position=body.position,
            serial_port=body.serial_port,
            baudrate=body.baudrate,
        )
        local_api.add_printer(printer)
        local_api.link_octo_to_printer(body.octoprint_id, body.printer_id)
        status = await octo.get_printer_status()
        await print_localapi_setup(local_api)
        ok("LocalAPI", "add-printer SUCCESS", octoprint_id=body.octoprint_id, printer_id=body.printer_id, name=body.name, position=body.position, serial_port=body.serial_port, baudrate=body.baudrate)
        flow_end("ACTION", "==========Add Printer==========")
        return {
            "message": "Printer added",
            "status": status.get("status"),
            "error": status.get("error"),
            "printer_id": body.printer_id,
        }
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"OctoPrint not found for id={body.octoprint_id}") from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to add printer: {exc}") from exc

class DeleteRaspberryBody(BaseModel):
    raspberry_id: int

@router.post("/delete-raspberry")
async def delete_raspberry(request: Request, body: DeleteRaspberryBody) -> dict:
    flow("ACTION", "==========Delete Raspberry==========")
    ok("LocalAPI", "delete-raspberry RECEIVED from Cloud", raspberry_id=body.raspberry_id)
    local_api = request.app.state.local_api
    raspberry = local_api.raspberries.get(body.raspberry_id)
    if raspberry is None:
        raise HTTPException(status_code=404, detail=f"Raspberry not found for id={body.raspberry_id}")

    # Shutdown every linked printer before deleting hierarchy.
    for octo in list(raspberry.instances.values()):
        if octo.printer:
            try:
                await local_api.shutdown_printer(octo.printer.printer_id)
            except Exception as exc:
                raise HTTPException(
                    status_code=502,
                    detail=f"Failed to shutdown printer {octo.printer.printer_id}: {exc}",
                ) from exc
            local_api.printers.pop(octo.printer.printer_id, None)
            local_api._locks.pop(octo.printer.printer_id, None)
        local_api.octos.pop(octo.octo_id, None)

    local_api.raspberries.pop(body.raspberry_id, None)
    
    # print print_localapi_setup
    await print_localapi_setup(local_api)
    ok("LocalAPI", "delete-raspberry SUCCESS", raspberry_id=body.raspberry_id)
    flow_end("ACTION", "==========Delete Raspberry==========")
    return {"message": "Raspberry deleted", "status": "success", "raspberry_id": body.raspberry_id}


class DeleteOctoBody(BaseModel):
    octoprint_id: int

@router.post("/delete-octoprint")
async def delete_octoprint(request: Request, body: DeleteOctoBody) -> dict:
    flow("ACTION", "==========Delete OctoPrint==========")
    ok("LocalAPI", "delete-octoprint RECEIVED from Cloud", octoprint_id=body.octoprint_id)
    local_api = request.app.state.local_api
    octo = local_api.octos.get(body.octoprint_id)
    if octo is None:
        raise HTTPException(status_code=404, detail=f"OctoPrint not found for id={body.octoprint_id}")

    if octo.printer is not None:
        try:
            await local_api.shutdown_printer(octo.printer.printer_id)
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to shutdown printer {octo.printer.printer_id}: {exc}",
            ) from exc
        local_api.printers.pop(octo.printer.printer_id, None)
        local_api._locks.pop(octo.printer.printer_id, None)
        octo.printer = None

    for raspberry in local_api.raspberries.values():
        raspberry.instances.pop(body.octoprint_id, None)
    local_api.octos.pop(body.octoprint_id, None)
    await print_localapi_setup(local_api)
    ok("LocalAPI", "delete-octoprint SUCCESS", octoprint_id=body.octoprint_id)
    flow_end("ACTION", "==========Delete OctoPrint==========")
    return {"message": "OctoPrint deleted", "status": "success", "octoprint_id": body.octoprint_id}


class DeletePrinterBody(BaseModel):
    printer_id: int

@router.post("/delete-printer")
async def delete_printer(request: Request, body: DeletePrinterBody) -> dict:
    flow("ACTION", "==========Delete Printer==========")
    ok("LocalAPI", "delete-printer RECEIVED from Cloud", printer_id=body.printer_id)
    local_api = request.app.state.local_api
    printer = local_api.printers.get(body.printer_id)
    if printer is None:
        raise HTTPException(status_code=404, detail=f"Printer not found for id={body.printer_id}")

    try:
        await local_api.shutdown_printer(body.printer_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to shutdown printer {body.printer_id}: {exc}") from exc

    for octo in local_api.octos.values():
        if octo.printer and octo.printer.printer_id == body.printer_id:
            octo.printer = None
            octo.current_job = None
            break

    local_api.printers.pop(body.printer_id, None)
    local_api._locks.pop(body.printer_id, None)
    await print_localapi_setup(local_api)
    ok("LocalAPI", "delete-printer SUCCESS", printer_id=body.printer_id)
    flow_end("ACTION", "==========Delete Printer==========")
    return {"message": "Printer deleted", "status": "success", "printer_id": body.printer_id}

class DeleteSpoolBody(BaseModel):
    spool_id: int

@router.post("/delete-spool")
async def delete_spool(request: Request, body: DeleteSpoolBody) -> dict:
    flow("ACTION", "==========Delete Spool==========")
    ok("LocalAPI", "delete-spool RECEIVED from Cloud", spool_id=body.spool_id)
    local_api = request.app.state.local_api
    spool = local_api.spools.pop(body.spool_id, None)
    if spool is None:
        raise HTTPException(status_code=404, detail=f"Spool not found for id={body.spool_id}")
    await print_localapi_setup(local_api)
    ok("LocalAPI", "delete-spool SUCCESS", spool_id=body.spool_id)
    flow_end("ACTION", "==========Delete Spool==========")
    return {"message": "Spool deleted", "status": "success", "spool_id": body.spool_id}


class AddPrinterFilamentBody(BaseModel):
    octoprint_id: int
    filament_type_id: int
    filament_color_id: int
    filament_grams: int
    plugin_actif: bool


@router.post("/add-printer-filament")
async def add_printer_filament(request: Request, body: AddPrinterFilamentBody) -> dict:
    flow("ACTION", "==========Add Printer Filament==========")
    ok("LocalAPI", "add-printer-filament RECEIVED from Cloud", octoprint_id=body.octoprint_id, filament_type_id=body.filament_type_id, filament_color_id=body.filament_color_id, filament_grams=body.filament_grams, plugin_actif=body.plugin_actif)
    local_api = request.app.state.local_api
    octo = local_api.octos.get(body.octoprint_id)
    if octo is None:
        raise HTTPException(status_code=404, detail=f"OctoPrint not found for id={body.octoprint_id}")

    plugin_error = None
    resolved_grams = int(body.filament_grams)
    if body.plugin_actif:
        octo.filament_plugin = FilamentPluginClient(
            base_url=octo.base_url,
            headers=octo.headers,
            filament_color=str(body.filament_color_id),
            filament_material=str(body.filament_type_id),
            filament_remaining_grams=resolved_grams,
        )
        try:
            http_client = await get_httpx_client()
            resolved_grams = int(await octo.filament_plugin.get_remaining_grams(http_client))
        except Exception as exc:
            plugin_error = str(exc)
            # Keep supplied grams if plugin cannot be reached.
            resolved_grams = int(body.filament_grams)
    else:
        octo.filament_plugin = None

    local_api.spools[body.octoprint_id] = {
        "octoprint_id": body.octoprint_id,
        "filament_type_id": body.filament_type_id,
        "filament_color_id": body.filament_color_id,
        "filament_grams": resolved_grams,
        "plugin_actif": body.plugin_actif,
    }
    await print_localapi_setup(local_api)   
    ok("LocalAPI", "add-printer-filament SUCCESS", octoprint_id=body.octoprint_id, filament_type_id=body.filament_type_id, filament_color_id=body.filament_color_id, filament_grams=body.filament_grams, plugin_actif=body.plugin_actif)
    flow_end("ACTION", "==========Add Printer Filament==========")
    return {
        "message": "Printer filament updated",
        "status": "success",
        "octoprint_id": body.octoprint_id,
        "filament_grams": resolved_grams,
        "plugin_error": plugin_error,
    }


class DeletePrinterFilamentBody(BaseModel):
    octoprint_id: int


@router.post("/delete-printer-filament")
async def delete_printer_filament(request: Request, body: DeletePrinterFilamentBody) -> dict:
    flow("ACTION", "==========Delete Printer Filament==========")
    ok("LocalAPI", "delete-printer-filament RECEIVED from Cloud", octoprint_id=body.octoprint_id)
    local_api = request.app.state.local_api
    spool = local_api.spools.pop(body.octoprint_id, None)
    if spool is None:
        raise HTTPException(status_code=404, detail=f"Filament not found for octoprint_id={body.octoprint_id}")
    octo = local_api.octos.get(body.octoprint_id)
    if octo is not None:
        octo.filament_plugin = None
    await print_localapi_setup(local_api)       
    ok("LocalAPI", "delete-printer-filament SUCCESS", octoprint_id=body.octoprint_id)
    flow_end("ACTION", "==========Delete Printer Filament==========")
    return {"message": "Printer filament deleted", "status": "success", "octoprint_id": body.octoprint_id}