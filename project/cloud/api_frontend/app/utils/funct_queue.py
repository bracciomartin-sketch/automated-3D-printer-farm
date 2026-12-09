from config import QUEUE_WEBAPP_URL, get_httpx_client
import httpx
import json
from typing import Any, Dict, Optional
#from common.backend_common.api_error_handler import api_post, api_get
#from common.backend_common.api_error_handler_v1 import api_get_v1, api_post_v1
from common.backend_common.api_error_handler_v2 import api_get, api_post
from common.backend_common.flow_log import flow, ok

# ============================================================================
# FRONTEND -> QUEUE FLOWS
# ============================================================================


# --- New job flow ---
async def send_new_job(
    file_id: int,
    user_id: int,
    filament_type_id: Optional[int] = None,
    filament_color_id: Optional[int] = None,
    job_type: Optional[str] = None,
    deadline_at: Optional[str] = None,
    use_earliest_deadline: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    Send a new job request to the Queue API.
    
    The Queue API will:
    1. Slice the STL file to GCODE
    2. Extract metadata (print time, filament weight, dimensions)
    3. Verify the requested deadline against the CP scheduler
    4. Estimate when the job can be finished (estimated_finish_datetime)
    
    filament_type and filament_color are the user's selection (strings or None for "any").
    Returns the response with estimated_finish_datetime for user confirmation.
    The job is NOT queued yet - it waits for user confirmation.
    """
    http_client = await get_httpx_client()

    endpoint = f"{QUEUE_WEBAPP_URL}/frontend/new_job"
    body: Dict[str, Any] = {
        "file_id": file_id,
        "user_id": user_id,
        "job_type": job_type,
        "deadline_at": deadline_at,
        "use_earliest_deadline": bool(use_earliest_deadline),
    }
    if filament_type_id is not None:
        body["filament_type_id"] = filament_type_id
    else:
        body["filament_type_id"] = None
    if filament_color_id is not None:
        body["filament_color_id"] = filament_color_id
    else:
        body["filament_color_id"] = None
    #flow("Frontend→Queue", "POST /frontend/new_job", body=body)
    # Timeout is None to allow long-running slicing operations
    result = await api_post(
        client=http_client,
        endpoint=endpoint,
        json=body,
        timeout=httpx.Timeout(None),
    )
    return result

# --- Confirm job flow ---
async def confirm_job(job_id: int, accept: bool) -> Optional[Dict[str, Any]]:
    """
    Send user's confirmation decision to the Queue API.
    
    Args:
        job_id: The ID of the job to confirm
        accept: True if user accepted the finish time, False if rejected
    
    The Queue API will:
    - If accept=True: Queue the job (add to print queue)
    - If accept=False: Cancel the job (mark as cancelled_by_user)
    
    Returns the response with final status (queued or cancelled).
    """
    http_client = await get_httpx_client()
    endpoint = f"{QUEUE_WEBAPP_URL}/frontend/confirm_job"
    body = {"job_id": job_id, "accept": accept}
    #flow("Frontend→Queue", "POST /frontend/confirm_job", job_id=job_id, accept=accept)
    
    result = await api_post(
        client=http_client,
        endpoint=endpoint,
        json=body,
    )
    #print("result confirm job", result)
    return result


# --- Queue maintenance flow ---
async def unblock_printer_queue(printer_id: int) -> Optional[Dict[str, Any]]:
    """
    Tell the Queue API to unblock the printer and resume its queue.
    """
    http_client = await get_httpx_client()
    endpoint = f"{QUEUE_WEBAPP_URL}/frontend/unblock_printer"
    body = {"printer_id": printer_id}
    flow("Frontend→Queue", "POST /frontend/unblock_printer", printer_id=printer_id)
    result = await api_post(
        client=http_client,
        endpoint=endpoint,
        json=body,
        timeout=httpx.Timeout(5.0),
        retries=0,
    )
    return result if result and result.get("ok") else None


async def manual_complete_cleanup_queue(
    printer_id: int,
    stock_position: str = "manual",
) -> Optional[Dict[str, Any]]:
    """
    Tell the Queue API to mark the printer's active cleanup as completed (manual / skip arm).
    """
    http_client = await get_httpx_client()
    endpoint = f"{QUEUE_WEBAPP_URL}/frontend/manual_complete_cleanup"
    body = {"printer_id": printer_id, "stock_position": stock_position}
    flow("Frontend→Queue", "POST /frontend/manual_complete_cleanup", printer_id=printer_id)
    result = await api_post(
        client=http_client,
        endpoint=endpoint,
        json=body,
    )
    return result if result and result.get("ok") else None


async def unblock_arm_queue(arm_id: int, localapi_ip: str, localapi_id: int) -> Optional[Dict[str, Any]]:
    """
    Tell the Queue API to unblock the arm (and its printers) and resume its tasks.
    """
    http_client = await get_httpx_client()
    endpoint = f"{QUEUE_WEBAPP_URL}/frontend/unblock_arm"
    body = {
        "arm_id": arm_id,
        "localapi_ip": localapi_ip,
        "localapi_id": localapi_id
    }
    flow("Frontend→Queue", "POST /frontend/unblock_arm", arm_id=arm_id)
    result = await api_post(
        client=http_client,
        endpoint=endpoint,
        json=body,
    )
    return result if result and result.get("ok") else None


# --- Diagnostics / tests ---
async def test_command1(error_nmb: int, *, trace_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    http_client = await get_httpx_client()
    endpoint = f"{QUEUE_WEBAPP_URL}/frontend/test"
    result = await api_post(
        http_client,
        endpoint,
        json={"error_nmb": error_nmb},
        return_error_response=True,
        trace_id=trace_id,
    )
    try:
        detail = json.dumps(result, indent=2, default=str)
    except Exception:
        detail = str(result)
    ok("Frontend→Queue", "After queue test request", detail=detail[:4000])
    return result["data"] if result and result.get("ok") else result



