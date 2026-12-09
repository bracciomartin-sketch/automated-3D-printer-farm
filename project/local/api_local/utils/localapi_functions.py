from __future__ import annotations
# PIP libs
from utils.flow_log import flow, ok, err
from typing import Any
# Custom Common 
from utils.api_error_handler import api_post
from utils.local_common_exceptions import APIError
from config import ALIVE_WEBAPP_URL, QUEUE_WEBAPP_URL, get_httpx_client

# ROBOT ARM Bridge Functions
async def send_error_cleanup(cleanup_id: int, error_code: int, error_message: str) -> dict:
    client = await get_httpx_client()
    endpoint = f"{QUEUE_WEBAPP_URL}/queue/arm/error_cleanup"
    body = {"cleanup_id": cleanup_id, "error_code": error_code, "error_message": error_message}
    flow("L->Q", "Bridge to Queue API", cleanup_id=cleanup_id, error_code=error_code, error_message=error_message)
    try:
        result = await api_post(client, endpoint, json=body)
        ok("L->Q", "Bridge to Queue API SUCCESS", cleanup_id=cleanup_id, error_code=error_code, error_message=error_message)
        return result or {}
    except APIError as e:
        err("L->Q", "Bridge to Queue API FAILED", cleanup_id=cleanup_id, error_code=error_code, error_message=error_message, error=str(e))
        raise RuntimeError(str(e))


async def send_complete_cleanup(cleanup_id: int, stock_position: str) -> dict:
    client = await get_httpx_client()
    endpoint = f"{QUEUE_WEBAPP_URL}/queue/arm/complete_cleanup"
    
    body = {"cleanup_id": cleanup_id, "stock_position": stock_position}
    flow("L->Q", "Bridge to Queue API", cleanup_id=cleanup_id, stock_position=stock_position)
    try:
        result = await api_post(client, endpoint, json=body)
        ok("L->Q", "Bridge to Queue API SUCCESS", cleanup_id=cleanup_id, stock_position=stock_position)
        return result or {}
    except APIError as e:
        err("L->Q", "Bridge to Queue API FAILED", cleanup_id=cleanup_id, stock_position=stock_position, error=str(e))
        raise RuntimeError(str(e))


async def bridge_leoplugin_event(payload: dict[str, Any]) -> dict:
    """Forward Leo Plugin event payload to Queue API. Returns {ok, data/error, trace_id} - never raises."""
    client = await get_httpx_client()
    endpoint = f"{QUEUE_WEBAPP_URL}/queue/system/job-status"
    try:
        result = await api_post(client, endpoint, json=payload)
        ok("L->Q", "Bridge to Queue API SUCCESS", event=payload.get("event"), indent=1)
        return {"ok": True, "data": result, "trace_id": None}
    except APIError as e:
        error_info = {"message": str(e), "code": getattr(e, "code", "API_ERROR")}
        err("L->Q", "Bridge to Queue API FAILED", event=payload.get("event"), error=error_info, indent=1)
        return {"ok": False, "error": error_info, "trace_id": getattr(e, "trace_id", None)}

async def send_printer_data_loop(payload: dict[str, Any]) -> dict[str, Any]:
    """Send hierarchical LocalAPI telemetry payload to ALIVE API."""
    client = await get_httpx_client()
    endpoint = f"{ALIVE_WEBAPP_URL}/telemetry/all-system-data"
    #flow("L->A", "Bridge to Alive API", payload=payload)
    try:
        result = await api_post(client, endpoint, json=payload)
        #ok("L->A", "Bridge to Alive API SUCCESS", payload=payload)
        return result or {}
    except APIError as e:
        #err("L->A", "Bridge to Alive API FAILED", payload=payload, error=err)
        raise RuntimeError(str(e))