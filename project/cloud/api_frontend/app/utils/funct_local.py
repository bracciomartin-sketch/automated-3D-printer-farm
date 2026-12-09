import httpx
from fastapi import UploadFile
from typing import Optional

from config import LOCAL_API_API_KEY, get_httpx_client
#from common.backend_common.api_error_handler import api_post, api_get

from common.backend_common.api_error_handler_v2 import api_post, api_get
from common.backend_common.flow_log import flow, ok, warn
# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# LOCAL API BRIDGE FLOWS
# ============================================================================

# --- Shared headers / connectivity ---
def _localapi_headers() -> dict:
    return {"X-Api-Key": LOCAL_API_API_KEY}

def _log_localapi_request(action: str, endpoint: str, payload: dict | None = None) -> None:
    flow("Frontend→LocalAPI", action, endpoint=endpoint, payload=payload)

def _log_localapi_response(action: str, result) -> None:
    if not isinstance(result, dict):
        warn("Frontend→LocalAPI", f"{action} response not dict", result=result)
        return
    if result.get("ok") is False or result.get("status") == "error":
        warn("Frontend→LocalAPI", f"{action} response error", result=result)
        return
    ok("Frontend→LocalAPI", f"{action} response ok", result=result)


async def get_printer_status_filament_grams(
    localapi_ip: str,
    localapi_port: int,
    octoprint_id: int,
    mode: int,
):
    """
    Live filament/status from LocalAPI (OctoPrint plugin telemetry).
    mode 1: plugin inactive; mode 2: plugin active.
    """
    endpoint = f"http://{localapi_ip}:{localapi_port}/telemetry/check-print-job-initiation"
    if mode == 1:
        body = {"octoprint_id": octoprint_id, "mode": 1}
    elif mode == 2:
        body = {"octoprint_id": octoprint_id, "mode": 2}
    else:
        return None
    client = await get_httpx_client()
    _log_localapi_request("get_printer_status_filament_grams", endpoint, body)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=body,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(15.0, connect=5.0),
    )
    _log_localapi_response("get_printer_status_filament_grams", result)
    return result


async def send_ping_to_localapi(localapi_ip: str, localapi_port: int):
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/system/ping"
    _log_localapi_request("ping", endpoint)
    result = await api_get(client, endpoint, headers=_localapi_headers())
    _log_localapi_response("ping", result)
    return result


# --- Connection control ---
async def disconnect_printer(localapi_ip: str, localapi_port: int, printer_id: int, *, trace_id: Optional[str] = None):
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/disconnect-printer"
    body = {"printer_id": printer_id}
    _log_localapi_request("disconnect_printer", endpoint, body)
    result = await api_post(client, endpoint, json=body, headers=_localapi_headers(), trace_id=trace_id)
    _log_localapi_response("disconnect_printer", result)
    return result

async def connect_printer(localapi_ip: str, localapi_port: int, printer_id: int, *, trace_id: Optional[str] = None):
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/connect-printer"
    body = {"printer_id": printer_id}
    _log_localapi_request("connect_printer", endpoint, body)
    result = await api_post(client, endpoint, json=body, headers=_localapi_headers(), trace_id=trace_id)
    _log_localapi_response("connect_printer", result)
    return result

# --- Movement commands ---
async def move_axis(localapi_ip: str, localapi_port: int, printer_id: int, command_dict: dict, *, trace_id: Optional[str] = None):
    """
    Move axis command. command_dict should have: command, x, y, z, speed.
    """
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/printer/move-axis"
    body = {
        "printer_id": printer_id,
        "command": {
            "command": command_dict.get("command", "jog"),
            "x": float(command_dict.get("x", 0)),
            "y": float(command_dict.get("y", 0)),
            "z": float(command_dict.get("z", 0)),
            "speed": int(command_dict.get("speed", 0)),
        },
        
        
    }
    _log_localapi_request("move_axis", endpoint, body)
    response = await api_post(client, endpoint, json=body, headers=_localapi_headers(), trace_id=trace_id)
    _log_localapi_response("move_axis", response)
    return response


async def move_home(localapi_ip: str, localapi_port: int, printer_id: int, axis_or_axes, *, trace_id: Optional[str] = None):
    """Move home command. axis: "all"|"x"|"y"|"z" or list of axes. Returns api_error_handler result."""
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/printers/{printer_id}/actions/home"
    if isinstance(axis_or_axes, list):
        axes_list = axis_or_axes
    else:
        axis = str(axis_or_axes).strip().lower()
        axes_list = ["x", "y", "z"] if axis == "all" else ([axis] if axis in ["x", "y", "z"] else [axis])
    body = {"axes": axes_list}
    _log_localapi_request("move_home", endpoint, body)
    result = await api_post(client, endpoint, json=body, headers=_localapi_headers(), trace_id=trace_id)
    _log_localapi_response("move_home", result)
    return result




