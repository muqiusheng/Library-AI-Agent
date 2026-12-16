import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.api.v1 import auth, health
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import ImportStatus
from app.integrations import storage
from app.integrations.library.local import LocalLibraryAdapter
from app.integrations.vector.pgvector import PgVectorStore
from app.pipelines.index import BookIndexService
from app.services import admin_pipeline_service as pipeline


@pytest.fixture
def cloud(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "supabase_storage_url", "https://storage.example")
    monkeypatch.setattr(settings, "supabase_storage_key", SecretStr("dummy"))
    monkeypatch.setattr(settings, "supabase_storage_bucket", "private")
    monkeypatch.setattr(settings, "vector_backend", "pgvector")
    monkeypatch.setattr(storage, "_verified_until", 0)
    request = MagicMock()
    monkeypatch.setattr(httpx, "request", request)
    return request


def test_authenticated_objects_and_safe_paths(cloud, tmp_path):
    target = tmp_path / "data.xlsx"
    storage.save_import(target, b"sample")
    assert not target.exists()
    assert cloud.call_args.args == (
        "POST",
        "https://storage.example/storage/v1/object/private/data.xlsx",
    )
    assert cloud.call_args.kwargs["headers"]["apikey"] == "dummy"
    cloud.return_value.content = b"image"
    assert auth.get_avatar("old.jpg").body == b"image"
    assert cloud.call_args.args[1].endswith("/object/authenticated/private/avatars/old.jpg")
    with pytest.raises(ValueError):
        storage.download("../data.xlsx")
    assert cloud.call_count == 2


def test_missing_object_and_service_failure_are_distinct(cloud):
    cloud.return_value = httpx.Response(400, json={"statusCode": "404"})
    assert auth.get_avatar("missing.jpg").status_code == 404
    cloud.side_effect = httpx.ConnectTimeout("offline")
    with pytest.raises(AppError) as err:
        storage.download("missing.jpg")
    assert err.value.status_code == 503


def test_public_bucket_degrades_health(cloud, monkeypatch):
    cloud.return_value.json.return_value = {"id": "private", "public": True}
    ok = health.DependencyHealth(status="ok")
    monkeypatch.setattr(health, "_vector_health", lambda: ok)
    monkeypatch.setattr(health, "_database_health", lambda: ok)
    result = health.health(SimpleNamespace(state=SimpleNamespace(request_id="probe")))
    assert result.data.status == "degraded"
    assert result.data.file_storage.status == "unavailable"


@pytest.mark.parametrize("valid", [True, False])
def test_import_uses_verified_temporary_copy(cloud, monkeypatch, valid):
    session = MagicMock()
    batch = SimpleNamespace(
        status=ImportStatus.PENDING,
        stored_path="/other-server/file.xlsx",
        file_hash=hashlib.sha256(b"good").hexdigest(),
    )
    session.get.return_value = batch
    monkeypatch.setattr(pipeline, "SessionLocal", lambda: session)
    session.__enter__.return_value = session
    cloud.return_value.content = b"good" if valid else b"bad"
    paths = []

    def consume(path, *, publish):
        paths.append((path, path.read_bytes(), publish))

    importer = MagicMock()
    importer.import_file.side_effect = consume
    monkeypatch.setattr(pipeline, "ExcelLibraryImporter", lambda session: importer)
    pipeline.AdminPipelineService.run_import(uuid4())
    if valid:
        path, data, publish = paths[0]
        assert data == b"good" and not publish
        assert not Path(path).exists()
    else:
        assert batch.status == ImportStatus.FAILED
        assert not paths


def test_index_and_search_use_same_collection_and_squared_l2(cloud):
    session = MagicMock()
    reader = LocalLibraryAdapter(session).vector_store
    writer = BookIndexService(session).store
    assert isinstance(reader, PgVectorStore) and isinstance(writer, PgVectorStore)
    version, book = uuid4(), uuid4()
    reader.embedding_provider = MagicMock()
    reader.embedding_provider.embed_query.return_value = [0.0] * 384
    session.execute.return_value = [(book, 0.5), (uuid4(), 2.0)]
    hits = reader.query(data_version_id=version, text="检索")
    assert session.execute.call_args.args[1]["name"] == writer.collection_name(version)
    assert hits[0].book_id == book
    assert [hit.score for hit in hits] == [0.75, 0.0]
