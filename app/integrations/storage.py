from pathlib import Path
from time import monotonic
from urllib.parse import quote

import httpx

from app.core.config import get_settings
from app.core.errors import AppError


def enabled() -> bool:
    return bool(get_settings().supabase_storage_url)


def _request(
    method: str, path: str, content: bytes | None = None, mime: str = "", timeout: float = 30
) -> httpx.Response:
    settings = get_settings()
    if not settings.supabase_storage_key:
        raise RuntimeError("Missing Storage configuration")
    url = settings.supabase_storage_url.rstrip("/") + "/storage/v1/" + path
    headers = {"apikey": settings.supabase_storage_key.get_secret_value()}
    if mime:
        headers.update({"Content-Type": mime, "x-upsert": "true"})
    try:
        result = httpx.request(method, url, content=content, headers=headers, timeout=timeout)
        if result.status_code == 413:
            raise AppError(status_code=413, code="FILE_SIZE_INVALID", message="文件超过存储限制")
        if method == "GET" and result.status_code in {400, 404}:
            if result.status_code == 404 or str(result.json().get("statusCode")) == "404":
                raise FileNotFoundError(path)
        result.raise_for_status()
        return result
    except (httpx.HTTPError, ValueError) as exc:
        raise AppError(
            status_code=503, code="STORAGE_UNAVAILABLE", message="文件存储暂时不可用"
        ) from exc


def _object_path(key: str) -> str:
    if "\\" in key or any(part in {"", ".", ".."} for part in key.split("/")):
        raise ValueError("Invalid object key")
    return quote(get_settings().supabase_storage_bucket, safe="") + "/" + quote(key)


def upload(key: str, content: bytes, mime: str) -> None:
    _request("POST", "object/" + _object_path(key), content, mime)


def download(key: str) -> bytes:
    return _request("GET", "object/authenticated/" + _object_path(key)).content


_verified_until = 0.0


def check_bucket() -> None:
    global _verified_until
    if not enabled() or monotonic() < _verified_until:
        return
    bucket = get_settings().supabase_storage_bucket
    result = _request("GET", "bucket/" + quote(bucket, safe=""), timeout=2).json()
    if result.get("id") != bucket or result.get("public") is not False:
        raise RuntimeError("Private Storage bucket required")
    _verified_until = monotonic() + 60


def save_import(path: Path, content: bytes) -> None:
    if enabled():
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        upload(path.name, content, mime)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
