from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import hash_password
from app.db.models import SystemSetting, User, UserRole
from app.db.session import engine, get_db
from app.main import app
from app.repositories.user_repository import UserRepository
from app.schemas.auth import RegisterRequest
from app.services.auth_service import AuthService


@pytest.fixture
def auth_client() -> Iterator[TestClient]:
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(
        bind=connection,
        autoflush=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    def override_get_db() -> Iterator[Session]:
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        session.close()
        transaction.rollback()
        connection.close()


def registration_payload(student_no: str) -> dict:
    return {
        "student_no": student_no,
        "password": "SafePass123!",
        "display_name": "测试学生",
        "profile": {
            "grade": "大一",
            "major": "计算机科学与技术",
            "foundation": "Java 零基础",
            "learning_goals": ["学习 Java 入门"],
            "interests": ["项目案例"],
            "difficulty_preference": "beginner",
            "courses": [],
            "read_books": [],
        },
    }


def test_register_duplicate_login_and_current_user(auth_client: TestClient) -> None:
    student_no = f"{uuid4().int % 100_000_000:08d}"
    payload = registration_payload(student_no)

    registered = auth_client.post(
        "/api/v1/auth/register",
        json=payload,
        headers={"X-Request-ID": "register-request"},
    )
    assert registered.status_code == 201
    assert registered.json()["request_id"] == "register-request"
    assert registered.json()["data"]["student_no"] == student_no
    assert registered.json()["data"]["profile"]["major"] == "计算机科学与技术"
    assert "password" not in registered.text.lower()

    duplicate = auth_client.post("/api/v1/auth/register", json=payload)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "STUDENT_NO_EXISTS"

    wrong_password = auth_client.post(
        "/api/v1/auth/login",
        json={"student_no": student_no, "password": "wrong-password"},
    )
    assert wrong_password.status_code == 401
    assert wrong_password.json()["error"]["code"] == "INVALID_CREDENTIALS"

    login = auth_client.post(
        "/api/v1/auth/login",
        json={"student_no": student_no, "password": payload["password"]},
    )
    assert login.status_code == 200
    token = login.json()["data"]["access_token"]
    assert login.json()["data"]["token_type"] == "bearer"
    assert "deepseek" not in login.text.lower()
    assert "api_key" not in login.text.lower()

    current_user = auth_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert current_user.status_code == 200
    assert current_user.json()["data"]["student_no"] == student_no


def test_authentication_and_rbac_status_codes(auth_client: TestClient) -> None:
    anonymous = auth_client.get("/api/v1/auth/me")
    assert anonymous.status_code == 401
    assert anonymous.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"

    student_no = f"{uuid4().int % 100_000_000:08d}"
    payload = registration_payload(student_no)
    auth_client.post("/api/v1/auth/register", json=payload)
    login = auth_client.post(
        "/api/v1/auth/login",
        json={"student_no": student_no, "password": payload["password"]},
    )
    student_token = login.json()["data"]["access_token"]
    forbidden = auth_client.get(
        "/api/v1/admin/access-check",
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "ADMIN_REQUIRED"


def test_admin_can_access_admin_dependency(auth_client: TestClient) -> None:
    student_no = f"admin-{uuid4().hex[:8]}"
    session = next(app.dependency_overrides[get_db]())
    session.add(
        User(
            student_no=student_no,
            password_hash=hash_password("correct horse battery staple"),
            role=UserRole.ADMIN,
            is_active=True,
        )
    )
    session.commit()

    login = auth_client.post(
        "/api/v1/auth/login",
        json={"student_no": student_no, "password": "correct horse battery staple"},
    )
    token = login.json()["data"]["access_token"]
    allowed = auth_client.get(
        "/api/v1/admin/access-check",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert allowed.status_code == 200
    assert allowed.json()["data"]["role"] == "admin"


def test_validation_error_does_not_echo_password(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/api/v1/auth/register",
        json={**registration_payload("20241820"), "password": "secret"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "secret" not in response.text


@pytest.mark.parametrize(
    "student_no",
    [
        "1234567",
        "123456789",
        "1234abcd",
        "1234 567",
        "２０２４１８２０",
        "١٢٣٤٥٦٧٨",
        "-1234567",
        "",
        20241820,
        None,
    ],
)
def test_registration_requires_eight_ascii_digits(
    auth_client: TestClient, student_no: object
) -> None:
    response = auth_client.post("/api/v1/auth/register", json=registration_payload(student_no))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_registration_preserves_leading_zeroes_and_normalizes_spaces(
    auth_client: TestClient,
) -> None:
    response = auth_client.post("/api/v1/auth/register", json=registration_payload(" 01234567 "))
    assert response.status_code == 201
    assert response.json()["data"]["student_no"] == "01234567"
    duplicate = auth_client.post("/api/v1/auth/register", json=registration_payload("01234567"))
    assert duplicate.status_code == 409


def test_retired_invite_setting_does_not_block_registration(auth_client: TestClient) -> None:
    session = next(app.dependency_overrides[get_db]())
    session.add(SystemSetting(key="registration_invite", value_json={"code_hash": "retired"}))
    session.commit()
    student_no = f"{uuid4().int % 100_000_000:08d}"
    response = auth_client.post("/api/v1/auth/register", json=registration_payload(student_no))
    assert response.status_code == 201


def test_registration_switch_remains_effective(
    auth_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "registration_enabled", False)
    response = auth_client.post("/api/v1/auth/register", json=registration_payload("20241820"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "REGISTRATION_DISABLED"


def test_disabled_account_still_reserves_student_number(auth_client: TestClient) -> None:
    student_no = f"{uuid4().int % 100_000_000:08d}"
    session = next(app.dependency_overrides[get_db]())
    session.add(
        User(student_no=student_no, password_hash=hash_password("SafePass123!"), is_active=False)
    )
    session.commit()
    response = auth_client.post("/api/v1/auth/register", json=registration_payload(student_no))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "STUDENT_NO_EXISTS"


def test_concurrent_registration_creates_only_one_account(monkeypatch: pytest.MonkeyPatch) -> None:
    student_no = f"{uuid4().int % 100_000_000:08d}"
    payload = RegisterRequest.model_validate(registration_payload(student_no))
    barrier = Barrier(2, timeout=10)
    lookup = UserRepository.get_by_student_no

    def simultaneous_lookup(self, value, **kwargs):
        result = lookup(self, value, **kwargs)
        if value == student_no:
            barrier.wait()
        return result

    monkeypatch.setattr(UserRepository, "get_by_student_no", simultaneous_lookup)

    def register():
        with Session(engine) as session:
            try:
                AuthService(session).register(payload)
                return "created"
            except AppError as exc:
                return exc.code

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: register(), range(2)))
        assert sorted(outcomes) == ["STUDENT_NO_EXISTS", "created"]
        with Session(engine) as session:
            assert (
                session.scalar(
                    select(func.count()).select_from(User).where(User.student_no == student_no)
                )
                == 1
            )
    finally:
        with Session(engine) as session:
            session.execute(delete(User).where(User.student_no == student_no))
            session.commit()


def test_legacy_student_can_still_log_in(auth_client: TestClient) -> None:
    student_no = f"legacy-{uuid4().hex[:8]}"
    session = next(app.dependency_overrides[get_db]())
    session.add(User(student_no=student_no, password_hash=hash_password("SafePass123!")))
    session.commit()

    response = auth_client.post(
        "/api/v1/auth/login", json={"student_no": student_no, "password": "SafePass123!"}
    )
    assert response.status_code == 200
    assert response.json()["data"]["user"]["student_no"] == student_no
    assert response.json()["data"]["user"]["role"] == "student"


def test_registration_ignores_retired_invite_setting(auth_client: TestClient) -> None:
    session = next(app.dependency_overrides[get_db]())
    setting = session.get(SystemSetting, "registration_invite")
    if setting is None:
        setting = SystemSetting(key="registration_invite", value_json={})
        session.add(setting)
    setting.value_json = {"code_hash": "retired-invite-hash", "version": 1}
    session.commit()

    response = auth_client.post(
        "/api/v1/auth/register",
        json=registration_payload(f"{uuid4().int % 100_000_000:08d}"),
    )
    assert response.status_code == 201
    schema = auth_client.get("/openapi.json").json()
    properties = schema["components"]["schemas"]["RegisterRequest"]["properties"]
    assert "registration_code" not in properties
    assert not any("registration-invite" in path for path in schema["paths"])


@pytest.mark.parametrize(
    ("setting", "value", "error_code"),
    [
        ("registration_enabled", False, "REGISTRATION_DISABLED"),
        ("max_account_count", 0, "ACCOUNT_LIMIT_REACHED"),
    ],
)
def test_registration_keeps_existing_controls(
    auth_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    value: object,
    error_code: str,
) -> None:
    monkeypatch.setattr(get_settings(), setting, value)
    response = auth_client.post("/api/v1/auth/register", json=registration_payload("20260001"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == error_code
