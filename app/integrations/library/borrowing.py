from datetime import datetime, timedelta, timezone
from typing import Protocol
from uuid import UUID

from app.schemas.borrowing import BorrowingOverview


class BorrowingPort(Protocol):
    def get_for_user(self, user_id: UUID) -> BorrowingOverview: ...


class UnconnectedBorrowingAdapter:
    """The local catalog has no reader circulation data; never fabricate loans."""

    def get_for_user(self, user_id: UUID) -> BorrowingOverview:
        return BorrowingOverview(
            connection_status="not_connected",
            as_of=datetime.now(timezone(timedelta(hours=8))).date(),
        )


def get_borrowing_adapter() -> BorrowingPort:
    return UnconnectedBorrowingAdapter()
