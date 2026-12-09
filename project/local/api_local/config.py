from __future__ import annotations

import os
import httpx

API_HOST = "0.0.0.0"
API_PORT = 8000
API_RELOAD = True

# Cloud APIs
FRONTEND_WEBAPP_URL    = "http://<thedata>:8000"
FRONTEND_API_KEY = ""
QUEUE_WEBAPP_URL    = "http://<thedata>:8001"
QUEUE_API_KEY = ""
ALIVE_WEBAPP_URL  = "http://<thedata>:8002"
ALIVE_API_KEY = ""

# ARM API
ARM_API_IP = "127.0.0.1"
ARM_API_PORT = 8001
ARM_API_KEY = "<thedata>"

# Polling interval used by the background status loop in main.py
STATUS_LOOP_SECONDS = 5
# Telemetry posting interval (first send is immediate on startup).
TELEMETRY_LOOP_SECONDS = 2

# Cloud Alive API used to fetch LocalAPI setup during startup.
ALIVE_WEBAPP_URL = os.getenv("ALIVE_WEBAPP_URL", "http://<thedata>:8002")

# Startup guard: require WireGuard VPN to be active before setup bootstrap.
REQUIRE_WIREGUARD = os.getenv("REQUIRE_WIREGUARD", "1") == "1"
WIREGUARD_INTERFACE_PATTERN = os.getenv("WIREGUARD_INTERFACE_PATTERN", "WireGuard|Wintun|wg")

# API key required on incoming LocalAPI requests (X-Api-Key header).
LOCAL_API_API_KEY = os.getenv("LOCAL_API_API_KEY", "<thedata>")

# Shared HTTPX client (same lifecycle pattern as local/localapi)
httpx_client: httpx.AsyncClient | None = None


async def get_httpx_client() -> httpx.AsyncClient:
    global httpx_client
    if httpx_client is None:
        httpx_client = httpx.AsyncClient()
    return httpx_client


async def close_httpx_client() -> None:
    global httpx_client
    if httpx_client is not None:
        await httpx_client.aclose()
        httpx_client = None
