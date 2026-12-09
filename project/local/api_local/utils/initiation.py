from __future__ import annotations


import base64
import json
import platform
import subprocess
from typing import Any, List, Optional

import httpx
from pydantic import BaseModel, Field, ValidationError

from config import ALIVE_WEBAPP_URL, WIREGUARD_INTERFACE_PATTERN, get_httpx_client
from utils.system_objects import (
    FilamentPluginClient,
    Job,
    LocalAPI,
    OctoPrintInstance,
    Printer,
    Raspberry,
)


class PrinterLocalapiSetupResponse(BaseModel):
    printer_id: int
    printer_name: str
    position: Optional[str] = None
    serial_port: Optional[str] = None
    baudrate: Optional[int] = None


class FilamentLocalapiSetupResponse(BaseModel):
    filament_type: str
    filament_color: str
    filament_remaining_grams: int


class JobLocalapiSetupResponse(BaseModel):
    job_id: int
    name: str
    file_name: str
    file_bytes: Optional[str] = None

class OctoprintLocalapiSetupResponse(BaseModel):
    octoprint_id: int
    octoprint_ip: str
    octoprint_port: int
    octoprint_api_key: str
    printer: Optional[PrinterLocalapiSetupResponse] = None
    job: Optional[JobLocalapiSetupResponse] = None
    filament: Optional[FilamentLocalapiSetupResponse] = None
    
class RaspberryLocalapiSetupResponse(BaseModel):
    raspberry_id: int
    ip: str
    name : str
    octoprints: List[OctoprintLocalapiSetupResponse] = Field(default_factory=list)


def get_wireguard_info() -> dict[str, Any]:
    """
    Return VPN interface information and whether a WireGuard-like interface is
    currently active.
    """
    system_name = platform.system().lower()

    if system_name == "windows":
        cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            (
                "$adapters = Get-NetAdapter -ErrorAction SilentlyContinue | "
                "Where-Object { "
                f"$_.InterfaceDescription -match '{WIREGUARD_INTERFACE_PATTERN}' "
                f"-or $_.Name -match '{WIREGUARD_INTERFACE_PATTERN}' "
                "}; "
                "$adapters | ForEach-Object { "
                "$a = $_; "
                "$ips = Get-NetIPAddress -InterfaceAlias $a.Name -ErrorAction SilentlyContinue; "
                "$routes = Get-NetRoute -InterfaceIndex $a.ifIndex -ErrorAction SilentlyContinue | "
                "Select-Object -First 64 -ExpandProperty DestinationPrefix; "
                "$ip = ($ips | Where-Object { $_.AddressFamily -eq 'IPv4' } | Select-Object -First 1 -ExpandProperty IPAddress); "
                "if (-not $ip) { "
                "$ip = ($ips | Where-Object { $_.AddressFamily -eq 'IPv6' } | Select-Object -First 1 -ExpandProperty IPAddress) "
                "}; "
                "[PSCustomObject]@{ "
                "name = $a.Name; "
                "status = $a.Status; "
                "linkspeed = $a.LinkSpeed; "
                "ip_address = $ip; "
                "possible_roots = @($routes); "
                "} "
                "} | ConvertTo-Json -Compress"
            ),
        ]
        try:
            out = subprocess.check_output(cmd, text=True, timeout=8).strip()
            if not out:
                return {
                    "active": False,
                    "interfaces": [],
                }
            parsed = json.loads(out)
            interfaces = parsed if isinstance(parsed, list) else [parsed]
            active = any(str(item.get("status", "")).lower() == "up" for item in interfaces)
            return {
                "active": active,
                "interfaces": interfaces,
            }
        except Exception as exc:
            return {
                "active": False,
                "interfaces": [],
            }

    # Linux/macOS fallback: check if an active interface name contains wg/wireguard.
    try:
        link_json = subprocess.check_output(["ip", "-j", "link", "show", "up"], text=True, timeout=8)
        addr_json = subprocess.check_output(["ip", "-j", "addr", "show", "up"], text=True, timeout=8)
        links = json.loads(link_json)
        addrs = json.loads(addr_json)

        addr_by_name: dict[str, dict[str, Any]] = {}
        for item in addrs:
            name = item.get("ifname")
            if not name:
                continue
            ipv4: list[str] = []
            ipv6: list[str] = []
            for addr in item.get("addr_info", []):
                family = str(addr.get("family", "")).lower()
                local = addr.get("local")
                if not local:
                    continue
                if family == "inet":
                    ipv4.append(local)
                elif family == "inet6":
                    ipv6.append(local)
            primary_ip = ipv4[0] if ipv4 else (ipv6[0] if ipv6 else None)
            addr_by_name[name] = {"ip_address": primary_ip}

        interfaces: list[dict[str, Any]] = []
        for link in links:
            name = str(link.get("ifname", ""))
            if not name:
                continue
            lname = name.lower()
            if "wg" in lname or "wireguard" in lname:
                route_prefixes: list[str] = []
                try:
                    route_out = subprocess.check_output(
                        ["ip", "-j", "route", "show", "dev", name],
                        text=True,
                        timeout=8,
                    )
                    route_json = json.loads(route_out)
                    route_prefixes = [
                        str(route.get("dst", "default"))
                        for route in route_json
                        if isinstance(route, dict)
                    ]
                except Exception:
                    route_prefixes = []
                interfaces.append(
                    {
                        "name": name,
                        "status": str(link.get("operstate", "unknown")),
                        "linkspeed": None,
                        "ip_address": addr_by_name.get(name, {}).get("ip_address"),
                        "possible_roots": route_prefixes,
                    }
                )
        return {
            "active": len(interfaces) > 0,
            "interfaces": interfaces,
        }
    except Exception as exc:
        return {
            "active": False,
            "interfaces": [],
        }


