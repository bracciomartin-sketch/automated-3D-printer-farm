from __future__ import annotations

from datetime import datetime
from multiprocessing.pool import INIT
from typing import Optional, List
from enum import StrEnum

from sqlalchemy import (
    ForeignKey, String, Integer, Float, Boolean, DateTime, Text, UniqueConstraint,
    text, CheckConstraint
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, DeclarativeBase




class Base(DeclarativeBase):
    pass
# ============================
# Enums
# ============================
class LocalAPIStatus(StrEnum):
    ONLINE = "online"
    OFFLINE = "offline"
    INITIALIZING = "initializing"

class RaspberryStatus(StrEnum):
    ONLINE = "online"
    OFFLINE = "offline"
    INITIALIZING = "initializing"

class OctoPrintAPIStatus(StrEnum):
    ONLINE = "online"
    OFFLINE = "offline"
    ERROR = "error"
    INITIALIZING = "initializing"

class PrinterStatus(StrEnum):
    ONLINE = "online"
    OFFLINE = "offline"
    ERROR = "error"
    PRINTING = "printing"
    CLEANING = "cleaning"   # Cleaning the printer after printing. With Robot ARM
    PREPARING = "preparing" # Waiting for printer to be ready to print. Preheat of bed and extruder.
    FAILED = "failed"
    BLOCKED = "blocked"
    INITIALIZING = "initializing"

class PrinterBlockedReason(StrEnum):
    CLEANUP = "cleanup"
    CLEANUP_ERROR_1 = "cleanup_error_1"
    CLEANUP_ERROR_2 = "cleanup_error_2"
    SEND_JOB_ERROR = "send_job_error"
    #PRINT_JOB_START = "print_job_start"
    STATUS_CHECK_ERROR = "status_check_error"
    FILAMENT_CHECK_ERROR = "filament_check_error"
    API_CHECK_ERROR = "api_check_error"
    OFFLINE = "offline"
    ARM_FAILURE = "arm_failure"

class JobStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    PRINTING = "printing"
    COMPLETED = "completed"
    FAILED = "failed"
    STORED = "stored"
    BLOCKED = "blocked"

class JobType(StrEnum):
    ON_SITE = "on_site"
    VIP = "vip"
    NORMAL = "normal"
    FAILED = "failed"  # one automatic reprint after a mid-print failure

class QueueStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    PRINTING = "printing"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"  # New: e.g., waiting for cleanup
    
class CleanupStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    CLEANING = "cleaning"
    COMPLETED = "completed"
    FAILED = "failed"

class ArmStatus(StrEnum):
    ONLINE = "online"
    BUSY = "busy"
    OFFLINE = "offline"
    #FAILED = "failed"
    BLOCKED = "blocked"
    
class ErrorType(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    
    
class UserRoles(StrEnum):
    USER = "user"
    ADMIN = "admin"

class FilamentSpoolStatus(StrEnum):
    ONLINE = "online"
    OFFLINE = "offline"
    NO_PLUGIN = "no_plugin"
    INITIALIZING = "initializing"

# ============================
# Tables
# ============================


class AllSystemDataLog(Base):
    __tablename__ = "AllSystemDataLogs"

    log_id: Mapped[int] = mapped_column(primary_key=True)
    localapi_id: Mapped[int] = mapped_column(ForeignKey("LocalAPIs.localapi_id"), nullable=False)
    datetime: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= False)
    data: Mapped[Text] = mapped_column(Text, nullable=False)


class Arm(Base):
    __tablename__ = "Arms"

    arm_id: Mapped[int] = mapped_column(primary_key=True, server_default=text("1"))
    port: Mapped[Optional[int]] = mapped_column(Integer, nullable= False)
    status: Mapped[Optional[str]] = mapped_column(String, nullable= False)
    current_cleanup_id: Mapped[Optional[int]] = mapped_column(ForeignKey("CleanupTasks.cleanup_id"), nullable= True)
    last_activity: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= True)
    localapi_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("LocalAPIs.localapi_id", ondelete="CASCADE"),
        nullable=True,
    )

    current_cleanup: Mapped[Optional["CleanupTask"]] = relationship()
    localapi: Mapped[Optional["LocalAPI"]] = relationship(back_populates="arms")
