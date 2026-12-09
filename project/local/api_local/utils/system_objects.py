from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from urllib.parse import quote

import httpx

from config import get_httpx_client
from utils.api_error_handler import api_get, api_post


# -------------------------
# Domain: Spool / Printer / Job
# -------------------------


@dataclass
class Printer:
    printer_id: int
    name: str
    position: str          # "A1", "B2" etc.
    serial_port: str
    baudrate: int
    
    def __repr__(self):
        return f"Printer(printer_id={self.printer_id}, name={self.name}, position={self.position}, serial_port={self.serial_port}, baudrate={self.baudrate})"


@dataclass
class Job:
    job_id: int
    name: str
    file_name: str         # e.g. "part.gcode"
    file_bytes: bytes      # raw gcode file contents
    status: str  # queued/running/done/failed/cancelled
    
    def __repr__(self):
        return f"Job(job_id={self.job_id}, name={self.name}, file_name={self.file_name}, status={self.status})"


class CleanUpJob:
    cleanup_id: int
    print_id: int
    printer_position: str
    
    
# -------------------------
# Robot arm 
# -------------------------


@dataclass
class RobotArm:
    ip: str
    port: int
    api_key: str
    cleanup_job: Optional[CleanUpJob] = None

    # represents
    
    def __repr__(self):
        return f"RobotArm(ip={self.ip}, port={self.port}, api_key={self.api_key})"
    

    @property
    def base_url(self) -> str:
        return f"http://{self.ip}:{self.port}"

    @property
    def headers(self) -> Dict[str, str]:
        return {"X-Api-Key": self.api_key}
    
    async def _get(self, client: httpx.AsyncClient, path: str) -> dict:
        endpoint = f"{self.base_url}/{path}"
        result = await api_get(client, endpoint, headers=self.headers, timeout=httpx.Timeout(8.0))
        return result

    async def _post(self, client: httpx.AsyncClient, path: str, payload: dict) -> dict:
        endpoint = f"{self.base_url}/{path}"
        return await api_post(client, endpoint, json=payload, headers=self.headers, timeout=httpx.Timeout(8.0))
        
        
    async def status(self, client: httpx.AsyncClient) -> dict:
        path = "control/status"
        result = await self._get(client, path)
        return result
    
    async def clear_printer(self, client: httpx.AsyncClient, cleanup_id: int, printer_position: str) -> None:
        path = "control/clear_printer"
        body = {"cleanup_id": cleanup_id, "printer_position": printer_position}
        await self._post(client, path, body)
    

# -------------------------
# OctoPrint instance (controller)
# -------------------------


@dataclass
class FilamentPluginClient:
    base_url: str
    headers: Dict[str, str]
    filament_color: str
    filament_material: str
    filament_remaining_grams: int
    plugin_id: str = "error_filament"


    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")

    def __repr__(self):
        return f"FilamentPluginClient(base_url={self.base_url}, headers={self.headers})"


    def _url(self) -> str:
        # /plugin/<plugin_id>/<subpath>
        return f"{self.base_url}/plugin/{self.plugin_id}"

    async def _get(self, client: httpx.AsyncClient, path: str) -> dict:
        endpoint = f"{self._url()}/{path}"
        result = await api_get(client, endpoint, headers=self.headers, timeout=httpx.Timeout(8.0))
        return result

    
    async def get_remaining_grams(self, client: httpx.AsyncClient) -> int:
        filament = await self._get(client, "filament")
        self.filament_remaining_grams = int(filament["filament_remaining"])
        return self.filament_remaining_grams
    # DEAD: never called
    # async def filament_status(self, client: httpx.AsyncClient) -> dict:
    #     filament = await self._get(client, "status")
    #     return filament

    
