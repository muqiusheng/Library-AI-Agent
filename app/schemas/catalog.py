from typing import Literal

from pydantic import BaseModel


class CourseOptionRead(BaseModel):
    code: str
    name: str
    category: str
    source: str


CatalogSearchField = Literal["all", "title", "author", "isbn"]


class CatalogBook(BaseModel):
    book_id: str
    title: str
    responsible_person: str | None
    isbn: str | None
    publisher: str | None
    publication_year: int | None
    cover_url: str | None = None
    holdings_count: int
    available_count: int


class CatalogSearchResult(BaseModel):
    items: list[CatalogBook]
    total: int
    page: int
    page_size: int
