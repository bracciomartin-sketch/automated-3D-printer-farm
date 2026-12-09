from __future__ import annotations
from config import get_httpx_client
from config import LOCALAPI_IP, LOCALAPI_PORT
from config import LOCALAPI_API_KEY
import config
from utils.flow_log import err, ok



async def send_error_cleanup(cleanup_id: int, error_code: int, error_message: str):
    err("Arm->L", f"Sending error cleanup | Cleanup ID: {cleanup_id} | Error Code: {error_code} | Error Message: {error_message}")
    http_client = await get_httpx_client()
    endpoint = f"http://{LOCALAPI_IP}:{LOCALAPI_PORT}/arm/error_cleanup"
    headers = {"X-Api-Key": LOCALAPI_API_KEY}
    body = {"cleanup_id": cleanup_id, "error_code": error_code, "error_message": error_message}
    response = await http_client.post(endpoint, json=body, headers=headers)
    response.raise_for_status()
    config.CURRENT_CLEANUP_JOB_ID = None
    
    # Based on error code, set the arm status. Arm only blocked when error code is 2.
    if error_code == 2:
        config.ARM_STATUS = "blocked"
    else:
        config.ARM_STATUS = "online"
    return response.json()

async def send_complete_cleanup(cleanup_id: int, stock_position: str):
    ok("Arm->L", f"Sending complete cleanup | Cleanup ID: {cleanup_id} | Stock Position: {stock_position}")
    # Clear state BEFORE sending so telemetry immediately reports cleanup_id=None.
    config.CURRENT_CLEANUP_JOB_ID = None
    config.ARM_STATUS = "online"
    
    http_client = await get_httpx_client()
    endpoint = f"http://{LOCALAPI_IP}:{LOCALAPI_PORT}/arm/complete_cleanup"
    body = {"cleanup_id": cleanup_id, "stock_position": stock_position}
    headers = {"X-Api-Key": LOCALAPI_API_KEY}
    response = await http_client.post(endpoint, json=body, headers=headers)
    response.raise_for_status()
    return response.json()


