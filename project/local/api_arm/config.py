from __future__ import annotations

import os
import httpx



API_HOST = "0.0.0.0"
API_PORT = 8001
API_RELOAD = True
API_API_KEY = "<thedata>"


LOCALAPI_IP = "127.0.0.1"  # Use 127.0.0.1 for client connections (0.0.0.0 is for server bind only)
LOCALAPI_PORT = 8000
LOCALAPI_API_KEY = "<thedata>"

# Current cleanup job
CURRENT_CLEANUP_JOB_ID = None
ARM_STATUS = "online"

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
