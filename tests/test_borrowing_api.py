from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.dependencies import get_current_user
from app.db.models import User
from app.integrations.library.borrowing import UnconnectedBorrowingAdapter, get_borrowing_adapter
from app.main import create_app
from app.schemas.borrowing import BorrowingOverview, BorrowingRecord


def test_borrowing_requires_authentication() -> None:
    response = TestClient(create_app()).get("/api/v1/borrowing")
    assert response.status_code == 401


def test_unconnected_library_does_not_claim_the_user_has_no_loans() -> None:
    app = create_app()
    user = User(id=uuid4(), student_no="borrowing-test", password_hash="test")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_borrowing_adapter] = UnconnectedBorrowingAdapter

    response = TestClient(app).get("/api/v1/borrowing")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["connection_status"] == "not_connected"
    assert data["records"] == []
    assert data["synced_at"] is None
    assert date.fromisoformat(data["as_of"])


def test_adapter_receives_authenticated_identity_and_preserves_loan_dates() -> None:
    app = create_app()
    user = User(id=uuid4(), student_no="borrowing-test", password_hash="test")
    seen = []

    class LibraryAdapter:
        def get_for_user(self, user_id):
            seen.append(user_id)
            return BorrowingOverview(
                connection_status="connected",
                as_of=date(2026, 11, 29),
                due_soon_days=5,
                records=[
                    BorrowingRecord(
                        id="loan-1",
                        title="Python 程序设计",
                        borrowed_on=date(2026, 11, 1),
                        due_on=date(2026, 11, 30),
                    ),
                    BorrowingRecord(
                        id="loan-2",
                        title="计算机网络",
                        borrowed_on=date(2026, 10, 1),
                        due_on=date(2026, 11, 1),
                        returned_on=date(2026, 10, 31),
                    ),
                ],
            )

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_borrowing_adapter] = LibraryAdapter
    response = TestClient(app).get(
        "/api/v1/borrowing", params={"user_id": str(uuid4())}, headers={"X-Request-ID": "loans"}
    )

    assert response.status_code == 200
    assert seen == [user.id]
    assert response.json()["request_id"] == "loans"
    data = response.json()["data"]
    assert data["connection_status"] == "connected"
    assert data["due_soon_days"] == 5
    assert data["records"][0]["due_on"] == "2026-11-30"
    assert data["records"][1]["returned_on"] == "2026-10-31"
