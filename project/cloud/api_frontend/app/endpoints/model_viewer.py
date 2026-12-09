from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.status import HTTP_303_SEE_OTHER
from common.backend_common.api_error_handler_v2 import _trace_id
from urllib.parse import urlencode

templates = Jinja2Templates(directory="templates")
router = APIRouter()


@router.get("/viewer", response_class=HTMLResponse)
async def model_viewer(request: Request):
    """
    Client-side STL/G-code viewer.
    """
    try:
        user = request.session.get("user")
        if not user:
            return RedirectResponse(url="/", status_code=HTTP_303_SEE_OTHER)
    except Exception as exc:
        params = urlencode({
            "message": str(exc),
            "code": 500,
            "trace_id": _trace_id(request) or "",
        })
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)

    return templates.TemplateResponse("file_viewer.html", {
        "request": request,
        "user": user,
    })
