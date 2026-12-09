from __future__ import annotations

import asyncio
from typing import Any, Optional

# Flow logging
from utils.flow_log import flow, ok, err, warn, flow_end, serv, serv_end
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from config import get_httpx_client

# Specific functions for Leo Plugin
import utils.localapi_functions as LOCALFNCT
router = APIRouter(prefix="/leoplugin", tags=["leoplugin"])


def _build_queue_payload(local_event: "LeoPluginEvent", printer_id: int, job_id: int) -> dict[str, Any]:
    """Build Queue API payload from LocalAPI Leo Plugin event (ip/port) + resolved printer_id/job_id."""
    details = local_event.details.model_dump() if hasattr(local_event.details, "model_dump") else dict(local_event.details)
    error = local_event.error.model_dump() if local_event.error else None
    return {
        "printer_id": printer_id,
        "job_id": job_id,
        "event": local_event.event,
        "details": details,
        "error": error,
    }


class EventError(BaseModel):
    """Error info for error events."""
    reason: str


class EventDetails(BaseModel):
    """Details for start, done, and error events."""
    filament_remaining: Optional[int] = None
    print_time_left: Optional[int] = None
    print_time: Optional[int] = None
    percentage_done: Optional[float] = None
    error: Optional[EventError] = None  # Some events send error: None inside details


class LeoPluginEvent(BaseModel):
    """Leo Plugin event payload: start, done, or error."""
    ip: str
    port: int
    event: str
    details: EventDetails
    error: Optional[EventError] = None



@router.post("/event")
async def job_webhook(request: Request, event: LeoPluginEvent) -> dict:
    """Handle Leo Plugin events: start, done, error. Resolves printer_id/job_id from ip:port, forwards to Queue API."""
    flow("LEOPLUGIN EVENT", "==========================")
    flow("LeoPlugin->L", f"{event.event} EVENT RECEIVED.| IP: {event.ip} | Port: {event.port} | Event: {event.event} \nDet: {event.details.model_dump_json()}")
    serv("LEOPLUGIN EVENT", "==========================")
    
    # 1. Get correct Octoprint instance from IP and Port
    local_api = request.app.state.local_api
    try:
        octo = local_api.find_octo_by_ip_port(event.ip, event.port)
    except ValueError as e:
        return HTTPException(status_code=404, detail=str(e))
    if not octo.printer:
        return HTTPException(status_code=404, detail=f"OctoPrint {event.ip}:{event.port} has no linked printer")
    
    printer_id = octo.printer.printer_id
    job_id = octo.job.job_id if octo.job else 0

    # 2. Build Queue API payload
    queue_payload = _build_queue_payload(event, printer_id, job_id)

    # 3. Handle event
    if event.event == "start":
        ok("LEOPLUGIN EVENT", "START")
        details_ = event.details
    
        # 3.1 Forward to Queue API
        
            
    elif event.event == "done":
        ok("LEOPLUGIN EVENT", "DONE")
        details_ = event.details
        
        # 3.1 Best effort: unselect file in OctoPrint so state is clean for next job.
        try:
            # Unselect file in OctoprintAPI
            await asyncio.sleep(2)  # Give OctoPrint time to finish internal state before unselect
            client = await get_httpx_client()
            if octo.job and octo.job.file_name:
                await octo.unselect_file(client, octo.job.file_name)
                ok("Unselect file", "File unselected")
            else:
                warn("Unselect file", "No file to unselect")
                
            # Get rid of Job in octoprint object
            octo.job = None
            ok("Job", "Job removed from octoprint object")
        except Exception as exc:
            err("LeoPlugin->L", f"Failed to unselect OctoPrint job: {exc} | IP: {event.ip} | Port: {event.port} | Printer ID: {printer_id} | Job ID: {job_id}")
      
    elif event.event == "error":
        # Possibility to LocalAPI to perform tasks.
        ok("LEOPLUGIN EVENT", "ERROR")
        details_ = event.details
        error_ = event.error
        if error_:
            pass
    elif event.event == "failed":
        # Possibility to LocalAPI to perform tasks.
        ok("LEOPLUGIN EVENT", "FAILED")
        pass
    else:
        warn("LEOPLUGIN EVENT", "Unknown event")

    # 4. Bridges the event to the Queue API
    bridge_result = await LOCALFNCT.bridge_leoplugin_event(queue_payload)
    ok("LEOPLUGIN EVENT", "Bridge to Queue API SUCCESS")
    serv_end("LEOPLUGIN EVENT", "==========================")
    flow_end("LEOPLUGIN EVENT", "==========================")
    return {"message": "Webhook received", "event": event.event, "printer_id": printer_id, "job_id": job_id, "queue_response": bridge_result}

class LeoPluginError(BaseModel):
    ip: str
    port: int
    error: str
    error_code: int


@router.post("/ai-error")
async def ai_error(request: Request, error: LeoPluginError) -> dict: 
    # Different error can happens.
    """
    Spaghetti
    First layer
    Clocking
    etc
    """  
    payload = await request.json()
    return {"message": "AI error received", "payload": payload}


