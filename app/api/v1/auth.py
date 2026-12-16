import mimetypes
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import create_access_token
from app.db.models import User
from app.db.session import get_db
from app.integrations import storage
from app.schemas.auth import (
    LoginRequest,
    LogoutResponse,
    RegisterRequest,
    TokenResponse,
    UserSummary,
    UserUpdateRequest,
)
from app.schemas.common import ApiResponse, success_response
from app.services.auth_service import AuthService

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=ApiResponse[UserSummary],
    status_code=status.HTTP_201_CREATED,
)
def register(
    payload: RegisterRequest,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict:
    user = AuthService(session).register(payload)
    return success_response(request.state.request_id, UserSummary.model_validate(user))


@router.post("/login", response_model=ApiResponse[TokenResponse])
def login(
    payload: LoginRequest,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict:
    user = AuthService(session).authenticate(
        payload.student_no, payload.password.get_secret_value()
    )
    token, expires_in = create_access_token(user_id=user.id, role=user.role.value)
    data = TokenResponse(
        access_token=token,
        expires_in=expires_in,
        user=UserSummary.model_validate(user),
    )
    return success_response(request.state.request_id, data)


@router.get("/me", response_model=ApiResponse[UserSummary])
def me(
    request: Request, current_user: Annotated[User, Depends(get_current_user)]
) -> dict:
    return success_response(request.state.request_id, UserSummary.model_validate(current_user))


@router.put("/me", response_model=ApiResponse[UserSummary])
def update_me(
    payload: UserUpdateRequest,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> dict:
    if payload.display_name is not None:
        current_user.display_name = payload.display_name
    session.commit()
    session.refresh(current_user)
    return success_response(request.state.request_id, UserSummary.model_validate(current_user))


@router.post("/me/avatar", response_model=ApiResponse[UserSummary])
def upload_avatar(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
    file: UploadFile,
) -> dict:
    settings = get_settings()
    ext = Path(file.filename or "").suffix.lower()
    filename = f"{uuid4()}{ext}"
    content = file.file.read(settings.import_max_bytes + 1)
    if not content or len(content) > settings.import_max_bytes:
        raise AppError(status_code=413, code="FILE_SIZE_INVALID", message="文件为空或过大")
    if settings.supabase_storage_url:
        storage.upload(f"avatars/{filename}", content, _avatar_type(filename))
    else:
        upload_dir = settings.import_upload_directory / "avatars"
        upload_dir.mkdir(parents=True, exist_ok=True)
        (upload_dir / filename).write_bytes(content)
    current_user.avatar_url = f"/api/v1/auth/avatars/{filename}"
    session.commit()
    session.refresh(current_user)
    return success_response(request.state.request_id, UserSummary.model_validate(current_user))


def _avatar_type(filename: str) -> str:
    mime = mimetypes.guess_type(filename)[0]
    if mime in {"image/jpeg", "image/png", "image/gif", "image/webp", "image/avif"}:
        return mime
    return "application/octet-stream"


@router.get("/avatars/{filename}")
def get_avatar(filename: str):
    settings = get_settings()
    if filename not in {".", ".."} and Path(filename).name == filename and "\\" not in filename:
        headers = {"X-Content-Type-Options": "nosniff"}
        mime = _avatar_type(filename)
        if settings.supabase_storage_url:
            try:
                content = storage.download(f"avatars/{filename}")
                return Response(content, media_type=mime, headers=headers)
            except FileNotFoundError:
                pass
        else:
            file_path = settings.import_upload_directory / "avatars" / filename
            if file_path.is_file():
                return FileResponse(file_path, media_type=mime, headers=headers)
    return JSONResponse(status_code=404, content={"detail": "Avatar not found"})


@router.post("/logout", response_model=ApiResponse[LogoutResponse])
def logout(request: Request, _: Annotated[User, Depends(get_current_user)]) -> dict:
    return success_response(request.state.request_id, LogoutResponse())
