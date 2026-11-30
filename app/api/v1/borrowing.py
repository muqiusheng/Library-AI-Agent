from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from app.api.dependencies import get_current_user
from app.core.errors import AppError
from app.db.models import User, UserRole
from app.integrations.library.borrowing import BorrowingPort, get_borrowing_adapter
from app.schemas.borrowing import BorrowingOverview, BorrowRequest, BorrowResult
from app.schemas.common import ApiResponse, success_response

router = APIRouter(prefix="/api/v1/borrowing", tags=["borrowing"])


@router.get("", response_model=ApiResponse[BorrowingOverview])
def get_borrowing(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    adapter: Annotated[BorrowingPort, Depends(get_borrowing_adapter)],
) -> dict:
    return success_response(request.state.request_id, adapter.get_for_user(current_user.id))


@router.post("", response_model=ApiResponse[BorrowResult], status_code=201)
def borrow(
    payload: BorrowRequest,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    adapter: Annotated[BorrowingPort, Depends(get_borrowing_adapter)],
) -> dict:
    if current_user.role != UserRole.STUDENT:
        raise AppError(status_code=403, code="STUDENT_REQUIRED", message="请使用学生账号借阅")
    return success_response(
        request.state.request_id, adapter.borrow(current_user.id, payload.holding_id)
    )


@router.post("/{loan_id}/renew", response_model=ApiResponse[BorrowResult])
def renew(
    loan_id: UUID,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    adapter: Annotated[BorrowingPort, Depends(get_borrowing_adapter)],
) -> dict:
    if current_user.role != UserRole.STUDENT:
        raise AppError(status_code=403, code="STUDENT_REQUIRED", message="请使用学生账号续借")
    return success_response(request.state.request_id, adapter.renew(current_user.id, loan_id))