# UNUSED: send_ping_to_printer
# async def send_ping_to_printer(localapi_ip: str, localapi_port: int, octoprint_id: int):
#     client = await get_httpx_client()
#     endpoint = f"http://{localapi_ip}:{localapi_port}/system/ping/{octoprint_id}"
#     result = await api_get(client, endpoint, headers=_localapi_headers(), return_error_response=True)
#     return result["data"] if result and result.get("ok") else None

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================

# --- Low-level G-code / motors / heating ---
async def send_raw_command(localapi_ip_port_printer_id: dict, command: dict, *, trace_id: Optional[str] = None):
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip_port_printer_id['localapi_ip']}:{localapi_ip_port_printer_id['localapi_port']}/frontend/control/send_raw_command"
    body = {"printer_id": localapi_ip_port_printer_id["printer_id"], "command": command}
    _log_localapi_request("send_raw_command", endpoint, body)
    result = await api_post(client, endpoint, json=body, headers=_localapi_headers(), trace_id=trace_id)
    _log_localapi_response("send_raw_command", result)
    return result


async def upload_file(localapi_ip_port_printer_id: dict, gcode_file: UploadFile, *, trace_id: Optional[str] = None):
    """Upload G-code file to printer. Uses printer_id like the queue API."""
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip_port_printer_id['localapi_ip']}:{localapi_ip_port_printer_id['localapi_port']}/control/add-job"
    content = await gcode_file.read()
    files = {"file": (gcode_file.filename, content, gcode_file.content_type or "application/octet-stream")}
    data = {"printer_id": localapi_ip_port_printer_id["printer_id"]}
    _log_localapi_request("upload_file", endpoint, {"printer_id": data["printer_id"], "filename": gcode_file.filename})
    result = await api_post(
        client=client,
        endpoint=endpoint,
        files=files,
        data=data,
        headers=_localapi_headers(),
        return_error_response=True,
        trace_id=trace_id,
    )
    _log_localapi_response("upload_file", result)
    if result and result.get("ok"):
        return result["data"]
    err = result.get("error", {}) if result else {}
    raise RuntimeError(err.get("message", "Upload failed"))



# UNUSED: set_bed_temperature, set_extruder_temperature
# async def set_bed_temperature(localapi_dict: dict, octoprint_dict: dict, temperature: int):
#     ...
# async def set_extruder_temperature(localapi_dict: dict, octoprint_dict: dict, temperature: int):
#     ...




async def enable_printer_motors(localapi_ip: str, localapi_port: int, printer_id: int, *, trace_id: Optional[str] = None):
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/printer/enable-printer-motors"
    body = {"printer_id": printer_id}
    _log_localapi_request("enable_printer_motors", endpoint, body)
    result = await api_post(client, endpoint, json=body, headers=_localapi_headers(), trace_id=trace_id)
    _log_localapi_response("enable_printer_motors", result)
    # Local API returns {message, status: "success"} (no `ok` / `data` wrapper)
    return result


async def disable_printer_motors(localapi_ip: str, localapi_port: int, printer_id: int, *, trace_id: Optional[str] = None):
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/printer/disable-printer-motors"
    body = {"printer_id": printer_id}
    _log_localapi_request("disable_printer_motors", endpoint, body)
    result = await api_post(client, endpoint, json=body, headers=_localapi_headers(), trace_id=trace_id)
    _log_localapi_response("disable_printer_motors", result)
    return result


async def set_fan_speed(localapi_ip: str, localapi_port: int, printer_id: int, speed: int, *, trace_id: Optional[str] = None):
    """Set fan speed. Speed 0-100 (percentage)."""
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/printer/set-fan-speed"
    body = {"printer_id": printer_id, "speed": speed}
    _log_localapi_request("set_fan_speed", endpoint, body)
    result = await api_post(client, endpoint, json=body, headers=_localapi_headers(), trace_id=trace_id)
    _log_localapi_response("set_fan_speed", result)
    return result


async def preheat(localapi_ip: str, localapi_port: int, printer_id: int, temperature: int, target: str, *, trace_id: Optional[str] = None):
    """Preheat bed or nozzle. Target: "bed" or "nozzle", temperature in Celsius."""
    client = await get_httpx_client()
    endpoint = f"http://{localapi_ip}:{localapi_port}/control/printer/preheat"
    body = {"printer_id": printer_id, "temperature": temperature, "target": target}
    _log_localapi_request("preheat", endpoint, body)
    result = await api_post(client, endpoint, json=body, headers=_localapi_headers(), trace_id=trace_id)
    _log_localapi_response("preheat", result)
    return result