class CleanupTask(Base):
    __tablename__ = "CleanupTasks"

    cleanup_id: Mapped[int] = mapped_column(primary_key=True)
    queue_id: Mapped[Optional[int]] = mapped_column(ForeignKey("Queues.queue_id", ondelete="SET NULL"))
    printer_id: Mapped[int] = mapped_column(ForeignKey("Printers.printer_id", ondelete="CASCADE"), nullable=False)
    status: Mapped[CleanupStatus] = mapped_column(String(20), nullable=False, server_default=text("'pending'"))
    requested_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"), nullable=False)
    start: Mapped[Optional[datetime]] = mapped_column(DateTime)
    finish: Mapped[Optional[datetime]] = mapped_column(DateTime)
    errors: Mapped[Optional[str]] = mapped_column(Text)

    queue: Mapped[Optional["Queue"]] = relationship(back_populates="cleanup_tasks")
    printer: Mapped["Printer"] = relationship(back_populates="cleanup_tasks")


class FilamentSpool(Base):
    __tablename__ = "FilamentSpools"

    filament_spool_id: Mapped[int] = mapped_column(primary_key=True)
    filament_type_id: Mapped[int] = mapped_column(ForeignKey("FilamentTypes.filament_type_id"), nullable=False)
    filament_color_id: Mapped[int] = mapped_column(ForeignKey("FilamentColors.filament_color_id"), nullable=False)
    filament_grams : Mapped[int] = mapped_column(Integer, nullable=False)
    status : Mapped[str] = mapped_column(String, nullable=False)
    estimated_filament_depletion_time : Mapped[datetime] = mapped_column(DateTime, nullable=True)
    plugin_actif : Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("0"))
    octoprint_id: Mapped[int] = mapped_column(ForeignKey("OctoprintAPIs.octoprint_id"), nullable=False)
    
    filament_type: Mapped["FilamentType"] = relationship()
    filament_color: Mapped["FilamentColor"] = relationship()
    octoprint: Mapped["OctoPrintAPI"] = relationship(back_populates="spool", uselist=False, passive_deletes=True)

class FilamentColor(Base):
    __tablename__ = "FilamentColors"

    filament_color_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)


class FilamentType(Base):
    __tablename__ = "FilamentTypes"

    filament_type_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    extruder_temperature: Mapped[int] = mapped_column(Integer, nullable=False)
    bed_temperature: Mapped[int] = mapped_column(Integer, nullable=False)
    




class SeverityLevels(StrEnum):
    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    WARNING = "warning"
    INFO = "info"

class Errors(Base):
    __tablename__ = "Errors"
    __table_args__ = (
        UniqueConstraint("error_id", name="uq_error_id"),
    )
    error_id: Mapped[int] = mapped_column(primary_key=True)
    datetime: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"), nullable=False)
    error_type: Mapped[Text] = mapped_column(String(20), nullable=False)
    severity: Mapped[SeverityLevels] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[Text] = mapped_column(Text, nullable=False)


class ErrorLog(Base):
    __tablename__ = "ErrorLogs"
    log_id: Mapped[int] = mapped_column(primary_key=True)
    datetime: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"), nullable=False)
    category: Mapped[str] = mapped_column(String(10), nullable=False)  # "API" or "DB"
    trace_id: Mapped[Optional[str]] = mapped_column(String(64))
    source: Mapped[Optional[str]] = mapped_column(String(120))
    message: Mapped[Text] = mapped_column(Text, nullable=False)
    details_json: Mapped[Optional[Text]] = mapped_column(Text)
    
class File(Base):
    __tablename__ = "Files"

    file_id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String, nullable=False)
    path: Mapped[str] = mapped_column(String, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, server_default=text("CURRENT_TIMESTAMP"), nullable=False)
