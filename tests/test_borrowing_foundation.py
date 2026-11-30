from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.db.base import Base
from app.db.models import LibraryLoan, LibraryReaderBinding, User, UserRole
from app.db.session import get_db
from app.main import create_app
from app.services import borrowing_service


@pytest.fixture
def borrowing_env(monkeypatch):
    # These three portable tables need no running PostgreSQL or application seed data.
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            LibraryReaderBinding.__table__,
            LibraryLoan.__table__,
        ],
    )
    session = Session(engine, expire_on_commit=False)
    admin, alice, bob = [
        User(
            student_no=name,
            password_hash="test",
            display_name=name,
            role=role,
            is_active=True,
        )
        for name, role in [
            ("admin", UserRole.ADMIN),
            ("alice", UserRole.STUDENT),
            ("bob", UserRole.STUDENT),
        ]
    ]
    session.add_all([admin, alice, bob])
    session.commit()
    app = create_app()
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_current_user] = lambda: admin
    monkeypatch.setattr(borrowing_service, "library_today", lambda: date(2026, 11, 29))
    client = TestClient(app)
    yield client, session, app, admin, alice, bob
    client.close()
    session.close()
    engine.dispose()


def payload(user, **changes):
    return {
        "user_id": str(user.id),
        "title": "程序设计",
        "barcode": "COPY-001",
        "borrowed_on": "2026-11-01",
        "due_on": "2026-11-28",
        **changes,
    }


def create(client, user, **changes):
    response = client.post("/api/v1/admin/borrowing/loans", json=payload(user, **changes))
    assert response.status_code == 201, response.text
    return response.json()["data"]


def test_local_records_are_persisted_and_scoped_to_authenticated_reader(borrowing_env):
    client, session, app, _, alice, bob = borrowing_env
    loan = create(client, alice)
    create(client, bob, barcode="COPY-002")
    session.expire_all()
    assert session.scalar(select(LibraryLoan).where(LibraryLoan.barcode == "COPY-001"))
    app.dependency_overrides[get_current_user] = lambda: alice
    response = client.get("/api/v1/borrowing", params={"user_id": str(bob.id)})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["connection_status"] == "not_connected"
    assert data["data_source"] == "local"
    assert data["synced_at"] is None
    assert [r["id"] for r in data["records"]] == [loan["id"]]
    assert data["records"][0]["source"] == "local"


def test_empty_local_mode_is_distinct_from_school_connection(borrowing_env):
    client, _, app, _, alice, _ = borrowing_env
    app.dependency_overrides[get_current_user] = lambda: alice
    data = client.get("/api/v1/borrowing").json()["data"]
    assert data["data_source"] == "local"
    assert data["records"] == []
    assert data["binding"] is None


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("get", "/readers", None),
        ("get", "/loans", None),
        ("get", "/stats", None),
        ("post", "/loans", {}),
        ("put", f"/readers/{uuid4()}/binding", {"reader_id": "reader-1"}),
        ("post", f"/loans/{uuid4()}/return", {"returned_on": "2026-11-29"}),
        ("post", f"/loans/{uuid4()}/renew", {"due_on": "2026-12-29"}),
    ],
)
def test_student_cannot_access_management_endpoints(borrowing_env, method, path, body):
    client, _, app, _, alice, _ = borrowing_env
    app.dependency_overrides[get_current_user] = lambda: alice
    kwargs = {"json": body} if body is not None else {}
    assert client.request(method, "/api/v1/admin/borrowing" + path, **kwargs).status_code == 403


def test_copy_can_be_borrowed_again_only_after_return(borrowing_env):
    client, _, _, _, alice, bob = borrowing_env
    first = create(client, alice)
    assert client.post("/api/v1/admin/borrowing/loans", json=payload(bob)).status_code == 409
    url = f"/api/v1/admin/borrowing/loans/{first['id']}/return"
    assert client.post(url, json={"returned_on": "2026-11-29"}).status_code == 200
    # Repeating the same return is safe, but rewriting a completed return is rejected.
    assert client.post(url, json={"returned_on": "2026-11-29"}).status_code == 200
    assert client.post(url, json={"returned_on": "2026-11-28"}).status_code == 409
    second = create(client, bob)
    assert second["id"] != first["id"]
    assert second["returned_on"] is None


def test_renewal_updates_dates_without_inflating_borrow_count(borrowing_env):
    client, _, _, _, alice, _ = borrowing_env
    loan = create(client, alice)
    url = f"/api/v1/admin/borrowing/loans/{loan['id']}/renew"
    assert client.post(url, json={"due_on": "2026-11-27"}).status_code == 422
    for _ in range(2):
        response = client.post(url, json={"due_on": "2026-12-29"})
        assert response.status_code == 200
        assert response.json()["data"]["renewal_count"] == 1
    assert client.post(url, json={"due_on": "2027-01-28"}).status_code == 409
    stats = client.get("/api/v1/admin/borrowing/stats").json()["data"]
    assert stats["borrowed_count"] == 1
    assert stats["overdue_count"] == 0
    client.post(
        f"/api/v1/admin/borrowing/loans/{loan['id']}/return", json={"returned_on": "2026-11-29"}
    )
    assert client.post(url, json={"due_on": "2026-12-20"}).status_code == 409


