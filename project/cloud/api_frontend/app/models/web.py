from sqlalchemy import Column, Integer, Text, ForeignKey, String, DateTime, Float, Boolean
from sqlalchemy.orm import relationship
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime
from pydantic import BaseModel
from typing import Any, Dict, List, Optional
Base = declarative_base()


############################
# FARM MANAGER MODELS
############################


class QueueManagerJob(BaseModel):
    job_id : int
    file_path : str
    user_id : int
    filament_type_id : int
    filament_color : str
    filament_grams : float
    estimated_time : str
    job_status : str


class QueueManagerData(BaseModel):
    printer_id : int
    printer_name : str
    printer_model : str
    jobs : Optional[List[QueueManagerJob]]  # List of jobs associated with the printer



class GlobalDashboardPrinter(BaseModel):
    printer_id : int
    printer_name :str
    printer_ip :str
    printer_status:str
    queue:str
    job_id               : Optional[str]    = None
    estimated_completion : Optional[str]    = None
    bed_temperature      : Optional[float]  = None
    extruder_temperature   : Optional[float]  = None
    filament_name          : Optional[str]    = None
    file_name              : Optional[str]    = None 
    errors: str
    
class GlobalDashboardLocalAPI(BaseModel):
    localapi_id : int
    localapi_ip : str
    localapi_name:str
    localapi_status:str
    printers : List[GlobalDashboardPrinter]


class PrinterDashboard_ONE(BaseModel):
    printer_id : int
    printer_ip: str
    printer_name: str
    printer_status: str
    octoprint_status: str
    bed_temperature     : Optional[float] = None
    extruder_temperature: Optional[float] = None
    errors              : str
    filament            : Optional[str]   = None
    printer_last_activity: Optional[datetime]

    
class PrinterDashboard_Job(BaseModel):
    file_id : int
    file_name : str
    percentage_done : float 
    time_left : str
    elapsed_time : str
    estimated_time : str
    user_id: str

    

class PrinterDashboard_File(BaseModel):
    file_name : str
    user_id : int
    file_path :str
    

class PrinterDashboard(BaseModel):
    one : PrinterDashboard_ONE
    job : Optional[PrinterDashboard_Job] = None
    files: List[PrinterDashboard_File]


class AddPrinter(BaseModel):
    printer_name: str
    printer_ip: str
    printer_port: int
    api_key: str
    printer_status: str = "closed"
    octoprint_state: str = "closed"