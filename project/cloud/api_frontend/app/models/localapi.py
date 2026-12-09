from sqlalchemy import Column, Integer, Text, ForeignKey, String, DateTime, Float, Boolean
from sqlalchemy.orm import relationship
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime
from pydantic import BaseModel
from typing import Any, Dict, List, Optional
Base = declarative_base()


# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================

class RawCommand(BaseModel):
    printer_id: int
    command: dict

class MoveHomeCommand(BaseModel):
    printer_id: int
    command: dict

class AddPrinterData(BaseModel):
    printer_ip: str
    printer_name: str
    port: str
    baudrate: int
    api_key: Optional[str] = None

class OctoprintOut(BaseModel):
    octoprint_ip: str
    octoprint_port: int
    octoprint_api_key: str

class PrinterOut(BaseModel):
    printer_name: str
    serial_port: str
    baudrate: int

class PrinterForLocalAPI(BaseModel):
    octoprint: OctoprintOut
    printer: PrinterOut







# COMMANDS
class ConnectPrinterForm(BaseModel):
    printer_name: str
    serial_port: Optional[str] = None
    baudrate: Optional[int] = None
    octoprint_ip: Optional[str] = None
    octoprint_port: Optional[int] = None
    octoprint_api_key: Optional[str] = None


class MoveAxisCommand(BaseModel):
    axis: str
    distance: float