# UNUSED: enable_queue, disable_queue (target old localapi)
# async def enable_queue(localapi_dict: dict, octoprint_dict: dict): ...
# async def disable_queue(localapi_dict: dict, octoprint_dict: dict): ...


"""async def add_localapi(localapi_dict: dict):
    endpoint = f"http://{localapi_dict["localapi_ip"]}:{localapi_dict["localapi_port"]}/localapi/system/add_localapi"
    http_client = await get_httpx_client()
    return await api_post(http_client, endpoint, json=localapi_dict, headers=_localapi_headers())"""

# --- Admin setup (LocalAPI resources) ---
async def add_printer(localapi_dict: dict, new_printer: dict):
    endpoint = f"http://{localapi_dict['localapi_ip']}:{localapi_dict['localapi_port']}/system/add-printer"
    client = await get_httpx_client()
    _log_localapi_request("add_printer", endpoint, new_printer)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=new_printer,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(8.0, connect=3.0),
    )
    _log_localapi_response("add_printer", result)
    return result

async def add_raspberry(localapi_dict: dict, raspberry_payload: dict):
    endpoint = f"http://{localapi_dict['localapi_ip']}:{localapi_dict['localapi_port']}/system/add-raspberry"
    client = await get_httpx_client()
    _log_localapi_request("add_raspberry", endpoint, raspberry_payload)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=raspberry_payload,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(8.0, connect=3.0),
    )
    _log_localapi_response("add_raspberry", result)
    return result

async def add_octoprint(localapi_dict: dict, octoprint_payload: dict):
    endpoint = f"http://{localapi_dict['localapi_ip']}:{localapi_dict['localapi_port']}/system/add-octoprint"
    client = await get_httpx_client()
    _log_localapi_request("add_octoprint", endpoint, octoprint_payload)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=octoprint_payload,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(8.0, connect=3.0),
    )
    _log_localapi_response("add_octoprint", result)
    return result

async def delete_raspberry(localapi_dict: dict, raspberry_id: int):
    body = {
        "raspberry_id": raspberry_id
    }
    endpoint = f"http://{localapi_dict['localapi_ip']}:{localapi_dict['localapi_port']}/system/delete-raspberry"
    client = await get_httpx_client()
    _log_localapi_request("delete_raspberry", endpoint, body)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=body,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(8.0, connect=3.0),
    )
    _log_localapi_response("delete_raspberry", result)
    return result

async def delete_octoprint(localapi_dict: dict, octoprint_id: int):
    body = {
        "octoprint_id": octoprint_id
    }
    endpoint = f"http://{localapi_dict['localapi_ip']}:{localapi_dict['localapi_port']}/system/delete-octoprint"
    client = await get_httpx_client()
    _log_localapi_request("delete_octoprint", endpoint, body)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=body,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(8.0, connect=3.0),
    )
    _log_localapi_response("delete_octoprint", result)
    return result

async def delete_printer(localapi_dict: dict, printer_id: int):
    body = {
        "printer_id": printer_id
    }
    endpoint = f"http://{localapi_dict['localapi_ip']}:{localapi_dict['localapi_port']}/system/delete-printer"
    client = await get_httpx_client()
    _log_localapi_request("delete_printer", endpoint, body)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=body,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(8.0, connect=3.0),
    )
    _log_localapi_response("delete_printer", result)
    return result

async def delete_spool(localapi_dict: dict, spool_id: int):
    body = {
        "spool_id": spool_id
    }
    endpoint = f"http://{localapi_dict['localapi_ip']}:{localapi_dict['localapi_port']}/system/delete-spool"
    client = await get_httpx_client()
    _log_localapi_request("delete_spool", endpoint, body)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=body,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(8.0, connect=3.0),
    )
    _log_localapi_response("delete_spool", result)
    return result

async def add_printer_filament(localapi_dict: dict, filament_payload: dict):
    endpoint = f"http://{localapi_dict['localapi_ip']}:{localapi_dict['localapi_port']}/system/add-printer-filament"
    client = await get_httpx_client()
    _log_localapi_request("add_printer_filament", endpoint, filament_payload)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=filament_payload,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(8.0, connect=3.0),
    )
    _log_localapi_response("add_printer_filament", result)
    return result

async def delete_printer_filament(localapi_dict: dict, octoprint_id: int):
    body = {
        "octoprint_id": octoprint_id
    }
    endpoint = f"http://{localapi_dict['localapi_ip']}:{localapi_dict['localapi_port']}/system/delete-printer-filament"
    client = await get_httpx_client()
    _log_localapi_request("delete_printer_filament", endpoint, body)
    result = await api_post(
        client=client,
        endpoint=endpoint,
        json=body,
        headers=_localapi_headers(),
        return_error_response=True,
        timeout=httpx.Timeout(8.0, connect=3.0),
    )
    _log_localapi_response("delete_printer_filament", result)
    return result


        