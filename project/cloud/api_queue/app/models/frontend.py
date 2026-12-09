from sqlalchemy import Column, Integer, Text, ForeignKey, String, DateTime, Float, Boolean
from sqlalchemy.orm import relationship
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime
from pydantic import BaseModel
from typing import Any, Dict, List, Optional


# For setup of new job

# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================

class NewJob(BaseModel):
    file_id: int
    user_id: int
    filament_type_id: Optional[int] = None  # Filament type id, or None for "any"
    filament_color_id: Optional[int] = None  # Filament color id, or None for "any"
    job_type: str
    deadline_at: Optional[datetime] = None
    use_earliest_deadline: bool = False

class ResponseNewJob(BaseModel):
    print_time: str
    filament_weight_g: float
    job_id: int
    filament_type_id: int
    filament_color_id: int
    estimated_finish_datetime: datetime
    estimated_start_datetime: Optional[datetime] = None
    suggested_printer_id: int
    confirmation_required: bool
    job_type: Optional[str] = None
    submitted_job_type: Optional[str] = None
    deadline_at: Optional[datetime] = None
    requested_deadline_at: Optional[datetime] = None
    earliest_possible_at: Optional[datetime] = None
    deadline_adjusted: bool = False
    deadline_adjust_reason: Optional[str] = None
    on_site_downgraded: bool = False
    use_earliest_deadline: bool = False
    confirmation_expires_at: Optional[datetime] = None
  
class ConfirmJob(BaseModel):
    job_id: int
    accept: bool
 
class ResponseConfirmJob(BaseModel):
    job_id: int
    status: str
    estimated_start_datetime: datetime
    estimated_finish_datetime: datetime  
    

  