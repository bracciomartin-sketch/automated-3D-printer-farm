
# App Specific
import utils.funct_database as DB_fnct

from config import get_async_session
from models.data_models import ConnectionStatus

# Custom Common 
import common.backend_common.database_functions as COMMON_dbfunctions
from common.backend_common.step_logging import log_step

# PIP libs
from fastapi import APIRouter, Request, Depends, Body
from fastapi.responses import JSONResponse
from typing import List,Union
from sqlalchemy.ext.asyncio import AsyncSession
import starlette.status as status
from pydantic import BaseModel
from typing import Optional
router = APIRouter(prefix="/system")


# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================

class PrinterLocalapiSetupResponse(BaseModel):
    printer_id: int
    printer_name: str
    position: str
    serial_port: str
    baudrate: int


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
    octoprints: List[OctoprintLocalapiSetupResponse]

    
@router.get("/localapi/setup",
            responses={
                200: {"description": "Success"},
                501: {"description": "Can't extract IP from request"},
                502: {"description": "No data found for this LocalAPI"},
                503: {"description": "Error finding LocalAPI data in database"},
                504: {"description": "Error fetching LocalAPI setup from database"},
            }, 
            response_model=List[RaspberryLocalapiSetupResponse])
async def get_localapi_setup(request: Request, db_session: AsyncSession = Depends(get_async_session)):
    """
      LocalAPI sends a GET request to this endpoint to obtain his octoprints/printers data.
      OUTPUT must be : 
          pass
      [
  {
    "raspberry_id": 1,
    "ip": "<thedata>",
    "name": "RP1",
    "octoprints": [
      {
        "octoprint_id": 1,
        "octoprint_ip": "<thedata>",
        "octoprint_port": 5000,
        "octoprint_api_key": "<thedata>",
        "printer": {
          "printer_id": 3,
          "printer_name": "Ender3V2",
          "position": "A1",
          "serial_port": "/dev/ttyUSB0",
          "baudrate": 115200
        },
        "filament": {
          "filament_type": "PLA",
          "filament_color": "red",
          "filament_remaining_grams": 1200
        },
        "job": {
          "job_id": 2,
          "name": "airpod",
          "file_name": "airpod.gcode",
          "file_bytes": "BASE64_ENCODED_GCODE_DATA"
        }
      },
      {
        "octoprint_id": 2,
        "octoprint_ip": "<thedata>",
        "octoprint_port": 5001,
        "octoprint_api_key": "<thedata>",
        "printer": {
          "printer_id": 2,
          "printer_name": "PM1",
          "position": "B2",
          "serial_port": "/dev/ttyUSB1",
          "baudrate": 115200
        },
        "filament": {
          "filament_type": "PLA",
          "filament_color": "red",
          "filament_remaining_grams": 987
        },
        "job": {
          "job_id": 3,
          "name": "airpod",
          "file_name": "airpod.gcode",
          "file_bytes": "BASE64_ENCODED_GCODE_DATA"
        }
      }
    ]
  }
]

    """

    # 1. Get IP of the localAPI 
    try:
        localapi_ip = request.client.host
    except Exception as e:
        return JSONResponse(
            status_code=501,
            content={"detail": "Can't extract IP from request"}
        )      
    # 2. Fetch printers associated with this LocalAPI from DB  
    try:    
        localapi_id = await COMMON_dbfunctions.get_localapi_id_by_ip(localapi_ip,db_session)  
        print("localapi_id is", localapi_id)
        if localapi_id is None:
            await log_step(
                "localapi_setup_missing",
                phase="alive_system",
                success_code="OK",
                details={"localapi_ip": localapi_ip, "raspberry_count": 0},
            )
            return []
    except Exception as e:
        return JSONResponse(
            status_code=503,
            content={"detail": "Error finding LocalAPI data in database"}
        )
    
    # 3. Fetch localapi setup from DB
    try:
        localapi_setup_objects = await DB_fnct.fetch_localapi_setup_v3(int(localapi_id),db_session)
        print("localapi_setup_objects is", localapi_setup_objects)
        localapi_setup_raw = await DB_fnct.format_localapi_setup_data(localapi_setup_objects)
        print("localapi_setup_raw is", localapi_setup_raw)
    except Exception as e:
        return JSONResponse(
            status_code=504,
            content={"detail": "Error fetching LocalAPI setup from database"}
        )

    # 4. Validate and return response as List[RaspberryLocalapiSetupResponse]
    try:
        validated_payload: list[RaspberryLocalapiSetupResponse] = [
            RaspberryLocalapiSetupResponse.model_validate(row) for row in localapi_setup_raw
        ]
        await log_step(
            "localapi_setup_fetched",
            phase="alive_system",
            success_code="OK",
            details={"localapi_id": int(localapi_id), "localapi_ip": localapi_ip, "raspberry_count": len(validated_payload)},
        )
        return validated_payload
    except Exception as exc:
        return JSONResponse(
            status_code=504,
            content={"detail": "Malformed setup payload"},
        )