@dataclass
class OctoPrintInstance:
    octo_id: int
    ip: str
    port: int
    api_key: str
    printer: Optional[Printer] = None
    filament_plugin: Optional[FilamentPluginClient] = None
    job: Optional[Job] = None

    def __repr__(self):
        return f"OctoPrintInstance(octo_id={self.octo_id}, ip={self.ip}, port={self.port}, api_key={self.api_key})"

    @property
    def base_url(self) -> str:
        return f"http://{self.ip}:{self.port}"

    @property
    def headers(self) -> Dict[str, str]:
        return {"X-Api-Key": self.api_key}

    # GLOBAL FUNCTIONS
    def _build_url(self, path: str) -> str:
        safe_path = path.strip().lstrip("/")
        if not safe_path:
            raise ValueError("OctoPrint path cannot be empty")
        if safe_path.startswith("http://") or safe_path.startswith("https://"):
            raise ValueError("OctoPrint path must be relative")
        return f"{self.base_url}/{safe_path}"

    async def _get(self, client: httpx.AsyncClient, path: str) -> dict:
        url = self._build_url(path)
        try:
            return await api_get(
                client, url,
                headers=self.headers,
                timeout=httpx.Timeout(8.0, connect=3.0),
            )
        except Exception as exc:
            return {"status": "offline", "error": str(exc)}

    async def _post(self, client: httpx.AsyncClient, path: str, payload: dict) -> dict:
        url = self._build_url(path)
        return await api_post(
            client, url,
            json=payload,
            headers=self.headers,
            timeout=httpx.Timeout(8.0, connect=3.0),
        )

    # BASIC API REQUESTS
    async def _get_printer(self, client: httpx.AsyncClient) -> dict:
        printer = await self._get(client, "api/printer")
        #print(f"Printer: {printer}")
        return printer
    
    async def _get_job(self, client: httpx.AsyncClient) -> dict:
        job = await self._get(client, "api/job")
        #print(f"Job: {job}")
        return job
    async def _get_connection(self, client: httpx.AsyncClient) -> dict:
        connection = await self._get(client, "api/connection")
        #print(f"Connection: {connection}")
        return connection
    
    async def connect(self, client: httpx.AsyncClient) -> None:
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")
        #serial_port = self.printer.serial_port
        serial_port = "VIRTUAL"
        baudrate = self.printer.baudrate
        payload = {"command": "connect", "port": serial_port, "baudrate": baudrate}
        print(f"Connect payload: {payload}")
        try:
            await self._post(client, "api/connection", payload)
            self.printer.printer_status = "operational"
            return True
        except Exception:
            self.printer.printer_status = "closed"
            return False

    async def disconnect(self, client: httpx.AsyncClient) -> None:
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")
        payload = {"command": "disconnect"}
        try:
            await self._post(client, "api/connection", payload)
            self.printer.printer_status = "closed"
            return True
        except Exception:
            self.printer.printer_status = "error"
            return False

    async def move_home(self, client: httpx.AsyncClient, command: dict) -> None:
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")
        payload = {"command": "home", "axes": command["axes"]}
        try:
            await self._post(client, "api/printer/printhead", payload)
            return True
        except Exception:
            return False
    
    async def move_axis(self, client: httpx.AsyncClient, command: dict) -> None:
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")
        # OctoPrint jog API expects: command, x, y, z, speed
        payload = {
            "command": "jog",
            "x": float(command.get("x", 0)),
            "y": float(command.get("y", 0)),
            "z": float(command.get("z", 0)),
            "speed": int(command.get("speed", 0)),
        }
        try:
            await self._post(client, "api/printer/printhead", payload)
            return True
        except Exception:
            return False
    
    async def enable_printer_motors(self, client: httpx.AsyncClient) -> None:
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")
        payload = { "command": "M17" }
        try:
            await self._post(client, "api/printer/command", payload)
            return True
        except Exception:
            return False
    
    async def disable_printer_motors(self, client: httpx.AsyncClient) -> None:
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")
        payload = { "command": "M84" }
        try:
            await self._post(client, "api/printer/command", payload)
            return True
        except Exception:
            return False
        
    async def set_fan_speed(self, client: httpx.AsyncClient, speed: int) -> None:
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")
        if speed < 0 or speed > 255:
            raise ValueError("Speed must be between 0 and 255")

        payload = {"command": f"M106 S{speed}"}
        try:
            await self._post(client, "api/printer/command", payload)
            return True
        except Exception:
            return False

    async def send_raw_command(self, client: httpx.AsyncClient, command: str) -> None:
        """Send a raw G-code command string to OctoPrint (e.g. M24, M25, G28)."""
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")
        payload = {"command": command.strip()}
        await self._post(client, "api/printer/command", payload)

    async def preheat_bed(self, client: httpx.AsyncClient, temperature: int) -> None:
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")
        

        payload = {
            "command": "target",
            "target": temperature
        }
        try:
            await self._post(client, "api/printer/bed", payload)
            return True
        except Exception:
            return False
    
    async def preheat_tool(self, client: httpx.AsyncClient, temperature: int, tool: str = "tool0") -> None:
        if not self.printer:
            raise ValueError("OctoPrintInstance has no linked Printer")

        payload = {
            "command": "target",
            "targets": {
                "tool0": temperature
                }
        }
        try:
            await self._post(client, "api/printer/tool", payload)
            return True
        except Exception:
            return False
    

    #JOB FUNCTIONS
    async def upload_gcode(
        self,
        client: httpx.AsyncClient,
        job: Job,
        select: bool = True,
        auto_print: bool = False,
    ) -> None:
        """
        Upload gcode to OctoPrint via POST /api/files/local (multipart).
        Optionally select and start print.
        """
        files = {"file": (job.file_name, job.file_bytes, "text/plain")}
        data = {"select": "true" if select else "false", "print": "true" if auto_print else "false"}
        url = self._build_url("api/files/local")
        await api_post(
            client, url,
            files=files,
            data=data,
            headers=self.headers,
            timeout=httpx.Timeout(30.0, connect=5.0),
        )
    
    # DEAD: never called
    # async def unselect_current_job(self, client: httpx.AsyncClient) -> None:
    #     resp = await self._post(client, "api/files/local/current", {"command": "unselect"})
    #     return resp
        
    # Job Commands
    async def start_print(self, client: httpx.AsyncClient) -> None:
        await self._post(client, "api/job", {"command": "start"})

    async def cancel_print(self, client: httpx.AsyncClient) -> None:
        url = self._build_url("api/job")
        payload = {"command": "cancel"}
        from utils.local_common_exceptions import APIError
        try:
            await api_post(
                client, url,
                json=payload,
                headers=self.headers,
                timeout=httpx.Timeout(8.0, connect=3.0),
            )
        except APIError as exc:
            msg = getattr(exc, "message", str(exc)).lower()
            if (
                "printer is neither printing nor paused" in msg
                and "cancel" in msg
                and "cannot be performed" in msg
            ):
                return
            raise RuntimeError(msg or "Cancel failed")

    async def unselect_file(self, client: httpx.AsyncClient, file_name: str) -> None:
        """
        Unselect a specific GCODE file in OctoPrint:
        POST /api/files/local/<file_name> { "command": "unselect" }.
        """
        safe_name = quote(file_name, safe="")
        url = self._build_url(f"api/files/local/{safe_name}")
        payload = {"command": "unselect"}
        from utils.local_common_exceptions import APIError
        try:
            await api_post(
                client,
                url,
                json=payload,
                headers=self.headers,
                timeout=httpx.Timeout(8.0, connect=3.0),
            )
        except APIError as exc:
            msg = getattr(exc, "message", str(exc)).lower()
            # OctoPrint may reject unselect if nothing is selected anymore.
            if "unselect" in msg and ("cannot be performed" in msg or "no file selected" in msg):
                return
            raise RuntimeError(msg or "Unselect failed")

    async def set_bed_temperature(self, client: httpx.AsyncClient, temperature_c: int) -> None:
        await self._post(client, "api/printer/bed", {"command": "target", "target": int(temperature_c)})

    async def set_tool_temperature(self, client: httpx.AsyncClient, temperature_c: int, tool: str = "tool0") -> None:
        await self._post(client, "api/printer/tool", {"command": "target", "targets": {tool: int(temperature_c)}})

    async def set_fan_speed(self, client: httpx.AsyncClient, speed_0_255: int) -> None:
        speed = max(0, min(255, int(speed_0_255)))
        await self._post(client, "api/printer/command", {"command": f"M106 S{speed}"})

    async def stop_and_cooldown(self, client: httpx.AsyncClient) -> None:
        # Best-effort sequence: stop print, cool bed/tool, fan off.
        # Continue through all commands and raise one aggregated error if any failed.
        errors: list[str] = []
        for action in (
            ("cancel_print", self.cancel_print(client)),
            ("set_bed_temperature", self.set_bed_temperature(client, 0)),
            ("set_tool_temperature", self.set_tool_temperature(client, 0)),
            ("set_fan_speed", self.set_fan_speed(client, 0)),
        ):
            action_name, coro = action
            try:
                await coro
            except Exception as exc:
                errors.append(f"{action_name}: {exc}")
        if errors:
            raise RuntimeError("; ".join(errors))

    async def get_status(self, client: httpx.AsyncClient) -> dict:
        # lightweight: connection + job
        connection, job = await asyncio.gather(
            self._get(client, "api/connection"),
            self._get(client, "api/job"),
        )
        return {"connection": connection, "job": job}

    async def get_printer_status_v2(self, client: httpx.AsyncClient) -> dict:
        if self.printer is None:
            return {"status": "error", "error": "Printer not found"}
        if client is None:
            client = await get_httpx_client()

        status = await self._get(client, "api/connection")
        if status is None or "current" not in status:
            return {"status": "error", "error": status.get("error", "Connection status not found") if isinstance(status, dict) else "Connection status not found"}
        try:
            printer_status = str(status.get("current", {}).get("state", "")).lower()
        except (AttributeError, TypeError):
            return {"status": "error", "error": "Invalid connection response"}
        if printer_status == "operational":
            return {"status": "online", "error": None}
        elif printer_status == "closed":
            return {"status": "offline", "error": None}
        elif printer_status == "printing":
            return {"status": "printing", "error": None}
        elif printer_status == "paused":
            return {"status": "paused", "error": None}
        elif printer_status == "error":
            return {"status": "error", "error": None}
        else:
            return {"status": "error", "error": "Unknown printer status"}
   
    async def get_printer_status(self, client: Optional[httpx.AsyncClient] = None) -> dict:
        if self.printer is None:
            return {"status": None, "error": "Printer not found"}
        if client is None:
            client = await get_httpx_client()
        try:
            status = await self._get(client, "api/printer")
            return {"status": status, "error": None}
        except RuntimeError as exc:
            return {"status": "offline", "error": str(exc)}
        except Exception as exc:
            return {"status": "offline", "error": str(exc)}
            
    async def get_octoprint_status(self, client: Optional[httpx.AsyncClient] = None) -> dict:
        """
        OctoPrint *service* reachability: successful GET /api/version with a normal body.
        Printer serial state stays on Printer / connection APIs; do not conflate here.
        """
        if client is None:
            client = await get_httpx_client()

        try:
            data = await self._get(client, "api/version")
            if isinstance(data, dict) and data.get("status") == "offline":
                return {"status": "offline", "error": data.get("error")}
            if isinstance(data, dict) and (data.get("api") or data.get("server")):
                return {"status": "online", "error": None}
            return {"status": "offline", "error": "Unexpected /api/version response"}
        except RuntimeError as exc:
            return {"status": "offline", "error": str(exc)}
        except Exception as exc:
            return {"status": "offline", "error": str(exc)}


