from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.dependencies import get_current_user
from app.db.models import User
from app.integrations.library.borrowing import BorrowingPort, get_borrowing_adapter
from app.schemas.borrowing import BorrowingOverview
from app.schemas.common import ApiResponse, success_response

router = APIRouter(prefix="/api/v1/borrowing", tags=["borrowing"])


@router.get("", response_model=ApiResponse[BorrowingOverview])
def get_borrowing(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    adapter: Annotated[BorrowingPort, Depends(get_borrowing_adapter)],
) -> dict:
    return success_response(request.state.request_id, adapter.get_for_user(current_user.id))
