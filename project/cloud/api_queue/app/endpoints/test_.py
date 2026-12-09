
# app/routers/home.py
from fastapi import APIRouter, Request, Depends, HTTPException
from fastapi.responses import HTMLResponse 
from common.backend_common.tables import User
from config import get_httpx_client, UPLOAD_DIR, get_async_session, PROFILES_PATH
from common.backend_common.api_error_handler_v2 import api_get
import prusa_slicer.prusa_slicer as slicer

from sqlalchemy.ext.asyncio import AsyncSession
import shutil
# DB 
from sqlalchemy import select

PRUSASLICER_BIN = shutil.which("prusa-slicer") or "/usr/local/bin/prusa-slicer"

router = APIRouter(prefix="/test")

# Normal basic home endpoint
@router.get("/")
# UNUSED in production: Test/dev endpoints (home, send_request, get_data, add_user, save_file, slice_stl).
def home(request: Request):
    #user = request.session.get("user")
    return {"message": "Hello from queue"}

# Endpoints to send api request
@router.get("/send_request")
async def send_request(request: Request):
    client = await get_httpx_client()
    endpoint = "http://frontend:8000/test/get_data"
    result = await api_get(client, endpoint, return_error_response=True)
    if result and result.get("ok"):
        return result["data"]
    return {"queue_status": "All systems operational"}

@router.get("/get_data")
#async def get_data(request: Request, session: AsyncSession = Depends(get_async_session)):
async def get_data(request: Request,session: AsyncSession = Depends(get_async_session)):
    
    # Logic to handle posted data
    stmt = select(User)          # keep results deterministic
    result = await session.execute(stmt)
    users = result.scalars().all()  
    # print email of all users
    for user in users:
        pass

    return users


@router.get("/add_user")
#async def get_data(request: Request, session: AsyncSession = Depends(get_async_session)):
async def add_user(request: Request, session: AsyncSession = Depends(get_async_session)):   # temp remove db dependency
    new_user = User(user_email="test123@vub.be",
                    user_hashed_password="hashedpassword",
                    user_type = "user")
    # create new user
    session.add(new_user)
    await session.commit()
    await session.refresh(new_user)
    return new_user

@router.get("/save_file")  # Use POST for a write action
async def save_file(request: Request):
    try:
        # Ensure the directory exists
        #UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

        new_file_path = UPLOAD_DIR / "example.txt"
        # Write the file
        with open(new_file_path, "w", encoding="utf-8") as f:
            f.write("This is an example file.")

        return {"message": f"File saved at {new_file_path}"}
    except PermissionError as e:
        # Surface a clear 500 with context
        raise HTTPException(status_code=500, detail=f"Permission error for {UPLOAD_DIR}: {e}")
    
@router.get("/slice_stl")
async def slice_stl(request: Request):

    file_path = UPLOAD_DIR / "SOLO_Finger_Pen_std_size_pt-A_Metric/SOLO_Finger_Pen_std_size_pt-A_Metric.stl"
    gcode_output = UPLOAD_DIR / "SOLO_Finger_Pen_std_size_pt-A_Metric/SOLO_Finger_Pen_std_size_pt-A_Metric.gcode"
    PROFILE_PATH = PROFILES_PATH / "prusa_mini.ini"

    # 1. Get dimension of objects
    width, depth, height = slicer.get_stl_dimensions(file_path)

    # 2. Slice STL file to GCODE
    success = slice_stl_to_gcode(file_path,gcode_output,PROFILE_PATH)
    # 3. Get metadata out of Gcode: 
    if success:
        metadata = slicer.extract_gcode_metadata(gcode_output)
    #gcode = slice_stl_to_gcode("/uploads/part.stl", profile_ini="/profiles/mk4_pla.ini")

    return {"message": "Slicing STL file..."}

import subprocess
from pathlib import Path
from fastapi import HTTPException
import os

def slice_stl_to_gcode(
    stl_path: str | Path,
    out_path: str | Path | None = None,
    profile_ini: str | Path | None = None,
    overrides: list[str] | None = None,
) -> Path:
    """
    Slice an STL into G-code using PrusaSlicer CLI.

    Args:
        stl_path: Input .stl file path.
        out_path: Output .gcode path (optional)
        profile_ini: Optional PrusaSlicer .ini config to --load.
        overrides: Optional list of extra CLI args, e.g. ["--layer-height","0.2","--fill-density","15%"].

    Returns:
        Path to the generated .gcode. Raises RuntimeError on failure.
    """

    
    #1. Verify is stl file exists
    stl = Path(stl_path)
    if not stl.exists():
        raise FileNotFoundError(f"Input not found: {stl}")
    
    #2. Verify prusa-slicer binary exists
    if not PRUSASLICER_BIN or not Path(PRUSASLICER_BIN).exists():
        raise FileNotFoundError("prusa-slicer binary not found on PATH (/usr/local/bin/prusa-slicer)")
    
    #3. Verify output gcode path
    out = Path(out_path) if out_path else stl.with_suffix(".gcode")
    out.parent.mkdir(parents=True, exist_ok=True)
    
    #4. Build command line

    def run_slicer(config_path):
        cmd = [PRUSASLICER_BIN, # Position of the prusa-slicer binary
           "--export-gcode", # Command to slice to gcode
           "-o", 
           str(out)] # Output path
        if config_path:
            cmd += ["--load", str(config_path)]
        if overrides:
            cmd += overrides
        cmd.append(str(stl))
    
        return subprocess.run(cmd, capture_output=True, text=True)
    result = run_slicer(profile_ini)
    if result.returncode == 0:

        if "Detected print stability issues" in result.stdout or "Consider enabling supports" in result.stdout:

            # Create a modified config file path
            supported_profile_path = profile_ini.with_name(profile_ini.stem + "_with_supports.ini")            
            shutil.copy(profile_ini, supported_profile_path)

            # Modify support settings in the copied config
            with open(supported_profile_path, 'r') as file:
                lines = file.readlines()

            # Remove existing support_material lines
            lines = [line for line in lines if not line.strip().startswith("support_material")]

            # Append support enabled
            lines.append("support_material=1\n")

            with open(supported_profile_path, 'w') as file:
                file.writelines(lines)

            # Re-run PrusaSlicer with supports
            result_with_supports = run_slicer(supported_profile_path)

            # Clean up the temporary config file
            os.remove(supported_profile_path)

            if result_with_supports.returncode == 0:
                return True
            else:
                return False
        else:
            return True
    else:
        return False