class Job(Base):
    __tablename__ = "Jobs"

    job_id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[Optional[int]] = mapped_column(ForeignKey("Files.file_id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("Users.user_id", ondelete="CASCADE"), nullable=False)
    filament_type_id: Mapped[Optional[int]] = mapped_column(ForeignKey("FilamentTypes.filament_type_id"))
    filament_color_id: Mapped[Optional[int]] = mapped_column(ForeignKey("FilamentColors.filament_color_id"))
    filament_grams: Mapped[Optional[float]] = mapped_column(Float, nullable= False)
    status: Mapped[Optional[str]] = mapped_column(String, nullable= False)
    dimension_x_mm: Mapped[Optional[int]] = mapped_column(Integer, nullable= False)
    dimension_y_mm: Mapped[Optional[int]] = mapped_column(Integer, nullable= False)
    dimension_z_mm: Mapped[Optional[int]] = mapped_column(Integer, nullable= False)
    estimated_print_time_s: Mapped[Optional[int]] = mapped_column(Integer, nullable= False)
    slicer_profile_id: Mapped[Optional[int]] = mapped_column(Integer)
    job_accepted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("0"))
    job_accepted_expires: Mapped[Optional[datetime]] = mapped_column(DateTime)
    stock_position: Mapped[Optional[str]] = mapped_column(String, nullable= True)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    job_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    submitted_job_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    deadline_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    requested_deadline_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    failed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    file: Mapped[Optional["File"]] = relationship()
    user: Mapped["User"] = relationship(back_populates="jobs")
    queue: Mapped[Optional["Queue"]] = relationship(back_populates="job", uselist=False, cascade="all, delete-orphan")
    # Back-reference to the Printer that is currently assigned this job (one-to-one)
    #printer: Mapped[Optional["Printer"]] = relationship(back_populates="job", uselist=False)



class LocalAPI(Base):
    __tablename__ = "LocalAPIs"
    __table_args__ = (
        UniqueConstraint("ip", name="uq_localapi_ip"),  # Constraint 1
    )

    localapi_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    ip: Mapped[str] = mapped_column(String, nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[Optional[str]] = mapped_column(String,nullable= False)
    last_activity: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= True)

    raspberries: Mapped[List["Raspberry"]] = relationship(
        back_populates="localapi",
        passive_deletes=True,
    )
    arms: Mapped[List["Arm"]] = relationship(
        back_populates="localapi",
        passive_deletes=True,
    )

class Raspberry(Base):
    __tablename__ = "Raspberrys"
    __table_args__ = (
        UniqueConstraint("localapi_id", "ip", name="uq_raspberry_localapi_ip"),     # Constraint 2
        UniqueConstraint("localapi_id", "name", name="uq_raspberry_localapi_name"), # Name unique per LocalAPI
    )

    raspberry_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    ip: Mapped[str] = mapped_column(String, nullable=False)
    localapi_id: Mapped[int] = mapped_column(ForeignKey("LocalAPIs.localapi_id", ondelete="CASCADE"), nullable=False)
    status: Mapped[Optional[str]] = mapped_column(String, nullable= False)
    last_activity: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= True)

    localapi: Mapped["LocalAPI"] = relationship(back_populates="raspberries")
    octoprints: Mapped[List["OctoPrintAPI"]] = relationship(back_populates="raspberry", cascade="all, delete-orphan", passive_deletes=True)


