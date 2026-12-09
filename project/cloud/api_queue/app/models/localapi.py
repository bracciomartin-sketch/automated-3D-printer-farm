from sqlalchemy import Column, Integer, Text, ForeignKey, String, DateTime, Float, Boolean
from sqlalchemy.orm import relationship
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime
from pydantic import BaseModel
from typing import Any, Dict, List, Optional
Base = declarative_base()
### DATAMODELS

# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================


# UNUSED: api_queue uses LeoPluginEvent in localapi_endpoints; api_frontend uses models.web.
class JobHookData(BaseModel):
    printer_id: int
    job_id: int
    command: str

















