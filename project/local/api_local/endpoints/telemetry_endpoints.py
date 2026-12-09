from __future__ import annotations


from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from config import get_httpx_client
from utils.telemetry_service import _fetch_octoprint_payload
from utils.flow_log import flow, ok, err, warn, flow_end
router = APIRouter(prefix="/telemetry", tags=["telemetry"])


class CheckPrintJobInitiationBody(BaseModel):
    octoprint_id: int
    mode: int


@router.post("/check-print-job-initiation")
async def check_print_job_initiation(request: Request, body: CheckPrintJobInitiationBody) -> dict:
    """
    Check if printer is ready for a new print job.
    Returns printer status (online/printing/paused/offline) and filament amount.
    """
    flow("ACTION", "==========Check Print Job Initiation==========")
    ok("LocalAPI", "check-print-job-initiation RECEIVED from Cloud", octoprint_id=body.octoprint_id, mode=body.mode)
    local_api = request.app.state.local_api
    octo = local_api.octos.get(body.octoprint_id)
    if octo is None:
        raise HTTPException(status_code=404, detail=f"OctoPrint {body.octoprint_id} not found")

    http_client = await get_httpx_client()
    if body.mode == 1:
        ok("No filament plugin")
        filament_grams = None
    elif body.mode == 2:
        filament_grams = int(await octo.filament_plugin.get_remaining_grams(http_client))
        ok("Resolved grams: ", filament_grams)
    else:
        raise HTTPException(status_code=400, detail="Invalid mode")

    printer_status = await octo.get_printer_status_v2(http_client)
    ok("LocalAPI", "check-print-job-initiation SUCCESS", octoprint_id=body.octoprint_id, mode=body.mode, printer_status=printer_status["status"], filament_grams=filament_grams)
    flow_end("ACTION", "==========Check Print Job Initiation==========")
    return {
        "octoprint_id": body.octoprint_id,
        "status": printer_status["status"],
        "filament_grams": filament_grams,
    }
