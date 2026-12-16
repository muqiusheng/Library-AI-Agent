from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.book_toc import summarize_toc
from app.core.config import get_settings
from app.core.content_orientation import ORIENTATION_LABELS
from app.db.models import Book
from app.integrations.embeddings.bge import BGEEmbeddingProvider
from app.integrations.vector.chroma import ChromaVectorStore
from app.integrations.vector.pgvector import PgVectorStore


class IndexBatchError(RuntimeError):
    def __init__(self, start: int, count: int):
        self.start = start
        self.count = count
        super().__init__(f"索引批次失败，偏移 {start}，批次大小 {count}")


class BookIndexService:
    def __init__(
        self,
        session: Session,
        store: ChromaVectorStore | None = None,
    ) -> None:
        self.session = session
        self.store = store or (
            PgVectorStore(BGEEmbeddingProvider(), session=session)
            if get_settings().vector_backend == "pgvector"
            else ChromaVectorStore(BGEEmbeddingProvider())
        )

    def build(
        self,
        data_version_id: UUID,
        *,
        limit: int | None = None,
        batch_size: int = 128,
        include_labels: bool = True,
    ) -> int:
        statement = (
            select(Book)
            .where(Book.data_version_id == data_version_id)
            .options(selectinload(Book.tags))
            .order_by(Book.id)
        )
        if limit:
            statement = statement.limit(limit)
        books = list(self.session.scalars(statement))
        indexed = 0
        for start in range(0, len(books), batch_size):
            batch = books[start : start + batch_size]
            documents = [self.document_for(book, include_labels=include_labels) for book in batch]
            metadata = [
                {
                    "data_version": str(data_version_id),
                    "title": book.title[:300],
                    "content_orientation": book.content_orientation or "unknown",
                    **(
                        {"publication_year": book.publication_year} if book.publication_year else {}
                    ),
                }
                for book in batch
            ]
            try:
                written = self.store.upsert(
                    data_version_id=data_version_id,
                    book_ids=[book.id for book in batch],
                    documents=documents,
                    metadata=metadata,
                )
                if written != len(batch):
                    raise RuntimeError("向量写入数量不符")
                indexed += written
            except Exception as exc:
                raise IndexBatchError(start, len(batch)) from exc
        return indexed

    @staticmethod
    def document_for(book: Book, *, include_labels: bool = True) -> str:
        grouped: dict[str, list[str]] = {}
        for tag in book.tags:
            grouped.setdefault(tag.tag_type, []).append(tag.tag_value)
        difficulty_stage = grouped.get("difficulty", []) + grouped.get("learning_stage", [])
        lines = [
            f"题名：{book.title}",
            f"责任者：{book.responsible_person or ''}",
            f"出版社与年份：{book.publisher or ''} {book.publication_year or ''}",
            f"简介：{book.description or ''}",
            f"内容取向：{ORIENTATION_LABELS.get(book.content_orientation, '未标注')}",
            f"主题：{'、'.join(grouped.get('topic', []))}",
            f"难度与阶段：{'、'.join(difficulty_stage)}",
            f"内容风格：{'、'.join(grouped.get('content_style', []))}",
        ]
        if include_labels and book.purpose_tags:
            lines.append(f"用途：{'、'.join(book.purpose_tags)}")
        if include_labels and book.exam_subjects:
            lines.append(f"考研科目：{'、'.join(book.exam_subjects)}")
        toc_summary = summarize_toc(book.toc, max_chars=300)
        if toc_summary:
            lines.append(f"目录摘要：{toc_summary}")
        return "\n".join(lines)
