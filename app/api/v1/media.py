import re
from pathlib import Path

from fastapi import APIRouter, Response
from fastapi.responses import FileResponse

from app.core.config import get_settings
from app.core.errors import AppError
from app.integrations import storage

router = APIRouter(prefix="/api/v1/media", tags=["media"])

_SAFE_FILENAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_ALLOWED_MEDIA_TYPES: dict[str, str] = {
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}
_COVER_RESPONSE_HEADERS: dict[str, str] = {
    "Cache-Control": "public, max-age=2592000, immutable",
    "X-Content-Type-Options": "nosniff",
}


def _cover_not_found() -> AppError:
    return AppError(status_code=404, code="COVER_NOT_FOUND", message="封面图片不存在")


@router.get("/covers/{filename}")
def get_cover_image(filename: str) -> Response:
    """按已校验的文件名读取封面。"""
    if ".." in filename or not _SAFE_FILENAME_RE.fullmatch(filename):
        raise _cover_not_found()

    suffix = Path(filename).suffix.lower()
    media_type = _ALLOWED_MEDIA_TYPES.get(suffix)
    if media_type is None:
        raise _cover_not_found()

    if storage.enabled():
        try:
            content = storage.download(f"covers/{filename}")
        except FileNotFoundError as exc:
            raise _cover_not_found() from exc
        return Response(content, media_type=media_type, headers=_COVER_RESPONSE_HEADERS)

    base_dir = Path(get_settings().book_cover_directory).resolve()
    target = (base_dir / filename).resolve()
    if not target.is_relative_to(base_dir) or not target.is_file():
        raise _cover_not_found()

    return FileResponse(
        path=target,
        media_type=media_type,
        headers=_COVER_RESPONSE_HEADERS,
    )
