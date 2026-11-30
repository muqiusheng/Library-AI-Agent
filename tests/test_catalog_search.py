from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.errors import AppError
from app.db.base import utc_now
from app.db.models import Book, DataVersion, DataVersionStatus, Holding, User
from app.db.session import engine, get_db
from app.main import create_app
from app.services.catalog_service import CatalogService


@pytest.fixture
def catalog():
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, expire_on_commit=False) as session:
            current = DataVersion(
                name=f"catalog-{uuid4()}",
                status=DataVersionStatus.PUBLISHED,
                published_at=utc_now() + timedelta(days=3650),
            )
            previous = DataVersion(
                name=f"old-catalog-{uuid4()}",
                status=DataVersionStatus.PUBLISHED,
                published_at=utc_now() - timedelta(days=1),
            )
            draft = DataVersion(name=f"draft-catalog-{uuid4()}")
            session.add_all([current, previous, draft])
            session.flush()
            books = [
                Book(
                    data_version_id=current.id,
                    title="Python" if i == 0 else f"Python 编程 {i:02d}",
                    normalized_title=f"python-{i:02d}",
                    responsible_person="Ada Lovelace" if i < 2 else "张三",
                    isbn13="9787111123456" if i == 0 else None,
                    isbn10="012345678X" if i == 1 else None,
                    source_fingerprint=uuid4().hex,
                )
                for i in range(25)
            ]
            session.add_all(books)
            for version in [previous, draft]:
                session.add(Book(
                    data_version_id=version.id,
                    title="Python 未发布或旧版书目",
                    normalized_title="python-old",
                    source_fingerprint=uuid4().hex,
                ))
            session.add(Book(
                data_version_id=current.id,
                title="100%_效率",
                normalized_title="100%_效率",
                source_fingerprint=uuid4().hex,
            ))
            session.flush()
            for index, statuses in enumerate([
                [("available", "lendable"), ("available", "reference"), ("borrowed", "lendable")],
                [("available", "reference")],
                [("available", "lendable"), ("available", "lendable")],
            ]):
                for row, (status, circulation) in enumerate(statuses):
                    session.add(Holding(
                        book_id=books[index].id,
                        source_row_no=row + 1,
                        book_status=status,
                        circulation_status=circulation,
                    ))
            session.flush()
            application = create_app()
            application.dependency_overrides[get_db] = lambda: session
            application.dependency_overrides[get_current_user] = lambda: User(
                id=uuid4(), student_no="catalog-reader", password_hash="test"
            )
            yield CatalogService(session), TestClient(application), books
        transaction.rollback()


def test_search_exact_match_first_and_only_current_published_catalog(catalog):
    service, _, books = catalog
    result = service.search("python")
    assert result.total == 25
    assert result.items[0].book_id == str(books[0].id)
    assert result.items[0].holdings_count == 3
    assert result.items[0].available_count == 1


def test_field_search_and_combined_title_author_terms(catalog):
    service, _, _ = catalog
    assert service.search("Ada", field="author").total == 2
    assert service.search("Ada", field="title").total == 0
    assert service.search("Python Ada").total == 2
    assert service.search("Lovelace Ada", field="author").total == 2
    assert service.search("Python", field="author").total == 0


@pytest.mark.parametrize("field", ["all", "isbn"])
@pytest.mark.parametrize("isbn,index", [("978-7-111-12345-6", 0), ("0 1234 5678 x", 1)])
def test_normalized_isbn_search(catalog, field, isbn, index):
    service, _, books = catalog
    result = service.search(isbn, field=field)
    assert [item.book_id for item in result.items] == [str(books[index].id)]


def test_available_filter_aggregates_by_book_and_requires_lendable_copy(catalog):
    service, _, books = catalog
    result = service.search("Python", only_available=True)
    assert result.total == 2
    assert {item.book_id for item in result.items} == {str(books[0].id), str(books[2].id)}
    assert sorted(item.available_count for item in result.items) == [1, 2]


def test_pagination_is_stable_without_duplicate_books(catalog):
    service, _, _ = catalog
    first = service.search("Python")
    second = service.search("Python", page=2)
    assert (len(first.items), len(second.items)) == (20, 5)
    assert len({item.book_id for item in [*first.items, *second.items]}) == 25
    assert first == service.search("Python")
    assert service.search("Python", page=3).items == []


def test_like_wildcards_are_literal(catalog):
    service, _, _ = catalog
    assert service.search("%_").total == 1
    assert service.search("unmatched").total == 0


def test_search_api_envelope_and_filter_parameters(catalog):
    _, client, _ = catalog
    response = client.get("/api/v1/books", params={
        "q": "Python", "field": "title", "only_available": True, "page_size": 1,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["request_id"]
    assert payload["data"]["total"] == 2
    assert payload["data"]["page_size"] == 1
    assert len(payload["data"]["items"]) == 1


@pytest.mark.parametrize("params", [
    {}, {"q": " "}, {"q": "x" * 201}, {"q": "Python", "field": "invalid"},
    {"q": "Python", "page": 0}, {"q": "Python", "page_size": 51},
])
def test_search_api_rejects_invalid_queries(catalog, params):
    _, client, _ = catalog
    assert client.get("/api/v1/books", params=params).status_code == 422


def test_search_api_requires_login():
    assert TestClient(create_app()).get("/api/v1/books?q=Python").status_code == 401


def test_search_reports_unpublished_library():
    class UnpublishedSession:
        def scalar(self, statement):
            return None

    with pytest.raises(AppError) as error:
        CatalogService(UnpublishedSession()).search("Python")
    assert error.value.code == "LIBRARY_NOT_READY"
