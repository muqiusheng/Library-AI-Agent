from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, create_engine, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.db.models import (
    Book,
    DataVersion,
    DataVersionStatus,
    Holding,
    LibraryLoan,
    LibraryReaderBinding,
    User,
    UserRole,
)
from app.db.session import get_db
from app.integrations.library.borrowing import UnconnectedBorrowingAdapter, get_borrowing_adapter
from app.main import create_app
from app.schemas.borrowing import BorrowingRecord, BorrowResult
from app.services import borrowing_service


@compiles(JSONB, "sqlite")
def sqlite_jsonb(_type, _compiler, **_kwargs):
    return "JSON"


@pytest.fixture
def student_env(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    test_metadata = MetaData()
    for table in [
        User.__table__,
        LibraryReaderBinding.__table__,
        LibraryLoan.__table__,
        DataVersion.__table__,
        Book.__table__,
        Holding.__table__,
    ]:
        table.to_metadata(test_metadata)
    # The existing Holding model declares two indexes with the same name.
    # Keep its composite index in this isolated fixture without changing production metadata.
    holding_table = test_metadata.tables["holdings"]
    for index in list(holding_table.indexes):
        if index.name == "ix_holdings_book_status" and len(index.columns) == 1:
            holding_table.indexes.remove(index)
    test_metadata.create_all(engine)
    session = Session(engine, autoflush=False, expire_on_commit=False)
    alice = User(student_no="alice", password_hash="test", role=UserRole.STUDENT, is_active=True)
    bob = User(student_no="bob", password_hash="test", role=UserRole.STUDENT, is_active=True)
    version = DataVersion(
        name="published",
        status=DataVersionStatus.PUBLISHED,
        published_at=datetime(2026, 11, 29, tzinfo=UTC),
    )
    session.add_all([alice, bob, version])
    session.flush()
    book = Book(
        data_version_id=version.id,
        title="Python 程序设计",
        normalized_title="python",
        responsible_person="测试作者",
        source_fingerprint="book-1",
    )
    session.add(book)
    session.flush()
    holding = Holding(
        book_id=book.id,
        source_row_no=1,
        book_status="available",
        circulation_status="lendable",
        collection_location="一楼借阅区",
        raw_payload={},
    )
    session.add(holding)
    session.commit()
    app = create_app()
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_current_user] = lambda: alice
    monkeypatch.setattr(borrowing_service, "library_today", lambda: date(2026, 11, 30))
    monkeypatch.setattr(
        borrowing_service, "get_settings", lambda: SimpleNamespace(local_borrowing_days=21)
    )
    client = TestClient(app)
    yield client, session, app, alice, bob, holding, book, version
    client.close()
    session.close()
    engine.dispose()


def test_student_borrows_current_copy_and_sees_it_in_current_loans(student_env):
    client, session, app, alice, bob, holding, book, _ = student_env
    response = client.post(
        "/api/v1/borrowing", json={"holding_id": str(holding.id)}, params={"user_id": str(bob.id)}
    )
    assert response.status_code == 201, response.text
    result = response.json()["data"]
    assert result["data_source"] == "local"
    assert "本地借阅登记成功" in result["message"]
    loan = result["record"]
    assert loan["title"] == book.title
    assert loan["author"] == book.responsible_person
    assert loan["borrowed_on"] == "2026-11-30"
    assert loan["due_on"] == "2026-12-21"
    assert loan["holding_id"] == str(holding.id)
    assert loan["barcode"] == f"local-holding:{holding.id}"
    assert "student_no" not in loan and "user_id" not in loan
    stored = session.scalar(select(LibraryLoan))
    assert stored.user_id == alice.id
    assert stored.recorded_by is None
    overview = client.get("/api/v1/borrowing").json()["data"]
    assert overview["records"] == [loan]
    app.dependency_overrides[get_current_user] = lambda: bob
    assert client.get("/api/v1/borrowing").json()["data"]["records"] == []


def test_duplicate_click_is_idempotent_and_copy_is_exclusive(student_env):
    client, session, app, _, bob, holding, _, _ = student_env
    body = {"holding_id": str(holding.id)}
    first = client.post("/api/v1/borrowing", json=body).json()["data"]["record"]
    again = client.post("/api/v1/borrowing", json=body)
    assert again.status_code == 201
    assert again.json()["data"]["record"]["id"] == first["id"]
    assert session.scalar(select(func.count()).select_from(LibraryLoan)) == 1
    app.dependency_overrides[get_current_user] = lambda: bob
    assert client.post("/api/v1/borrowing", json=body).status_code == 409
    assert session.scalar(select(func.count()).select_from(LibraryLoan)) == 1