# DEAD: never called
# def verify_wireguard_active() -> bool:
#     return bool(get_wireguard_info().get("active"))


async def fetch_setup_from_cloud(httpx_client: httpx.AsyncClient) -> list[RaspberryLocalapiSetupResponse]:
    """
    Fetch setup payload from ALIVE API and validate it against local response models.
    """
    from utils.api_error_handler import api_get
    from utils.local_common_exceptions import APIError

    endpoint = f"{ALIVE_WEBAPP_URL}/system/localapi/setup"
    try:
        payload = await api_get(httpx_client, endpoint)
    except APIError as e:
        raise RuntimeError(f"Failed to fetch setup from cloud: {str(e)}")

    if not isinstance(payload, list):
        raise ValueError("Malformed setup payload: expected a list at top-level")
    try:
        return [RaspberryLocalapiSetupResponse.model_validate(row) for row in payload]
    except ValidationError as exc:
        raise ValueError(f"Malformed setup payload: {exc}") from exc


def _decode_job_file(file_bytes_b64: Optional[str]) -> bytes:
    if not file_bytes_b64:
        return b""
    try:
        return base64.b64decode(file_bytes_b64)
    except Exception:
        # Keep startup resilient even if one persisted job payload is malformed.
        return b""


async def setup_local_api(local_api: LocalAPI) -> None:
    """
    Startup hook to bootstrap LocalAPI from cloud setup.
    """
    print("setup_local_api")
    http_client = await get_httpx_client()
    setup_rows = await fetch_setup_from_cloud(http_client)
    #
    local_api.raspberries.clear()
    local_api.printers.clear()
    local_api.octos.clear()
    local_api.spools.clear()
    local_api._locks.clear()

    for row in setup_rows:
        raspberry = Raspberry(
            raspberry_id=row.raspberry_id,
            ip=row.ip,
            name=row.name,
        )
        local_api.add_raspberry(raspberry)

        for octo_row in row.octoprints:
            octo = OctoPrintInstance(
                octo_id=octo_row.octoprint_id,
                ip=octo_row.octoprint_ip or row.ip,
                port=octo_row.octoprint_port,
                api_key=octo_row.octoprint_api_key,
            )
            local_api.add_octo_to_raspberry(row.raspberry_id, octo)

            if octo_row.printer:
                printer = Printer(
                    printer_id=octo_row.printer.printer_id,
                    name=octo_row.printer.printer_name,
                    position=octo_row.printer.position or "unknown",
                    serial_port=octo_row.printer.serial_port or "",
                    baudrate=octo_row.printer.baudrate or 0,
                )
                local_api.add_printer(printer)
                local_api.link_octo_to_printer(octo.octo_id, printer.printer_id)

            if octo_row.filament:
                octo.filament_plugin = FilamentPluginClient(
                    base_url=octo.base_url,
                    headers=octo.headers,
                    filament_color=octo_row.filament.filament_color,
                    filament_material=octo_row.filament.filament_type,
                    filament_remaining_grams=octo_row.filament.filament_remaining_grams,
                )
                # Keep LocalAPI in-memory spool map aligned with Cloud DB setup.
                # The map is keyed by octoprint_id in system_endpoints.
                local_api.spools[octo.octo_id] = {
                    "octoprint_id": octo.octo_id,
                    "filament_type": octo_row.filament.filament_type,
                    "filament_color": octo_row.filament.filament_color,
                    "filament_grams": int(octo_row.filament.filament_remaining_grams or 0),
                    "plugin_actif": True,
                }
                try:
                    updated_remaining = await octo.filament_plugin.get_remaining_grams(http_client)
                    local_api.spools[octo.octo_id]["filament_grams"] = int(updated_remaining)
                    print(
                        "Filament remaining synced",
                        f"octoprint_id={octo.octo_id}",
                        f"remaining_g={updated_remaining}",
                    )
                except Exception as exc:
                    # Keep startup resilient if one plugin endpoint is unavailable.
                    print(
                        "Failed to sync filament remaining grams",
                        f"octoprint_id={octo.octo_id}",
                        f"error={exc}",
                    )

            if octo_row.job:
                octo.job = Job(
                    job_id=octo_row.job.job_id,
                    name=octo_row.job.name,
                    file_name=octo_row.job.file_name,
                    file_bytes=_decode_job_file(octo_row.job.file_bytes),
                    status="queued",
                )


