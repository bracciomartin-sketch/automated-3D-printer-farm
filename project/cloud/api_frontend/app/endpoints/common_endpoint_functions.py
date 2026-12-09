from fastapi import Request
from config import templates


def _redirect_to_home(request: Request, user: dict):
    return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)
