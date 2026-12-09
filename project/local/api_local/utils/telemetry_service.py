from __future__ import annotations


import asyncio
from typing import Any

from config import TELEMETRY_LOOP_SECONDS, get_httpx_client
from utils.localapi_functions import send_printer_data_loop
from utils.system_objects import LocalAPI, OctoPrintInstance, RobotArm


def _safe_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        return int(value)
    except Exception:
        return None


def _safe_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except Exception:
        return None


def _is_octoprint_reachable(version_payload: Any) -> bool:
    """
    True when GET /api/version returned a normal OctoPrint body (HTTP layer succeeded
    via api_get and JSON includes version fields). False when unreachable or error stub.
    """
    if not isinstance(version_payload, dict):
        return False
    if version_payload.get("status") == "offline":
        return False
    return bool(version_payload.get("api") or version_payload.get("server"))


def _normalize_printer_status(
    connection_payload: dict[str, Any] | None,
    job_payload: dict[str, Any] | None,
) -> str:
    if not connection_payload and not job_payload:
        return "offline"
    current = connection_payload.get("current", {}) if connection_payload else {}
    current_state = str(current.get("state") or "").strip().lower()
    if current_state:
        if current_state in {"printing", "paused", "operational", "closed", "offline"}:
            if current_state == "operational":
                return "online"
            if current_state == "closed":
                return "offline"
            return current_state
        return current_state

    job_state = str(job_payload.get("state") or "").strip().lower() if job_payload else ""
    if job_state == "printing":
        return "printing"
    if job_state:
        return "online"
    return "offline"


def _offline_octoprint_payload(
    octo: OctoPrintInstance,
    *,
    octoprint_line_status: str = "offline",
) -> dict[str, Any]:
    printer_payload = None
    if octo.printer is not None:
        printer_payload = {
            "printer_id": octo.printer.printer_id,
            "status": "offline",
            "bed_temperature": None,
            "tool_temperature": None,
        }

    job_payload = None
    if octo.job is not None:
        job_payload = {
            "job_id": octo.job.job_id,
            "print_time_left": None,
            "print_time": None,
            "percentage_done": None,
        }

    filament_payload = None
    if octo.filament_plugin is not None:
        filament_payload = {
            "filament_grams_remaining": octo.filament_plugin.filament_remaining_grams
        }

    return {
        "octoprint_id": octo.octo_id,
        "status": octoprint_line_status,
        "printer": printer_payload,
        "job": job_payload,
        "filament": filament_payload,
    }


async def _resolve_filament_remaining_grams(octo: OctoPrintInstance, client: Any) -> int:
    if not octo.filament_plugin:
        return 0
    try:
        # Use plugin endpoint as source of truth when available.
        octo.filament_plugin.filament_remaining_grams = await octo.filament_plugin.get_remaining_grams(client)
    except Exception:
        pass
    return octo.filament_plugin.filament_remaining_grams


def _apply_octoprint_runtime_state(
    octo: OctoPrintInstance,
    *,
    octoprint_status: str,
    printer_status: str,
    bed_temperature: float | None,
    tool_temperature: float | None,
    print_time_left: int | None,
    print_time: int | None,
    percentage_done: int | None,
) -> None:
    """
    Keep OctoPrintInstance runtime fields in sync with latest polled telemetry.
    """
    octo.octoprint_status = octoprint_status
    octo.printer_status = printer_status
    octo.bed_temperature = bed_temperature
    octo.tool_temperature = tool_temperature
    octo.print_time_left = print_time_left
    octo.print_time = print_time
    octo.percentage_done = percentage_done
    if octo.job is not None:
        octo.job.status = printer_status


