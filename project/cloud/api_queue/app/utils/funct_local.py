from typing import Optional
from common.backend_common.api_error_handler_v2 import api_post, api_get
from config import LOCAL_API_API_KEY, get_httpx_client
from common.backend_common.flow_log import ok, flow, err
import httpx
from pathlib import Path
import mimetypes
from sqlalchemy.ext.asyncio import AsyncSession
from utils.funct_database import get_file
# ============================================================================
# LOCAL API BRIDGE FLOWS
# ============================================================================

# --- Shared headers ---
def _localapi_headers() -> dict:
    return {"X-Api-Key": LOCAL_API_API_KEY}


UNBLOCK_PRINT_JOB_TIMEOUT = httpx.Timeout(5.0)


# --- Status / telemetry ---
async def get_printer_status_filament_grams(
    localapi_ip: str,
    localapi_port: int,
    octoprint_id: int,
    mode: int
) -> Optional[dict]:
    """
    Send POST request to LocalAPI telemetry/check-print-job-initiation.
    Returns printer status and filament amount on success.
    # mode 1: no plugin actif
    # mode 2: plugin actif
    Args:
        localapi_ip: LocalAPI host IP
        localapi_port: LocalAPI port
        octoprint_id: OctoPrint ID

    Returns:
        dict with status and filament on success, e.g. {"status": "idle", "filament_grams": 500}
        None or error dict on failure (api_post returns error response when return_error_response=True)
    """
    
    endpoint = f"http://{localapi_ip}:{localapi_port}/telemetry/check-print-job-initiation"
    if mode == 1:
        body = {"octoprint_id": octoprint_id, "mode": 1}
    elif mode == 2:
        body = {"octoprint_id": octoprint_id, "mode": 2}
    else:
        return None
    #body = {"octoprint_id": octoprint_id}
    client = await get_httpx_client()
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=body,
        headers=_localapi_headers(),
        return_error_response=True,
    )
    return result

# UNUSED: Only referenced in commented localapi_endpoints block.
# UNUSED (auto-commented): get_robot_arm_status
# async def get_robot_arm_status(localapi_ip: str, localapi_port: int, printer_id: int):
    # """
    # Get robot arm status from LocalAPI.
    # """
    # endpoint = f"http://{localapi_ip}:{localapi_port}/arm/status"
    # client = await get_httpx_client()
    # result = await api_get(client, endpoint, headers=_localapi_headers(), return_error_response=True)
    # ok("Queue→LocalAPI", "get_robot_arm_status", result=result)
    # return result


async def send_job_to_printer(localapi_ip: str, localapi_port: int, octoprint_id: int, job_id: int, db_session: AsyncSession):
    """
    Send gcode file to LocalAPI via multipart/form-data. LocalAPI forwards to OctoPrint.
    """
    
    file_path, file_contents = await get_file(job_id, db_session)
    if file_path is None or file_contents is None:
        return False

    endpoint = f"http://{localapi_ip}:{localapi_port}/control/print-job"
    filename = Path(file_path).name
    content_type = mimetypes.guess_type(filename)[0] or "text/plain"
    data = {
        "octoprint_id": str(octoprint_id),
        "job_id": str(job_id),
        "job_name": f"job-{job_id}",
    }
    client = await get_httpx_client()
    files = {"file": (filename, file_contents, content_type)}
    result = await api_post(
        client=client,
        endpoint=endpoint,
        data=data,
        files=files,
        headers=_localapi_headers(),
        return_error_response=True,
    )
    return result


async def send_job_to_printer_v1(
    localapi_ip: str,
    localapi_port: int,
    octoprint_id: int,
    job_id: int,
    file_path: str,
    file_contents: bytes,
    timeout: Optional[httpx.Timeout] = None,
    retries: Optional[int] = None,
):
    """
    Send gcode file to LocalAPI via multipart/form-data. LocalAPI forwards to OctoPrint.
    """
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/print-job"
    filename = Path(file_path).name
    content_type = mimetypes.guess_type(filename)[0] or "text/plain"
    data = {
        "octoprint_id": str(octoprint_id),
        "job_id": str(job_id),
        "job_name": f"job-{job_id}",
    }
    client = await get_httpx_client()
    files = {"file": (filename, file_contents, content_type)}
    result = await api_post(
        client=client,
        endpoint=endpoint,
        data=data,
        files=files,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=timeout,
        retries=retries,
    )
    return result

# --- Cleanup / arm ---
async def send_cleanup_job_to_arm(localapi_ip: str, localapi_port: int, cleanup_id: int, printer_id: int, client: httpx.AsyncClient | None = None):
    if client is None:
        client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/arm/clear-printer"
    data = {"cleanup_id": cleanup_id, "printer_id": printer_id}
    result = await api_post(client, endpoint, json=data, headers=_localapi_headers(), return_error_response=True)
    ##if result and result.get("ok"):
    #    ok("Queue", "2. Send cleanup task to arm (arm will remove object)", cleanup_id=cleanup_id, printer_id=printer_id)
    #    return result["data"] if result and result.get("ok") else None
    #ok("Queue→LocalAPI", "send_cleanup_job_to_arm", result=result)
    return result