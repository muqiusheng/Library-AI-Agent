from datetime import datetime, timedelta, timezone
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.session import get_db
from app.schemas.borrowing import BorrowingOverview, BorrowResult
from app.services.borrowing_service import BorrowingService


class BorrowingPort(Protocol):
    def get_for_user(self, user_id: UUID) -> BorrowingOverview: ...

    def borrow(self, user_id: UUID, holding_id: UUID) -> BorrowResult: ...

    def renew(self, user_id: UUID, loan_id: UUID) -> BorrowResult: ...


class UnconnectedBorrowingAdapter:
    """The local catalog has no reader circulation data; never fabricate loans."""

    def get_for_user(self, user_id: UUID) -> BorrowingOverview:
        return BorrowingOverview(
            connection_status="not_connected",
            as_of=datetime.now(timezone(timedelta(hours=8))).date(),
        )

    def borrow(self, user_id: UUID, holding_id: UUID) -> BorrowResult:
        raise AppError(status_code=503, code="BORROWING_NOT_CONNECTED", message="借阅服务尚未接入")

    def renew(self, user_id: UUID, loan_id: UUID) -> BorrowResult:
        raise AppError(status_code=503, code="BORROWING_NOT_CONNECTED", message="借阅服务尚未接入")


class LocalBorrowingAdapter:
    """Local registration and queries; never claims a connection to the school."""

    def __init__(self, session: Session):
        self.service = BorrowingService(session)

    def get_for_user(self, user_id: UUID) -> BorrowingOverview:
        return self.service.overview(user_id)

    def borrow(self, user_id: UUID, holding_id: UUID) -> BorrowResult:
        return self.service.borrow_holding(user_id, holding_id)

    def renew(self, user_id: UUID, loan_id: UUID) -> BorrowResult:
        return self.service.renew_for_user(user_id, loan_id)


def get_borrowing_adapter(session: Annotated[Session, Depends(get_db)]) -> BorrowingPort:
    # Replace this factory with the verified school adapter when its API is available.
    # The API and student pages depend only on BorrowingPort, not on a vendor SDK.
    return LocalBorrowingAdapter(session)
