import json
import re
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import engine
from app.integrations.embeddings.base import EmbeddingProvider
from app.integrations.vector.chroma import VectorHit


def collection_prefix(prefix: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", prefix)[:24]


class PgVectorStore:
    def __init__(
        self, embedding_provider: EmbeddingProvider, *, session: Session, prefix: str | None = None
    ) -> None:
        self.session = session
        self.embedding_provider = embedding_provider
        self.prefix = prefix or get_settings().chroma_collection_prefix

    def collection_name(self, data_version_id: UUID) -> str:
        return f"{collection_prefix(self.prefix)}_{data_version_id.hex}"

    def upsert(
        self,
        *,
        data_version_id: UUID,
        book_ids: list[UUID],
        documents: list[str],
        metadata: list[dict],
    ) -> int:
        if not book_ids:
            return 0
        vectors = self.embedding_provider.embed_documents(documents)
        name = self.collection_name(data_version_id)
        model = self.embedding_provider.model_name
        records = [
            {
                "name": name,
                "book": book_id,
                "embedding": json.dumps(vector, allow_nan=False),
                "doc": doc,
                "meta": json.dumps(meta, ensure_ascii=False),
            }
            for book_id, vector, doc, meta in zip(
                book_ids, vectors, documents, metadata, strict=True
            )
        ]
        # CLI index builds must persist independently of the read-only catalog session.
        with engine.begin() as connection:
            registered = connection.scalar(
                text("""
                    INSERT INTO bookpath_search.collections AS c
                        (name, data_version_id, metadata, distance)
                    VALUES (:name, :version, CAST(:metadata AS jsonb), 'l2')
                    ON CONFLICT (name) DO UPDATE SET metadata = EXCLUDED.metadata
                    WHERE c.data_version_id = EXCLUDED.data_version_id
                      AND c.metadata->>'model' = EXCLUDED.metadata->>'model'
                      AND c.distance = 'l2'
                    RETURNING name
                """),
                {
                    "name": name,
                    "version": data_version_id,
                    "metadata": json.dumps({"model": model, "data_version": str(data_version_id)}),
                },
            )
            if not registered:
                raise ValueError("Index version, model or distance mismatch")
            connection.execute(
                text("""
                    INSERT INTO bookpath_search.embeddings
                        (collection_name, book_id, embedding, document, metadata)
                    VALUES (:name, :book, CAST(:embedding AS extensions.vector),
                            :doc, CAST(:meta AS jsonb))
                    ON CONFLICT (collection_name, book_id) DO UPDATE
                    SET embedding = EXCLUDED.embedding, document = EXCLUDED.document,
                        metadata = EXCLUDED.metadata
                """),
                records,
            )
        return len(records)

    def query(self, *, data_version_id: UUID, text: str, limit: int = 40) -> list[VectorHit]:
        vector = self.embedding_provider.embed_query(text)
        rows = self.session.execute(
            _SEARCH,
            {
                "name": self.collection_name(data_version_id),
                "embedding": json.dumps(vector, allow_nan=False),
                "limit": max(1, limit),
            },
        )
        # Chroma's L2 metric returns squared Euclidean distance.
        return [VectorHit(book_id=uid, score=max(0.0, 1.0 - d * d)) for uid, d in rows]

    def count(self, data_version_id: UUID) -> int:
        return self.session.scalar(
            text("SELECT count(*) FROM bookpath_search.embeddings WHERE collection_name=:name"),
            {"name": self.collection_name(data_version_id)},
        )


_SEARCH = text("""
    SELECT book_id, embedding OPERATOR(extensions.<->) CAST(:embedding AS extensions.vector) AS d
    FROM bookpath_search.embeddings
    WHERE collection_name = :name
    ORDER BY d, book_id
    LIMIT :limit
""")
