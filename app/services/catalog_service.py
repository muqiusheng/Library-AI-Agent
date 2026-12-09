import re

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import Book, DataVersion, DataVersionStatus, Holding
from app.schemas.catalog import CatalogBook, CatalogSearchField, CatalogSearchResult


class CatalogService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def search(
        self,
        query: str,
        *,
        field: CatalogSearchField = "all",
        only_available: bool = False,
        page: int = 1,
        page_size: int = 20,
    ) -> CatalogSearchResult:
        query = query.strip()
        if not query:
            raise AppError(
                status_code=422, code="EMPTY_SEARCH_QUERY", message="请输入书名、作者或 ISBN"
            )
        version_id = self.session.scalar(
            select(DataVersion.id)
            .where(DataVersion.status == DataVersionStatus.PUBLISHED)
            .order_by(DataVersion.published_at.desc(), DataVersion.id)
            .limit(1)
        )
        if version_id is None:
            raise AppError(
                status_code=503, code="LIBRARY_NOT_READY", message="馆藏数据尚未发布"
            )

        isbn = re.sub(r"[\s\-‐‑–—]", "", query).upper()
        isbn_match = or_(Book.isbn13 == isbn, Book.isbn10 == isbn)
        tokens = query.split()
        title_match = and_(*(Book.title.icontains(t, autoescape=True) for t in tokens))
        author_match = and_(
            *(Book.responsible_person.icontains(t, autoescape=True) for t in tokens)
        )
        combined_match = and_(
            *(
                or_(
                    Book.title.icontains(t, autoescape=True),
                    Book.responsible_person.icontains(t, autoescape=True),
                )
                for t in tokens
            )
        )
        match = {
            "all": or_(combined_match, isbn_match),
            "title": title_match,
            "author": author_match,
            "isbn": isbn_match,
        }[field]
        available = and_(
            Holding.book_status == "available", Holding.circulation_status == "lendable"
        )
        conditions = [Book.data_version_id == version_id, match]
        if only_available:
            conditions.append(Book.holdings.any(available))

        total = self.session.scalar(select(func.count(Book.id)).where(*conditions)) or 0
        holdings_count = (
            select(func.count(Holding.id)).where(Holding.book_id == Book.id).scalar_subquery()
        )
        available_count = (
            select(func.count(Holding.id))
            .where(Holding.book_id == Book.id, available)
            .scalar_subquery()
        )
        exact = or_(isbn_match, func.lower(Book.title) == query.lower())
        rows = self.session.execute(
            select(Book, holdings_count, available_count)
            .where(*conditions)
            .order_by(case((exact, 0), else_=1), Book.normalized_title, Book.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return CatalogSearchResult(
            items=[
                CatalogBook(
                    book_id=str(book.id),
                    title=book.title,
                    responsible_person=book.responsible_person,
                    isbn=book.isbn13 or book.isbn10,
                    publisher=book.publisher,
                    publication_year=book.publication_year,
                    cover_url=book.cover_url,
                    holdings_count=holdings,
                    available_count=available_copies,
                )
                for book, holdings, available_copies in rows
            ],
            total=total,
            page=page,
            page_size=page_size,
        )
