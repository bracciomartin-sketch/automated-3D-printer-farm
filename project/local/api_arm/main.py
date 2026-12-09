# ID 85069169
from __future__ import annotations

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from typing import Iterable
import config
from fastapi import Depends, FastAPI, Header, HTTPException

from endpoints.localapi_endpoints import router as localapi_router
from endpoints.test_endpoints import router as test_router

from config import (
    close_httpx_client,
    API_HOST,
    API_PORT,
    API_RELOAD,
    API_API_KEY
)
async def verify_api_key(x_api_key: str | None = Header(default=None, alias="X-Api-Key")) -> None:
    if not API_API_KEY:
        return
    if not x_api_key or not secrets.compare_digest(x_api_key, API_API_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")



# ---------------- lifespan ----------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        yield
    finally:
        await close_httpx_client()

app = FastAPI(dependencies=[Depends(verify_api_key)])
app.router.lifespan_context = lifespan
 
app.include_router(localapi_router)
app.include_router(test_router)  #Unused 

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=API_HOST, port=API_PORT, reload=API_RELOAD, access_log=False)