from __future__ import annotations

from typing import Optional

from utils.flow_log import flow, ok, err, flow_end

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from config import get_httpx_client
from utils.system_objects import Job
from utils.initiation import print_localapi_setup
from fastapi.responses import JSONResponse
    
TRACE_ID_HEADER = "X-Trace-ID"

router = APIRouter(prefix="/control", tags=["control"])




@router.post("/print-job")
async def print_job(
    request: Request,
    file: UploadFile = File(...),
    octoprint_id: int = Form(...),
    job_id: int = Form(...),
    job_name: str = Form("queued-job"),
) -> dict:
    """
    Receive gcode file from cloud via multipart, upload to OctoPrint and start print.
    """
    flow("ACTION", "==========Print Job==========")
    file_content = await file.read()
    if not file_content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    job = Job(
        job_id=job_id,
        name=job_name,
        file_name=file.filename or f"job-{job_id}.gcode",
        file_bytes=file_content,
        status="queued",
    )

    local_api = request.app.state.local_api
    if octoprint_id not in local_api.octos:
        raise HTTPException(status_code=404, detail=f"OctoPrint {octoprint_id} not found")

    octo = local_api.octos[octoprint_id]
    octo.job = job

    try:
        client = await get_httpx_client()
        await octo.upload_gcode(client, job, select=True, auto_print=True)
    except Exception as exc:
        err("LocalAPI", "print-job FAILED", job_id=job_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to upload to OctoPrint: {exc}") 

    ok("LocalAPI", "print-job SUCCESS", job_id=job_id)
    await print_localapi_setup(local_api)
    # return status code also
    # content = {""
    #
    # }
    return JSONResponse(status_code=200, content={"message": "Job started", "status": "success", "job_id": job_id})
    # unreachable: return {"message": "Job started", "status": "success", "job_id": job_id}



class CancelJobBody(BaseModel):
    printer_id: int

@router.post("/start-job")
async def start_job(
    request: Request,
    file: UploadFile = File(...),
    printer_id: int = Form(...),
    job_id: int = Form(...),
    job_name: str = Form("queued-job"),
) -> dict:
    flow("ACTION", "==========Start Job==========")
    ok("LocalAPI", "start-job RECEIVED from Cloud", printer_id=printer_id, job_id=job_id, job_name=job_name)
    local_api = request.app.state.local_api
    file_content = await file.read()
    if not file_content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    job = Job(
        job_id=job_id,
        name=job_name,
        file_name=file.filename or f"job-{job_id}.gcode",
        file_bytes=file_content,
    )

    try:
        await local_api.start_job(printer_id, job)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) 
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to start job: {exc}") 

    await print_localapi_setup(local_api)
    return {"message": "Job started", "status": "success", "job_id": job.job_id}


@router.post("/cancel-job")
async def cancel_job(request: Request, body: CancelJobBody) -> dict:
    flow("ACTION", "==========Cancel Job==========")
    ok("LocalAPI", "cancel-job RECEIVED from Cloud", printer_id=body.printer_id)
    local_api = request.app.state.local_api
    try:
        await local_api.cancel_job(body.printer_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) 
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to cancel job: {exc}") 
    
    ok("LocalAPI", "cancel-job SUCCESS", printer_id=body.printer_id)
    flow_end("ACTION", "==========Cancel Job==========")
    return {"message": "Job cancelled", "status": "success"}


@router.get("/status/{printer_id}")
async def status(request: Request, printer_id: int) -> dict:
    flow("ACTION", "==========Get Printer Status==========")
    ok("LocalAPI", "status RECEIVED from Cloud", printer_id=printer_id)
    local_api = request.app.state.local_api
    try:
        printer_status = await local_api.status(printer_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) 
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch status: {exc}") 
    
    ok("LocalAPI", "status SUCCESS", printer_id=printer_id)
    flow_end("ACTION", "==========Get Printer Status==========")
    return {"status": "success", "printer_id": printer_id, "data": printer_status}


class ClearPrinterBody(BaseModel):
    cleanup_id: int
    printer_id: int