async def print_localapi_setup(local_api: LocalAPI) -> None:
    """
    Print LocalAPI architecture as a readable hierarchy.
    """
    def _mask_secret(value: str) -> str:
        if not value:
            return ""
        if len(value) <= 8:
            return "*" * len(value)
        return f"{value[:4]}...{value[-4:]}"

    lines: list[str] = []
    lines.append("LocalAPI Architecture")
    lines.append("=" * 80)
    lines.append(
        "Summary: "
        f"raspberries={len(local_api.raspberries)}, "
        f"octoprints={len(local_api.octos)}, "
        f"printers={len(local_api.printers)}"
    )

    if local_api.robot_arm:
        lines.append(
            "RobotArm: "
            f"ip={local_api.robot_arm.ip}, "
            f"port={local_api.robot_arm.port}, "
            f"api_key={_mask_secret(local_api.robot_arm.api_key)}"
        )
    else:
        lines.append("RobotArm: <not configured>")

    if not local_api.raspberries:
        lines.append("Raspberries: <none>")
    else:
        lines.append("Raspberries:")
        for raspberry in sorted(local_api.raspberries.values(), key=lambda r: r.raspberry_id):
            lines.append(
                f"  - Raspberry[{raspberry.raspberry_id}] "
                f"name={raspberry.name} ip={raspberry.ip} "
                f"instances={len(raspberry.instances)}"
            )
            if not raspberry.instances:
                lines.append("      * OctoPrints: <none>")
                continue

            for octo in sorted(raspberry.instances.values(), key=lambda o: o.octo_id):
                lines.append(
                    f"      * OctoPrint[{octo.octo_id}] "
                    f"ip={octo.ip} port={octo.port} "
                    f"api_key={_mask_secret(octo.api_key)}"
                )

                if octo.printer:
                    lines.append(
                        f"          Printer[{octo.printer.printer_id}] "
                        f"name={octo.printer.name} position={octo.printer.position} "
                        f"serial_port={octo.printer.serial_port} baudrate={octo.printer.baudrate}"
                    )
                else:
                    lines.append("          Printer: <not linked>")

                if octo.filament_plugin:
                    lines.append(
                        "          Filament: "
                        f"type={octo.filament_plugin.filament_material}, "
                        f"color={octo.filament_plugin.filament_color}, "
                        f"remaining_g={octo.filament_plugin.filament_remaining_grams}"
                    )
                else:
                    lines.append("          Filament: <not configured>")

                if octo.job:
                    lines.append(
                        f"          Job[{octo.job.job_id}] "
                        f"name={octo.job.name} file={octo.job.file_name} "
                        f"status={octo.job.status} bytes={len(octo.job.file_bytes)}"
                    )
                else:
                    lines.append("          Job: <none>")

    # Quick consistency check between global indexes and raspberry-linked instances.
    indexed_octo_ids = set(local_api.octos.keys())
    linked_octo_ids = {
        octo.octo_id
        for raspberry in local_api.raspberries.values()
        for octo in raspberry.instances.values()
    }
    orphan_indexed = sorted(indexed_octo_ids - linked_octo_ids)
    missing_indexed = sorted(linked_octo_ids - indexed_octo_ids)
    lines.append(
        "Consistency: "
        f"orphan_indexed_octos={orphan_indexed or '[]'}, "
        f"missing_in_global_index={missing_indexed or '[]'}"
    )
    lines.append("=" * 80)

    print("\n".join(lines))