@pytest.mark.parametrize(
    "changes",
    [
        {"title": "   "},
        {"barcode": "   "},
        {"due_on": "2026-10-31"},
        {"borrowed_on": "2026-12-01", "due_on": "2026-12-15"},
    ],
)
def test_invalid_loan_input_is_rejected(borrowing_env, changes):
    client, _, _, _, alice, _ = borrowing_env
    assert (
        client.post("/api/v1/admin/borrowing/loans", json=payload(alice, **changes)).status_code
        == 422
    )


@pytest.mark.parametrize("returned_on", ["2026-10-31", "2026-11-30"])
def test_return_must_be_between_borrow_date_and_today(borrowing_env, returned_on):
    client, _, _, _, alice, _ = borrowing_env
    loan = create(client, alice)
    assert (
        client.post(
            f"/api/v1/admin/borrowing/loans/{loan['id']}/return", json={"returned_on": returned_on}
        ).status_code
        == 422
    )


def test_reader_binding_is_unique_and_recording_does_not_verify_identity(borrowing_env):
    client, session, app, _, alice, bob = borrowing_env
    url = f"/api/v1/admin/borrowing/readers/{alice.id}/binding"
    response = client.put(url, json={"reader_id": "  SCHOOL-01  "})
    assert response.json()["data"] == {"reader_id": "SCHOOL-01", "status": "pending_verification"}
    assert (
        client.put(
            f"/api/v1/admin/borrowing/readers/{bob.id}/binding", json={"reader_id": "SCHOOL-01"}
        ).status_code
        == 409
    )
    binding = session.get(LibraryReaderBinding, alice.id)
    assert binding is not None
    binding.verified_at = datetime.now(UTC)
    session.commit()
    assert (
        client.put(url, json={"reader_id": "SCHOOL-02"}).json()["data"]["status"]
        == "pending_verification"
    )
    app.dependency_overrides[get_current_user] = lambda: alice
    assert client.get("/api/v1/borrowing").json()["data"]["binding"]["reader_id"] == "SCHOOL-02"


def test_pagination_search_and_statistics_have_explicit_scope(borrowing_env):
    client, _, _, _, alice, bob = borrowing_env
    create(client, alice)
    create(client, alice, barcode="COPY-002", due_on="2026-12-01")
    old = create(client, bob, barcode="COPY-003", borrowed_on="2026-10-01")
    client.post(
        f"/api/v1/admin/borrowing/loans/{old['id']}/return", json={"returned_on": "2026-11-20"}
    )
    data = client.get(
        "/api/v1/admin/borrowing/stats", params={"from_date": "2026-11-01", "to_date": "2026-11-29"}
    ).json()["data"]
    assert data == {
        "as_of": "2026-11-29",
        "borrowed_count": 2,
        "borrower_count": 1,
        "current_count": 2,
        "overdue_count": 1,
        "returned_count": 0,
    }
    data = client.get(
        "/api/v1/admin/borrowing/loans", params={"query": "alice", "page_size": 1, "page": 2}
    ).json()["data"]
    assert data["total"] == 2
    assert len(data["items"]) == 1
    assert data["items"][0]["student_no"] == "alice"
    assert (
        client.get("/api/v1/admin/borrowing/loans", params={"state": "overdue"}).json()["data"][
            "total"
        ]
        == 1
    )
    assert (
        client.get("/api/v1/admin/borrowing/loans", params={"query": "%"}).json()["data"]["total"]
        == 0
    )
    assert (
        client.get(
            "/api/v1/admin/borrowing/stats",
            params={"from_date": "2026-12-01", "to_date": "2026-11-01"},
        ).status_code
        == 422
    )


def test_missing_or_disabled_reader_cannot_receive_new_loans(borrowing_env):
    client, session, _, _, alice, _ = borrowing_env
    alice.is_active = False
    session.commit()
    assert client.post("/api/v1/admin/borrowing/loans", json=payload(alice)).status_code == 404
    assert (
        client.put(
            f"/api/v1/admin/borrowing/readers/{uuid4()}/binding", json={"reader_id": "X"}
        ).status_code
        == 404
    )


def test_reserved_school_records_are_excluded_from_local_writes_and_counts(borrowing_env):
    client, session, app, admin, alice, _ = borrowing_env
    school = LibraryLoan(
        user_id=alice.id,
        source="school-vendor",
        source_record_id="external-loan-1",
        title="学校系统图书",
        barcode="SCHOOL-COPY-1",
        borrowed_on=date(2026, 11, 1),
        due_on=date(2026, 11, 28),
        renewal_count=0,
        recorded_by=admin.id,
    )
    session.add(school)
    session.commit()
    assert (
        client.post(
            f"/api/v1/admin/borrowing/loans/{school.id}/return", json={"returned_on": "2026-11-29"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/admin/borrowing/loans/{school.id}/renew", json={"due_on": "2026-12-20"}
        ).status_code
        == 404
    )
    stats = client.get("/api/v1/admin/borrowing/stats").json()["data"]
    assert stats["borrowed_count"] == stats["current_count"] == stats["overdue_count"] == 0
    app.dependency_overrides[get_current_user] = lambda: alice
    assert client.get("/api/v1/borrowing").json()["data"]["records"] == []