# -------------------------
# Raspberry (host)
# -------------------------

@dataclass
class Raspberry:
    raspberry_id: int
    ip: str
    name: str = ""
    instances: Dict[int, OctoPrintInstance] = field(default_factory=dict)
    max_instances: int = 4

    def add_instance(self, inst: OctoPrintInstance) -> None:
        if len(self.instances) >= self.max_instances:
            raise ValueError(f"Raspberry {self.raspberry_id} already has {self.max_instances} instances")
        # Ensure unique port on this raspberry
        if any(x.port == inst.port for x in self.instances.values()):
            raise ValueError(f"Port {inst.port} already used on Raspberry {self.raspberry_id}")
        self.instances[inst.octo_id] = inst

    def list_instances(self) -> List[OctoPrintInstance]:
        return list(self.instances.values())


# -------------------------
# Local API (manager)
# -------------------------

@dataclass
class LocalAPI:
    raspberries: Dict[int, Raspberry] = field(default_factory=dict)
    printers: Dict[int, Printer] = field(default_factory=dict)
    octos: Dict[int, OctoPrintInstance] = field(default_factory=dict)
    spools: Dict[int, dict] = field(default_factory=dict)
    robot_arm : RobotArm = None

    # Optional: prevent two commands at same time per printer
    _locks: Dict[int, asyncio.Lock] = field(default_factory=dict)

    def _lock_for(self, printer_id: int) -> asyncio.Lock:
        if printer_id not in self._locks:
            self._locks[printer_id] = asyncio.Lock()
        return self._locks[printer_id]

    # ----- registration / linking -----

    def add_raspberry(self, rasp: Raspberry) -> None:
        self.raspberries[rasp.raspberry_id] = rasp

    def add_printer(self, printer: Printer) -> None:
        self.printers[printer.printer_id] = printer
        
    def add_robot_arm(self, robot_arm: RobotArm) -> None:
        self.robot_arm = robot_arm

    def add_octo_to_raspberry(self, rasp_id: int, octo: OctoPrintInstance) -> None:
        self.raspberries[rasp_id].add_instance(octo)
        self.octos[octo.octo_id] = octo

    def link_octo_to_printer(self, octo_id: int, printer_id: int) -> None:
        self.octos[octo_id].printer = self.printers[printer_id]

    def find_octo_by_printer(self, printer_id: int) -> OctoPrintInstance:
        for o in self.octos.values():
            if o.printer and o.printer.printer_id == printer_id:
                return o
        raise ValueError(f"No OctoPrintInstance linked to printer_id={printer_id}")

    def find_octo_by_ip_port(self, ip: str, port: int) -> OctoPrintInstance:
        """Find OctoPrintInstance by ip and port (e.g. from Leo Plugin event payload)."""
        for o in self.octos.values():
            if o.ip == ip and o.port == port:
                return o
        raise ValueError(f"No OctoPrintInstance found for {ip}:{port}")

    # ----- actions -----

    async def start_job(self, printer_id: int, job: Job) -> None:
        octo = self.find_octo_by_printer(printer_id)
        client = await get_httpx_client()

        async with self._lock_for(printer_id):
            await octo.connect(client)                 # optional; remove if always connected
            await octo.upload_gcode(client, job, select=True, auto_print=False)
            await octo.start_print(client)
            job.status = "running"
            octo.job = job

    async def cancel_job(self, printer_id: int) -> None:
        octo = self.find_octo_by_printer(printer_id)
        client = await get_httpx_client()
        async with self._lock_for(printer_id):
            await octo.cancel_print(client)
            if octo.job:
                octo.job.status = "cancelled"
                octo.job = None

    async def status(self, printer_id: int) -> dict:
        octo = self.find_octo_by_printer(printer_id)
        client = await get_httpx_client()
        return await octo.get_status(client)

    async def shutdown_printer(self, printer_id: int) -> None:
        octo = self.find_octo_by_printer(printer_id)
        client = await get_httpx_client()
        async with self._lock_for(printer_id):
            await octo.stop_and_cooldown(client)
            if octo.job:
                octo.job.status = "cancelled"
                octo.job = None
                