@router.post("/arm/clear-printer")
async def clear_printer(request: Request, body: ClearPrinterBody) -> dict:
    flow("ACTION", "==========Clear Printer==========")
    ok("LocalAPI", "clear-printer RECEIVED from Cloud", cleanup_id=body.cleanup_id, printer_id=body.printer_id)
    local_api = request.app.state.local_api
    if local_api.robot_arm is None:
        return {"ok": False, "error": "No robot arm configured"}
    printer = local_api.printers.get(body.printer_id)
    if printer is None:
        return {"ok": False, "error": f"Printer {body.printer_id} not found"}
    printer_position = printer.position or "unknown"
    try:
        client = await get_httpx_client()
        await local_api.robot_arm.clear_printer(client, body.cleanup_id, printer_position)
        ok("LocalAPI", "clear-printer SUCCESS", cleanup_id=body.cleanup_id, printer_id=body.printer_id)
        flow_end("ACTION", "==========Clear Printer==========")
        return {"ok": True, "message": "Cleanup job sent to arm"}
    except Exception as exc:
        err("LocalAPI", "clear-printer FAILED", cleanup_id=body.cleanup_id, printer_id=body.printer_id, error=str(exc))
        flow_end("ACTION", "==========Clear Printer==========")
        return {"ok": False, "error": str(exc)}

class ConnectPrinterBody(BaseModel):
    printer_id: int