class OctoPrintAPI(Base):
    __tablename__ = "OctoprintAPIs"
    __table_args__ = (
        UniqueConstraint("raspberry_id", "ip", "port", name="uq_octoprint_raspberry_ip_port"),  # Constraint 3
        UniqueConstraint("raspberry_id", "name", name="uq_octoprint_raspberry_name"),           # Name unique per Raspberry
    )

    octoprint_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    ip: Mapped[str] = mapped_column(String, nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    api_key: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[Optional[str]] = mapped_column(String)
    last_activity: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= True)
    raspberry_id: Mapped[int] = mapped_column(ForeignKey("Raspberrys.raspberry_id", ondelete="CASCADE"), nullable=False)
    errors: Mapped[Optional[str]] = mapped_column(Text, nullable= True)

    raspberry: Mapped["Raspberry"] = relationship(back_populates="octoprints")
    printer: Mapped["Printer"] = relationship(
        back_populates="octoprint",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    spool: Mapped["FilamentSpool"] = relationship(
        back_populates="octoprint",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )



class PrinterModel(Base):
    __tablename__ = "PrinterModels"

    printer_model_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    max_x_mm: Mapped[Optional[int]] = mapped_column(Integer, nullable= False)
    max_y_mm: Mapped[Optional[int]] = mapped_column(Integer, nullable= False)
    max_z_mm: Mapped[Optional[int]] = mapped_column(Integer, nullable= False)
    max_bed_temperature: Mapped[Optional[float]] = mapped_column(Float, nullable= False)
    max_extruder_temperature: Mapped[Optional[float]] = mapped_column(Float, nullable= False)


class Printer(Base):
    __tablename__ = "Printers"
    __table_args__ = (
        UniqueConstraint("octoprint_id", "serial_port", name="uq_printer_octoprint_serial"),  # Constraint 4
        UniqueConstraint("octoprint_id", "name", name="uq_printer_octoprint_name"),           # Name unique per OctoPrint (hence per LocalAPI)
    )

    printer_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    serial_port: Mapped[str] = mapped_column(String, nullable=False)
    baudrate: Mapped[Optional[int]] = mapped_column(Integer)
    status: Mapped[PrinterStatus] = mapped_column(String(20), nullable=False, server_default=text("'offline'"))
    queue_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("1"))
    octoprint_id: Mapped[int] = mapped_column(ForeignKey("OctoprintAPIs.octoprint_id", ondelete="CASCADE"), unique=True, nullable=False)
    printer_model_id: Mapped[Optional[int]] = mapped_column(ForeignKey("PrinterModels.printer_model_id"))
    bed_temperature_c: Mapped[Optional[float]] = mapped_column(Float, nullable= True)
    extruder_temperature_c: Mapped[Optional[float]] = mapped_column(Float, nullable= True)
    last_activity: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= True)
    position: Mapped[Optional[str]] = mapped_column(String, nullable= False)  # physical position for arm (e.g. "A1")
    end_queue: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= True)
    requires_cleanup: Mapped[bool] = mapped_column(Boolean, nullable=False)
    blocked_reason: Mapped[Optional[str]] = mapped_column(String, nullable= True)
    # Relationships
    
    # One-to-one: current active queue entry (via queue_id foreign key)

    # One-to-many: all queue entries for this printer (via printer_id in Queue table)
    octoprint: Mapped["OctoPrintAPI"] = relationship(back_populates="printer")
    model: Mapped[Optional["PrinterModel"]] = relationship()
    #queues: Mapped[List["Queue"]] = relationship(back_populates="printer", cascade="all, delete-orphan")
    queues = relationship(
        "Queue",
        back_populates="printer",
        cascade="all, delete-orphan",
    )
    cleanup_tasks: Mapped[List["CleanupTask"]] = relationship(back_populates="printer", cascade="all, delete-orphan")
    
    current_queue_entry: Mapped[Optional["Queue"]] = relationship(
        "Queue",
        # Define the filtering condition using primaryjoin
        primaryjoin="and_("
                    "Printer.printer_id == Queue.printer_id, "
                    "or_(Queue.status == 'printing', Queue.status == 'cleaning')"
                    ")",
        viewonly=True,    # Important: Read-only relationship
        uselist=False,    # <<< THIS IS THE KEY CHANGE for one-to-one access
    )
    
    # You can clean up your @property now to use the new relationship if desired:
    @property
    def current_queue_prop(self) -> "Queue | None":
        # Access the eagerly loaded relationship object directly
        return self.current_queue_entry




class User(Base):
    __tablename__ = "Users"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[Optional[str]] = mapped_column(String, nullable=False, server_default=text("'user'"))
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("0"))
    verification_code: Mapped[Optional[str]] = mapped_column(String)
    verification_code_expires: Mapped[Optional[datetime]] = mapped_column(DateTime)


    jobs: Mapped[List["Job"]] = relationship(back_populates="user", cascade="all, delete-orphan")




class Queue(Base):
    __tablename__ = "Queues"
    __table_args__ = (
        UniqueConstraint("printer_id", "position", name="uq_queue_printer_position"),
        UniqueConstraint("job_id", name="uq_queue_job_id"),  # One-to-one: each job_id can only have one queue_id
    )

    queue_id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("Jobs.job_id", ondelete="CASCADE"), nullable=False, unique=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("Printers.printer_id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=True)
    status: Mapped[Optional[str]] = mapped_column(String, nullable= False)
    blocked_reason: Mapped[Optional[str]] = mapped_column(String, nullable= True)
    estimated_start: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= False)
    estimated_finish: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= False)
    real_start: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= True)
    real_finish: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable= True)
    real_print_time_s: Mapped[Optional[int]] = mapped_column(Integer, nullable= True)
    percentage_done: Mapped[float] = mapped_column(Float, nullable= False)
    print_time_left: Mapped[Optional[int]] = mapped_column(Integer, nullable= True)
    print_time: Mapped[Optional[int]] = mapped_column(Integer, nullable= True)


    
    # Back-reference to the Job that is currently assigned this queue (one-to-one)
    job: Mapped["Job"] = relationship(back_populates="queue", uselist=False)
    printer: Mapped["Printer"] = relationship(back_populates="queues")
    cleanup_tasks: Mapped[List["CleanupTask"]] = relationship(back_populates="queue")




