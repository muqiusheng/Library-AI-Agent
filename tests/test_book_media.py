import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def cover_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "app.api.v1.media.get_settings",
        lambda: SimpleNamespace(book_cover_directory=tmp_path),
    )
    return TestClient(app), tmp_path


@pytest.mark.parametrize(
    ("filename", "expected_content_type", "payload"),
    [
        ("abc123.webp", "image/webp", b"RIFF\x00\x00\x00\x00WEBP"),
        ("cover-1.jpg", "image/jpeg", b"\xff\xd8\xff\xe0jpg"),
        ("cover_2.jpeg", "image/jpeg", b"\xff\xd8\xff\xe0jpeg"),
        ("cover.png", "image/png", b"\x89PNG\r\n\x1a\npng"),
    ],
)
def test_get_cover_image_serves_allowed_types_with_cache_headers(
    cover_client,
    filename: str,
    expected_content_type: str,
    payload: bytes,
) -> None:
    client, cover_dir = cover_client
    (cover_dir / filename).write_bytes(payload)

    response = client.get(f"/api/v1/media/covers/{filename}")

    assert response.status_code == 200
    assert response.content == payload
    assert response.headers["content-type"].startswith(expected_content_type)
    assert response.headers["cache-control"] == "public, max-age=2592000, immutable"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_get_cover_image_returns_not_found_for_missing_file(cover_client) -> None:
    client, _ = cover_client

    response = client.get("/api/v1/media/covers/missing.webp")

    assert response.status_code == 404
    body = response.json()
    assert body["success"] is False
    assert body["error"]["code"] == "COVER_NOT_FOUND"


@pytest.mark.parametrize(
    "filename",
    [
        "notes.txt",
        ".env",
        "evil.svg",
        "..hidden.webp",
        "bad..name.webp",
        "%2e%2e%2fsecret.webp",
        "../secret.webp",
    ],
)
def test_get_cover_image_rejects_unsafe_names_and_extensions(cover_client, filename: str) -> None:
    client, cover_dir = cover_client
    (cover_dir / "notes.txt").write_text("secret", encoding="utf-8")
    (cover_dir / "evil.svg").write_text("<svg/>", encoding="utf-8")

    response = client.get(f"/api/v1/media/covers/{filename}")

    assert response.status_code == 404


def test_get_cover_image_rejects_directory_target(cover_client) -> None:
    client, cover_dir = cover_client
    (cover_dir / "folder.webp").mkdir()

    response = client.get("/api/v1/media/covers/folder.webp")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "COVER_NOT_FOUND"


def test_get_cover_image_rejects_symlink_outside_cover_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.webp"
    outside_file.write_bytes(b"RIFF\x00\x00\x00\x00WEBP")

    cover_dir = tmp_path / "covers"
    cover_dir.mkdir()
    link_path = cover_dir / "escaped.webp"
    try:
        os.symlink(outside_file, link_path)
    except OSError as exc:
        pytest.skip(f"当前环境不支持创建符号链接: {exc}")

    monkeypatch.setattr(
        "app.api.v1.media.get_settings",
        lambda: SimpleNamespace(book_cover_directory=cover_dir),
    )
    client = TestClient(app)

    response = client.get("/api/v1/media/covers/escaped.webp")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "COVER_NOT_FOUND"