@router.post("/connect-printer")
async def connect_printer(request: Request, body: ConnectPrinterBody) -> dict:
    trace_id = request.headers.get(TRACE_ID_HEADER)
    flow("ACTION", "==========Connect Printer==========")
    ok("LocalAPI", "connect-printer RECEIVED from Cloud", printer_id=body.printer_id)
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except ValueError as exc:
        err("LocalAPI", "connect-printer FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=f"OctoPrint {body.printer_id} not found")
    try:
        client = await get_httpx_client()
        await octo.connect(client)
        ok("LocalAPI", "connect-printer SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Connect Printer==========")
    except ValueError as exc:
        err("LocalAPI", "connect-printer FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        err("LocalAPI", "connect-printer FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to connect printer: {exc}")
    out = {"message": "Printer connected", "status": "success"}
    if trace_id:
        out["trace_id"] = trace_id
    return out


class DisconnectPrinterBody(BaseModel):
    printer_id: int

@router.post("/disconnect-printer")
async def disconnect_printer(request: Request, body: DisconnectPrinterBody) -> dict:
    trace_id = request.headers.get(TRACE_ID_HEADER)
    flow("ACTION", "==========Disconnect Printer==========")
    ok("LocalAPI", "disconnect-printer RECEIVED from Cloud", printer_id=body.printer_id)
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except ValueError as exc:
        err("LocalAPI", "disconnect-printer FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=f"OctoPrint {body.printer_id} not found")
    try:
        client = await get_httpx_client()
        await octo.disconnect(client)
        ok("LocalAPI", "disconnect-printer SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Disconnect Printer==========")
    except ValueError as exc:
        err("LocalAPI", "disconnect-printer FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        err("LocalAPI", "disconnect-printer FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to disconnect printer: {exc}")
    out = {"message": "Printer disconnected", "status": "success"}
    if trace_id:
        out["trace_id"] = trace_id
    return out

class MoveHomeBody(BaseModel):
    printer_id: int
    command: dict


class MoveHomeActionBody(BaseModel):
    axes: list[str]


async def _handle_move_home(request: Request, printer_id: int, axes: list[str]) -> dict:
    
    # 0. Config
    trace_id = request.headers.get(TRACE_ID_HEADER)
    normalized_axes = [str(axis).strip().lower() for axis in (axes or [])]
    if not normalized_axes or any(axis not in ("x", "y", "z") for axis in normalized_axes):
        err("LocalAPI", "move-home FAILED", printer_id=printer_id, error="axes must contain one or more of x, y, z")
        raise HTTPException(status_code=400, detail="axes must contain one or more of x, y, z")    
    
    # 1. Flow
    command = {"command": "home", "axes": normalized_axes}
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_printer(printer_id)
    except Exception as exc:
        err("LocalAPI", "move-home FAILED", printer_id=printer_id, error=str(exc))
        custom_error_message = f"Failed to find OctoPrint instance: {printer_id}"
        details = {"custom_error_message": custom_error_message,
                   "error_message": str(exc)}
        raise HTTPException(status_code=404, detail=details)
    # 2. API Request
    try:
        client = await get_httpx_client()
        await octo.move_home(client, command)
        ok("LocalAPI", "move-home SUCCESS", printer_id=printer_id)
    except ValueError as exc:
        err("LocalAPI", "move-home FAILED", printer_id=printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        err("LocalAPI", "move-home FAILED", printer_id=printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to move home: {exc}")
    out = {"ok": True, "data": {"message": "Home moved", "status": "success"}}
    if trace_id:
        out["trace_id"] = trace_id
    return out


@router.post("/printer/move-home")
async def move_home(request: Request, body: MoveHomeBody) -> dict:
    flow("ACTION", "==========Move Home==========")
    ok("LocalAPI", "move-home RECEIVED from Cloud", printer_id=body.printer_id, command=body.command)
    axes = []
    command_axes = body.command.get("axes") if isinstance(body.command, dict) else None
    if isinstance(command_axes, list):
        axes = command_axes
    return await _handle_move_home(request, body.printer_id, axes)


@router.post("/printers/{printer_id}/actions/home")
async def move_home_action(request: Request, printer_id: int, body: MoveHomeActionBody) -> dict:
    flow("ACTION", "==========Move Home==========")
    ok("LocalAPI", "move-home RECEIVED from Cloud", printer_id=printer_id, axes=body.axes)
    return await _handle_move_home(request, printer_id, body.axes)
            


class MoveAxisBody(BaseModel):
    printer_id: int
    command: dict

@router.post("/printer/move-axis")
async def move_axis(request: Request, body: MoveAxisBody) -> dict:
    trace_id = request.headers.get(TRACE_ID_HEADER)
    flow("ACTION", "==========Move Axis==========")
    ok("LocalAPI", "move-axis RECEIVED from Cloud", printer_id=body.printer_id, command=body.command)
    local_api = request.app.state.local_api

    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except Exception as exc:
        err("LocalAPI", "move-axis FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    try:
        client = await get_httpx_client()
        await octo.move_axis(client, body.command)
        ok("LocalAPI", "move-axis SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Move Axis==========")
    except ValueError as exc:
        err("LocalAPI", "move-axis FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        err("LocalAPI", "move-axis FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to move axis: {exc}")
    out = {"ok": True, "data": {"message": "Axis moved", "status": "success"}}
    if trace_id:
        out["trace_id"] = trace_id
    return out

class EnablePrinterMotorsBody(BaseModel):
    printer_id: int

@router.post("/printer/enable-printer-motors")
async def enable_printer_motors(request: Request, body: EnablePrinterMotorsBody) -> dict:
    flow("ACTION", "==========Enable Printer Motors==========")
    ok("LocalAPI", "enable-printer-motors RECEIVED from Cloud", printer_id=body.printer_id)
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except Exception as exc:
        err("LocalAPI", "enable-printer-motors FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc)) 
    
    try:
        client = await get_httpx_client()
        await octo.enable_printer_motors(client)
        ok("LocalAPI", "enable-printer-motors SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Enable Printer Motors==========")
    except ValueError as exc:
        err("LocalAPI", "enable-printer-motors FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc)) 
    except Exception as exc:
        err("LocalAPI", "enable-printer-motors FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to enable printer motors: {exc}") 
    return {"message": "Printer motors enabled", "status": "success"}

class DisablePrinterMotorsBody(BaseModel):
    printer_id: int
    
@router.post("/printer/disable-printer-motors")
async def disable_printer_motors(request: Request, body: DisablePrinterMotorsBody) -> dict:
    flow("ACTION", "==========Disable Printer Motors==========")
    ok("LocalAPI", "disable-printer-motors RECEIVED from Cloud", printer_id=body.printer_id)
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except Exception as exc:
        err("LocalAPI", "disable-printer-motors FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc)) 
    try:
        client = await get_httpx_client()
        await octo.disable_printer_motors(client)
        ok("LocalAPI", "disable-printer-motors SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Disable Printer Motors==========")
    except ValueError as exc:
        err("LocalAPI", "disable-printer-motors FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc)) 
    except Exception as exc:
        err("LocalAPI", "disable-printer-motors FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to disable printer motors: {exc}") 
    return {"message": "Printer motors disabled", "status": "success"}

class SetFanSpeedBody(BaseModel):
    printer_id: int
    speed: int
    
@router.post("/printer/set-fan-speed")
async def set_fan_speed(request: Request, body: SetFanSpeedBody) -> dict:
    flow("ACTION", "==========Set Fan Speed==========")
    ok("LocalAPI", "set-fan-speed RECEIVED from Cloud", printer_id=body.printer_id, speed=body.speed)
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except Exception as exc:
        err("LocalAPI", "set-fan-speed FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc)) 
    try:
        client = await get_httpx_client()
        await octo.set_fan_speed(client, body.speed)
        ok("LocalAPI", "set-fan-speed SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Set Fan Speed==========")
    except ValueError as exc:
        err("LocalAPI", "set-fan-speed FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc)) 
    except Exception as exc:
        err("LocalAPI", "set-fan-speed FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to set fan speed: {exc}") 
    return {"message": "Fan speed set", "status": "success"}

class PreheatBedBody(BaseModel):
    printer_id: int
    temperature: int    

        
@router.post("/printer/preheat-bed")
async def preheat_bed(request: Request, body: PreheatBedBody) -> dict:
    flow("ACTION", "==========Preheat Bed==========")
    ok("LocalAPI", "preheat-bed RECEIVED from Cloud", printer_id=body.printer_id, temperature=body.temperature)
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except Exception as exc:
        err("LocalAPI", "preheat-bed FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc)) 
    try:
        client = await get_httpx_client()
        await octo.preheat_bed(client, body.temperature)
        ok("LocalAPI", "preheat-bed SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Preheat Bed==========")
    except ValueError as exc:
        err("LocalAPI", "preheat-bed FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc)) 
    except Exception as exc:
        err("LocalAPI", "preheat-bed FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to preheat bed: {exc}") 
    return {"message": "Bed preheated", "status": "success"}

class PreheatToolBody(BaseModel):
    printer_id: int
    temperature: int
    tool: str

@router.post("/printer/preheat-tool")
async def preheat_tool(request: Request, body: PreheatToolBody) -> dict:
    flow("ACTION", "==========Preheat Tool==========")
    ok("LocalAPI", "preheat-tool RECEIVED from Cloud", printer_id=body.printer_id, temperature=body.temperature, tool=body.tool)
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except Exception as exc:
        err("LocalAPI", "preheat-tool FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    try:
        client = await get_httpx_client()
        await octo.preheat_tool(client, body.temperature, body.tool)
        ok("LocalAPI", "preheat-tool SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Preheat Tool==========")
    except ValueError as exc:
        err("LocalAPI", "preheat-tool FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        err("LocalAPI", "preheat-tool FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to preheat tool: {exc}")
    return {"message": "Tool preheated", "status": "success"}


class PreheatBody(BaseModel):
    """Unified preheat: target 'bed' or 'nozzle'."""
    printer_id: int
    temperature: int
    target: str  # "bed" | "nozzle"


@router.post("/printer/preheat")
async def preheat(request: Request, body: PreheatBody) -> dict:
    trace_id = request.headers.get(TRACE_ID_HEADER)
    target = (body.target or "").strip().lower()
    if target not in ("bed", "nozzle"):
        raise HTTPException(status_code=400, detail="target must be 'bed' or 'nozzle'")
    flow("ACTION", "==========Preheat==========")
    ok("LocalAPI", "preheat RECEIVED from Cloud", printer_id=body.printer_id, temperature=body.temperature, target=target)
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except Exception as exc:
        err("LocalAPI", "preheat FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    try:
        client = await get_httpx_client()
        if target == "bed":
            await octo.preheat_bed(client, body.temperature)
        else:
            await octo.preheat_tool(client, body.temperature, "tool0")
        ok("LocalAPI", "preheat SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Preheat==========")
    except ValueError as exc:
        err("LocalAPI", "preheat FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        err("LocalAPI", "preheat FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to preheat: {exc}")
    out = {"ok": True, "data": {"message": f"{target.capitalize()} preheated to {body.temperature}°C", "status": "success"}}
    if trace_id:
        out["trace_id"] = trace_id
    return out


# ---------- Frontend-only routes (same handlers, under /frontend/control for send_raw_command) ----------
frontend_router = APIRouter(prefix="/frontend/control", tags=["frontend-control"])


class SendRawCommandBody(BaseModel):
    printer_id: int
    command: dict  # e.g. {"command": "M24"} or raw string in some clients


@frontend_router.post("/send_raw_command")
async def send_raw_command(request: Request, body: SendRawCommandBody) -> dict:
    """Send raw G-code command to printer (e.g. M24, M25). Frontend dashboard calls this."""
    flow("ACTION", "==========Send Raw Command==========")
    ok("LocalAPI", "send-raw-command RECEIVED from Cloud", printer_id=body.printer_id, command=body.command)
    trace_id = request.headers.get(TRACE_ID_HEADER)
    local_api = request.app.state.local_api
    cmd = body.command
    if isinstance(cmd, dict):
        command_str = cmd.get("command") or cmd.get("command_str") or ""
    else:
        command_str = str(cmd)
    if not command_str:
        raise HTTPException(status_code=400, detail="command must contain a command string")
    try:
        octo = local_api.find_octo_by_printer(body.printer_id)
    except Exception as exc:
        err("LocalAPI", "send_raw_command FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    try:
        client = await get_httpx_client()
        await octo.send_raw_command(client, command_str)
        ok("LocalAPI", "send_raw_command SUCCESS", printer_id=body.printer_id)
        flow_end("ACTION", "==========Send Raw Command==========")
    except Exception as exc:
        err("LocalAPI", "send_raw_command FAILED", printer_id=body.printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to send command: {exc}")
    out = {"ok": True, "data": {"message": "Command sent", "status": "success"}}
    if trace_id:
        out["trace_id"] = trace_id
    return out


@router.post("/add-job")
async def add_job(
    request: Request,
    file: UploadFile = File(...),
    printer_id: int = Form(...),
) -> dict:
    """Upload G-code file to printer (OctoPrint). Frontend dashboard uploads file here."""
    trace_id = request.headers.get(TRACE_ID_HEADER)
    flow("ACTION", "==========Add Job==========")
    ok("LocalAPI", "add-job RECEIVED from Cloud", printer_id=printer_id, file=file.filename)
    local_api = request.app.state.local_api
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    job = Job(
        job_id=0,
        name="uploaded-job",
        file_name=file.filename or "upload.gcode",
        file_bytes=content,
        status="queued",
    )
    try:
        octo = local_api.find_octo_by_printer(printer_id)
    except Exception as exc:
        err("LocalAPI", "add-job FAILED", printer_id=printer_id, error=str(exc))
        raise HTTPException(status_code=404, detail=str(exc))
    try:
        client = await get_httpx_client()
        await octo.upload_gcode(client, job, select=True, auto_print=False)
        ok("LocalAPI", "add-job SUCCESS", printer_id=printer_id)
        flow_end("ACTION", "==========Add Job==========")
    except Exception as exc:
        err("LocalAPI", "add-job FAILED", printer_id=printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"Failed to upload to OctoPrint: {exc}")
    out = {"ok": True, "data": {"message": "File uploaded", "status": "success"}}
    if trace_id:
        out["trace_id"] = trace_id
    return out