async def _fetch_octoprint_payload(octo: OctoPrintInstance) -> dict[str, Any]:
    client = await get_httpx_client()
    filament_remaining = await _resolve_filament_remaining_grams(octo, client)
    has_printer = octo.printer is not None
    has_job = octo.job is not None
    has_filament = octo.filament_plugin is not None
    reconnect_attempted = False

    version_payload = await octo._get(client, "api/version")
    octoprint_reachable = _is_octoprint_reachable(version_payload)
    if not octoprint_reachable:
        _apply_octoprint_runtime_state(
            octo,
            octoprint_status="offline",
            printer_status="offline",
            bed_temperature=None,
            tool_temperature=None,
            print_time_left=None,
            print_time=None,
            percentage_done=None,
        )
        payload = _offline_octoprint_payload(octo)
        if payload.get("filament") is not None:
            payload["filament"]["filament_grams_remaining"] = filament_remaining
        return payload

    def _payload_has_error(payload: Any) -> bool:
        return isinstance(payload, dict) and payload.get("status") == "offline" and bool(payload.get("error"))

    async def _fetch_triplet() -> tuple[dict, dict, dict]:
        return await asyncio.gather(
            octo._get_connection(client),
            octo._get_job(client),
            octo._get_printer(client),
        )
    connection_payload = job_payload = printer_payload = None
    try:
        connection_payload, job_payload, printer_payload = await _fetch_triplet()
        if (
            not reconnect_attempted
            and has_printer
            and (
                _payload_has_error(connection_payload)
                or _payload_has_error(job_payload)
                or _payload_has_error(printer_payload)
            )
        ):
            reconnect_attempted = True
            try:
                await octo.connect(client)
            except Exception:
                pass
            connection_payload, job_payload, printer_payload = await _fetch_triplet()
    except Exception:
        if not reconnect_attempted and has_printer:
            reconnect_attempted = True
            try:
                await octo.connect(client)
                connection_payload, job_payload, printer_payload = await _fetch_triplet()
            except Exception:
                connection_payload = job_payload = printer_payload = None
        if connection_payload is None or job_payload is None or printer_payload is None:
            _apply_octoprint_runtime_state(
                octo,
                octoprint_status="online",
                printer_status="offline",
                bed_temperature=None,
                tool_temperature=None,
                print_time_left=None,
                print_time=None,
                percentage_done=None,
            )
            payload = _offline_octoprint_payload(octo, octoprint_line_status="online")
            if payload.get("filament") is not None:
                payload["filament"]["filament_grams_remaining"] = filament_remaining
            return payload

    temperature = printer_payload.get("temperature", {}) if isinstance(printer_payload, dict) else {}
    bed_data = temperature.get("bed", {}) if isinstance(temperature, dict) else {}
    tool0_data = temperature.get("tool0", {}) if isinstance(temperature, dict) else {}
    progress = job_payload.get("progress", {}) if isinstance(job_payload, dict) else {}
    octoprint_status = "online"
    printer_status = _normalize_printer_status(
        connection_payload if isinstance(connection_payload, dict) else None,
        job_payload if isinstance(job_payload, dict) else None,
    )
    bed_temperature = _safe_float(bed_data.get("actual") if isinstance(bed_data, dict) else None)
    tool_temperature = _safe_float(tool0_data.get("actual") if isinstance(tool0_data, dict) else None)
    print_time_left = _safe_int(progress.get("printTimeLeft") if isinstance(progress, dict) else None)
    print_time = _safe_int(progress.get("printTime") if isinstance(progress, dict) else None)
    percentage_done = _safe_int(progress.get("completion") if isinstance(progress, dict) else None)
    job_id = octo.job.job_id if octo.job else None
    _apply_octoprint_runtime_state(
        octo,
        octoprint_status=octoprint_status,
        printer_status=printer_status,
        bed_temperature=bed_temperature,
        tool_temperature=tool_temperature,
        print_time_left=print_time_left,
        print_time=print_time,
        percentage_done=percentage_done,
    )

    return {
        "octoprint_id": octo.octo_id,
        "status": octo.octoprint_status,
        "printer": (
            {
                "printer_id": octo.printer.printer_id,
                "status": octo.printer_status,
                "bed_temperature": octo.bed_temperature,
                "tool_temperature": octo.tool_temperature,
            }
            if has_printer
            else None
        ),
        "job": (
            {
                "job_id": job_id,
                "print_time_left": octo.print_time_left,
                "print_time": octo.print_time,
                "percentage_done": octo.percentage_done,
            }
            if has_job
            else None
        ),
        "filament": (
            {
                "filament_grams_remaining": filament_remaining
            }
            if has_filament
            else None
        ),
    }


async def _build_arm_payload(robot_arm: RobotArm | None) -> dict[str, Any]:
    if robot_arm is None:
        return {"status": "offline", "cleanup_job": {"cleanup_id": None}}

    client = await get_httpx_client()
    try:
        raw_status = await robot_arm.status(client)
        if isinstance(raw_status, dict):
            arm_status = str(raw_status.get("status") or raw_status.get("state") or "online").lower()
        else:
            arm_status = "online" if bool(raw_status) else "offline"
    except Exception:
        arm_status = "offline"
        raw_status = {}

    # Get cleanup_id from Arm API response (control/status returns cleanup_job.cleanup_id)
    cleanup_id = None
    if isinstance(raw_status, dict):
        cj = raw_status.get("cleanup_job")
        if isinstance(cj, dict):
            cleanup_id = _safe_int(cj.get("cleanup_id"))
        if cleanup_id is None:
            cleanup_id = _safe_int(raw_status.get("cleanup_id"))

    return {"status": arm_status, "cleanup_job": {"cleanup_id": cleanup_id}}


async def build_telemetry_payload(local_api: LocalAPI) -> dict[str, Any]:
    raspberries_payload: list[dict[str, Any]] = []
    for raspberry in sorted(local_api.raspberries.values(), key=lambda item: item.raspberry_id):
        octo_payloads: list[dict[str, Any]] = []
        octos = sorted(raspberry.instances.values(), key=lambda item: item.octo_id)
        for octo in octos:
            octo_payloads.append(await _fetch_octoprint_payload(octo))
        raspberries_payload.append(
            {
                "raspberry_id": raspberry.raspberry_id,
                "status": "online",
                "octoprints": octo_payloads,
            }
        )

    return {
        "localapi_status": "online",
        "arm": await _build_arm_payload(local_api.robot_arm),
        "raspberries": raspberries_payload,
    }


async def run_telemetry_loop(local_api: LocalAPI, stop_event: asyncio.Event) -> None:
    """
    Send telemetry immediately, then every TELEMETRY_LOOP_SECONDS until stop_event is set.
    """
    while not stop_event.is_set():
        try:
            payload = await build_telemetry_payload(local_api)
            await send_printer_data_loop(payload)
        except Exception as exc:
            pass

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=TELEMETRY_LOOP_SECONDS)
        except asyncio.TimeoutError:
            continue
