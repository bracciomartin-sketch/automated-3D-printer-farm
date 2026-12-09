
# app/routers/auth.py


# App Specific
import utils.funct_database as DB_fnct

from config import get_async_session
from models.data_models import HierarchicalTelemetryPayload


# Custom Common 
import common.backend_common.database_functions as COMMON_dbfunctions
from common.backend_common.utils import print_json_with_indent

# PIP libs
from fastapi import APIRouter, Request, Depends, Body
from fastapi.responses import JSONResponse
from typing import List
from sqlalchemy.ext.asyncio import AsyncSession
import starlette.status as status

router = APIRouter(prefix="/telemetry")


# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================


@router.post("/all-system-data")
async def receive_all_system_data(
    request: Request,
    payload: HierarchicalTelemetryPayload = Body(...),
    db_session: AsyncSession = Depends(get_async_session),
):
    """
    LocalAPI sends a POST request to this endpoint to send the data of the octoprints/printers
    """
    # 1. Get IP of sending LocalAPI 
    try:
        localapi_ip = request.client.host
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"detail": "Error getting localapi IP"}
        )          
    
    # Save in DB  
    localapi_id = await COMMON_dbfunctions.get_localapi_id_by_ip(localapi_ip, db_session)  
    if localapi_id is None:
        return JSONResponse(
            status_code=404,
            content={
                "detail": "LocalAPI is not registered in the database",
                "localapi_ip": localapi_ip,
            },
        )

    save_result = await DB_fnct.store_telemetry_payload(
            payload.model_dump(),
            localapi_ip=localapi_ip,
            db_session=db_session,
        )
    #print("save_result", save_result)
    return JSONResponse(
        status_code=200,
        content={"detail": "Hierarchical telemetry payload received successfully.",
        "result": save_result,
        },
    )
 