def test_returned_copy_can_be_borrowed_again(student_env):
    client, session, app, alice, bob, holding, _, _ = student_env
    body = {"holding_id": str(holding.id)}
    first = client.post("/api/v1/borrowing", json=body).json()["data"]["record"]
    stored = session.scalar(select(LibraryLoan))
    stored.returned_on = date(2026, 11, 30)
    session.commit()
    app.dependency_overrides[get_current_user] = lambda: bob
    second = client.post("/api/v1/borrowing", json=body)
    assert second.status_code == 201
    assert second.json()["data"]["record"]["id"] != first["id"]
    assert session.scalar(select(func.count()).select_from(LibraryLoan)) == 2


@pytest.mark.parametrize(
    "column,value", [("book_status", "loaned"), ("circulation_status", "not_lendable")]
)
def test_unavailable_copy_is_rejected(student_env, column, value):
    client, session, _, _, _, holding, _, _ = student_env
    setattr(holding, column, value)
    session.commit()
    assert client.post("/api/v1/borrowing", json={"holding_id": str(holding.id)}).status_code == 409
    assert session.scalar(select(func.count()).select_from(LibraryLoan)) == 0


def test_missing_and_unpublished_copies_are_rejected(student_env):
    client, session, _, _, _, holding, _, version = student_env
    assert client.post("/api/v1/borrowing", json={"holding_id": str(uuid4())}).status_code == 404
    version.status = DataVersionStatus.DRAFT
    session.commit()
    assert client.post("/api/v1/borrowing", json={"holding_id": str(holding.id)}).status_code == 404


def test_copy_from_an_older_published_catalog_is_rejected(student_env):
    client, session, _, _, _, holding, _, _ = student_env
    session.add(
        DataVersion(
            name="new",
            status=DataVersionStatus.PUBLISHED,
            published_at=datetime(2026, 11, 30, tzinfo=UTC),
        )
    )
    session.commit()
    assert client.post("/api/v1/borrowing", json={"holding_id": str(holding.id)}).status_code == 404


@pytest.mark.parametrize(
    "extra", [{"user_id": str(uuid4())}, {"due_on": "2099-01-01"}, {"title": "伪造书名"}]
)
def test_student_cannot_supply_identity_dates_or_metadata(student_env, extra):
    client, session, _, _, _, holding, _, _ = student_env
    assert (
        client.post("/api/v1/borrowing", json={"holding_id": str(holding.id), **extra}).status_code
        == 422
    )
    assert session.scalar(select(func.count()).select_from(LibraryLoan)) == 0


def test_admin_cannot_use_student_self_service(student_env):
    client, session, _, alice, _, holding, _, _ = student_env
    alice.role = UserRole.ADMIN
    session.commit()
    assert client.post("/api/v1/borrowing", json={"holding_id": str(holding.id)}).status_code == 403


def test_borrow_requires_login():
    assert (
        TestClient(create_app())
        .post("/api/v1/borrowing", json={"holding_id": str(uuid4())})
        .status_code
        == 401
    )


def test_borrow_delegates_to_replaceable_school_adapter(student_env):
    client, session, app, alice, _, holding, _, _ = student_env
    seen = []

    class SchoolAdapter:
        def borrow(self, user_id, holding_id):
            seen.append((user_id, holding_id))
            return BorrowResult(
                record=BorrowingRecord(
                    id="school-loan-1",
                    title="学校接口返回的书名",
                    holding_id=holding_id,
                    borrowed_on=date(2026, 11, 30),
                    due_on=date(2027, 1, 1),
                ),
                data_source="school",
                message="学校系统借阅成功",
            )

    app.dependency_overrides[get_borrowing_adapter] = SchoolAdapter
    response = client.post("/api/v1/borrowing", json={"holding_id": str(holding.id)})
    assert response.status_code == 201
    assert response.json()["data"]["data_source"] == "school"
    assert response.json()["data"]["record"]["id"] == "school-loan-1"
    assert seen == [(alice.id, holding.id)]
    assert session.scalar(select(func.count()).select_from(LibraryLoan)) == 0


def test_unconnected_adapter_never_reports_success(student_env):
    client, _, app, _, _, holding, _, _ = student_env
    app.dependency_overrides[get_borrowing_adapter] = UnconnectedBorrowingAdapter
    response = client.post("/api/v1/borrowing", json={"holding_id": str(holding.id)})
    assert response.status_code == 503
    assert response.json()["success"] is False
