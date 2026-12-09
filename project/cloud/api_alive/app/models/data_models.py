from pydantic import BaseModel
from typing import Optional


# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================





#***
# LocalAPI Setup Models
#***

  
#***
# Connection Status Models
#***
class ConnectionStatus(BaseModel):
    octoprint_id: int
    octoprint_status: str
    printer_id: int
    printer_status: str
    error : Optional[str] = None

#***
# Hierarchical Telemetry Models (api_local v2)
#***
class CleanupJobTelemetry(BaseModel):
    cleanup_id: Optional[int] = None


class ArmTelemetry(BaseModel):
    status: str
    cleanup_job: Optional[CleanupJobTelemetry] = None  


class PrinterTelemetry(BaseModel):
    printer_id: Optional[int] = None
    status: str
    bed_temperature: Optional[float] = None
    tool_temperature: Optional[float] = None


class JobTelemetry(BaseModel):
    job_id: Optional[int] = None
    print_time_left: Optional[int] = None
    print_time: Optional[int] = None
    percentage_done: Optional[float] = None


class FilamentTelemetry(BaseModel):
    filament_grams_remaining: Optional[float] = None


class OctoprintTelemetry(BaseModel):
    octoprint_id: int
    status: str
    printer: Optional[PrinterTelemetry] = None
    job: Optional[JobTelemetry] = None  
    filament: Optional[FilamentTelemetry] = None  


class RaspberryTelemetry(BaseModel):
    raspberry_id: int
    status: str
    octoprints: Optional[list[OctoprintTelemetry]] = None  


class HierarchicalTelemetryPayload(BaseModel):
    localapi_status: str
    arm: ArmTelemetry
    raspberries: Optional[list[RaspberryTelemetry]] = None  