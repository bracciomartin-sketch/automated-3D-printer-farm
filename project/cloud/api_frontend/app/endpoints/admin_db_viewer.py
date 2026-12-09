from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from config import UPLOAD_DIR, get_async_session

templates = Jinja2Templates(directory="templates")
router = APIRouter(prefix="/admin/tools/db-viewer")


async def _get_table_names(session: AsyncSession) -> list[str]:
    query = text(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name NOT LIKE 'sqlite_%'
        ORDER BY name;
        """
    )
    result = await session.execute(query)
    return [row[0] for row in result.fetchall()]


async def _get_table_data(session: AsyncSession, table_name: str) -> tuple[list[str], list[dict]]:
    columns_result = await session.execute(text(f'PRAGMA table_info("{table_name}")'))
    columns = [row[1] for row in columns_result.fetchall()]

    data_result = await session.execute(text(f'SELECT * FROM "{table_name}"'))
    rows = [dict(row) for row in data_result.mappings().all()]
    return columns, rows


def _get_upload_files(upload_dir: Path) -> list[dict]:
    if not upload_dir.exists():
        return []

    files: list[dict] = []
    for path in sorted(upload_dir.rglob("*")):
        if not path.is_file():
            continue

        stat = path.stat()
        files.append(
            {
                "name": path.name,
                "relative_path": str(path.relative_to(upload_dir)),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime).isoformat(sep=" ", timespec="seconds"),
            }
        )

    return files


@router.get("")
async def tools_db_viewer(
    request: Request,
    source: str = "database",
    table: str | None = None,
    session: AsyncSession = Depends(get_async_session),
):
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})

    table_names = await _get_table_names(session)
    selected_table = None
    columns: list[str] = []
    rows: list[dict] = []
    error_message = None

    selected_source = "uploads" if source == "uploads" else "database"

    if selected_source == "uploads":
        selected_table = "uploads"
        columns = ["name", "relative_path", "size_bytes", "modified_at"]
        try:
            rows = _get_upload_files(UPLOAD_DIR)
        except OSError as exc:
            error_message = f"Could not read upload folder: {exc}"
            rows = []
    elif table:
        if table not in table_names:
            error_message = "Selected table does not exist."
        else:
            selected_table = table
            columns, rows = await _get_table_data(session, selected_table)

    return templates.TemplateResponse(
        "tools_db_viewer.html",
        {
            "request": request,
            "user": user,
            "selected_source": selected_source,
            "table_names": table_names,
            "selected_table": selected_table,
            "columns": columns,
            "rows": rows,
            "error_message": error_message,
        },
    )
