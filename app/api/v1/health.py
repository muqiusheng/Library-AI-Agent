from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import engine
from app.integrations import storage
from app.integrations.vector.pgvector import collection_prefix

router = APIRouter(tags=["system"])


class DependencyHealth(BaseModel):
    status: Literal["ok", "unavailable"]
    detail: str | None = None


class HealthData(BaseModel):
    status: Literal["ok", "degraded"]
    database: DependencyHealth
    vector_store: DependencyHealth
    file_storage: DependencyHealth


class HealthResponse(BaseModel):
    success: bool = True
    data: HealthData
    request_id: str


def _database_health() -> DependencyHealth:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return DependencyHealth(status="ok")
    except Exception as exc:
        return DependencyHealth(status="unavailable", detail=exc.__class__.__name__)


def _vector_health() -> DependencyHealth:
    try:
        settings = get_settings()
        if settings.vector_backend == "pgvector":
            with engine.connect() as connection:
                ready = connection.scalar(text("""
                    SELECT EXISTS (
                        SELECT 1 FROM bookpath_search.embeddings e
                        JOIN bookpath_search.collections c ON c.name = e.collection_name
                        JOIN data_versions v ON v.id = c.data_version_id
                        WHERE v.status = 'published' AND c.name =
                            :prefix || '_' || replace(v.id::text, '-', '')
                        AND c.distance = 'l2' AND extensions.vector_dims(e.embedding) = 384
                    )
                """), {"prefix": collection_prefix(settings.chroma_collection_prefix)})
            return DependencyHealth(status="ok" if ready else "unavailable")
        path = settings.chroma_persist_directory
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".healthcheck"
        probe.touch(exist_ok=True)
        return DependencyHealth(status="ok")
    except Exception as exc:
        return DependencyHealth(status="unavailable", detail=exc.__class__.__name__)


@router.get("/health", response_model=HealthResponse)
def health(request: Request) -> HealthResponse:
    database = _database_health()
    vector_store = _vector_health()
    try:
        storage.check_bucket()
        files = DependencyHealth(status="ok")
    except Exception as exc:
        files = DependencyHealth(status="unavailable", detail=exc.__class__.__name__)
    status = "ok" if database.status == vector_store.status == files.status == "ok" else "degraded"
    return HealthResponse(
        data=HealthData(
            status=status, database=database, vector_store=vector_store, file_storage=files
        ),
        request_id=request.state.request_id,
    )
