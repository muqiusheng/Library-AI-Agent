from datetime import datetime, timedelta, timezone
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.borrowing import BorrowingOverview
from app.services.borrowing_service import BorrowingService


class BorrowingPort(Protocol):
    def get_for_user(self, user_id: UUID) -> BorrowingOverview: ...


class UnconnectedBorrowingAdapter:
    """The local catalog has no reader circulation data; never fabricate loans."""

    def get_for_user(self, user_id: UUID) -> BorrowingOverview:
        return BorrowingOverview(
            connection_status="not_connected",
            as_of=datetime.now(timezone(timedelta(hours=8))).date(),
        )


class LocalBorrowingAdapter:
    """Persisted administrator records; never claims a connection to the school."""

    def __init__(self, session: Session):
        self.service = BorrowingService(session)

    def get_for_user(self, user_id: UUID) -> BorrowingOverview:
        return self.service.overview(user_id)


def get_borrowing_adapter(session: Annotated[Session, Depends(get_db)]) -> BorrowingPort:
    # Replace this factory with the verified school adapter when its API is available.
    # The API and student pages depend only on BorrowingPort, not on a vendor SDK.
    return LocalBorrowingAdapter(session)
