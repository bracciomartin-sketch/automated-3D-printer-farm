from __future__ import annotations

import asyncio

# Flow logging
_B, _G, _C, _M, _R = "\033[34m", "\033[32m", "\033[36m", "\033[35m", "\033[0m"

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel
from fastapi.responses import JSONResponse
from utils.flow_log import flow, ok, err
import config
from utils.localapi_functions import send_complete_cleanup, send_error_cleanup
router = APIRouter(prefix="/control", tags=["control"])

class ClearPrinterBody(BaseModel):
    
    printer_position: str
    cleanup_id: int
    
@router.post("/clear_printer")  
async def clear_printer(request: Request, body: ClearPrinterBody):
    flow("CLEAR PRINTER", f" Cleanup ID: {body.cleanup_id} | Printer Position: {body.printer_position}")
    
    # 1. Change current Cleanup Job ID and Arm Status
    config.CURRENT_CLEANUP_JOB_ID = body.cleanup_id
    config.ARM_STATUS = "busy"
    
    # 2. ROBOT ARM IS SUPPOSED TO CLEAR THE PRINTER NOW
    # The success or error of the cleanup is simulated by user input.
    # s = success, e = error
    # e: 0 = error happened. Object broke during cleanup, but system can continue
    # e: 1 = error happened and current printer is blocked
    # e: 2 = error happened and robot arm is blocked.
    async def _do_cleanup_after_delay():
        loop = asyncio.get_event_loop()
        # Elapsed time counter (runs in parallel with input)
        async def _elapsed_counter():
            count = 0
            try:
                while True:
                    await asyncio.sleep(1)
                    count += 1
                    # \033[2A = move up 2 lines, \r = start of line, \033[K = clear, \033[2B = move down 2
                    print(f"\033[2A\r\033[K{count}s elapsed\033[2B", end="", flush=True)
                    
            except asyncio.CancelledError:
                print("\033[2A\r\033[K \033[2B", end="", flush=True)

        print("0s elapsed")  # Initial line for counter to update
        print("Enter result (s=success, e=error):")
        counter_task = asyncio.create_task(_elapsed_counter())
        try:
            choice = await loop.run_in_executor(None, lambda: input().strip().lower())
        finally:
            counter_task.cancel()
            try:
                await counter_task
            except asyncio.CancelledError:
                pass

        try:
            if choice == "e":
                error_code = None
                while error_code not in (0, 1, 2):
                    err_input = await loop.run_in_executor(None, lambda: input("Enter error code (0, 1 or 2): ").strip())
                    try:
                        error_code = int(err_input)
                        if error_code not in (0, 1, 2):
                            print("Invalid. Choose 0, 1 or 2.")
                    except ValueError:
                        print("Invalid. Choose 0, 1 or 2.")

                if error_code == 0:
                    error_message = "An error happened. Object broke during cleanup, but system can continue"
                    await send_error_cleanup(body.cleanup_id, error_code, error_message)
                elif error_code == 1:
                    error_message = "An error happened and current printer is blocked"
                    await send_error_cleanup(body.cleanup_id, error_code, error_message)
                else:
                    error_message = "An error happened and robot arm is blocked"
                    await send_error_cleanup(body.cleanup_id, error_code, error_message)
            else:
                await send_complete_cleanup(body.cleanup_id, body.printer_position)
        except Exception as exc:
            print(f"{_B}[FLOW]{_R} {_M}[Arm API]{_R} cleanup callback failed | cleanup_id={body.cleanup_id} error={exc}")

    asyncio.create_task(_do_cleanup_after_delay())
    return JSONResponse(content={"status": "success"}, status_code=200)

@router.get("/status")    
async def ping(request: Request):
    #flow("ARM API", "Status requested")
   
    return {"status": config.ARM_STATUS, "cleanup_job": {"cleanup_id": config.CURRENT_CLEANUP_JOB_ID}}