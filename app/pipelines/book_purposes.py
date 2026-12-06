from pathlib import Path
from uuid import UUID

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.book_purposes import PURPOSE_COLUMNS, combine_book_purposes, parse_book_purposes
from app.db.models import Book
from app.pipelines.clean import clean_text, normalize_isbn
from app.pipelines.import_excel import _aggregate_key, _book_fingerprint, _purpose_value


def backfill_book_purposes(session: Session, version_id: UUID, path: Path) -> dict[str, int]:
    """Apply the updated workbook to the same catalog version without replacing books."""
    workbook = load_workbook(path, read_only=True, data_only=True)
    by_fingerprint: dict[str, list[str]] = {}
    try:
        rows = workbook.worksheets[0].values
        headers = [clean_text(value) for value in next(rows, ())]
        if not {"题名", "ISBN"}.issubset(headers) or not set(PURPOSE_COLUMNS).intersection(headers):
            raise ValueError("工作簿必须包含题名、ISBN 和用途列")
        for row_no, values in enumerate(rows, start=2):
            row = {
                header: clean_text(value) for header, value in zip(headers, values, strict=False)
            }
            if not row.get("题名"):
                continue
            isbn10, isbn13, _ = normalize_isbn(row.get("ISBN"))
            key = _book_fingerprint(_aggregate_key(row, isbn10, isbn13))
            try:
                purposes = parse_book_purposes(_purpose_value(row))
            except ValueError as exc:
                raise ValueError(f"第 {row_no} 行：{exc}") from exc
            by_fingerprint[key] = combine_book_purposes(by_fingerprint.get(key, []), purposes)
    finally:
        workbook.close()

    books = list(session.scalars(select(Book).where(Book.data_version_id == version_id)))
    if not books or by_fingerprint.keys() != {book.source_fingerprint for book in books}:
        raise ValueError("工作簿与目标版本的图书不一致，请选用该版本对应的完整工作簿")
    updated = 0
    for book in books:
        purposes = by_fingerprint[book.source_fingerprint]
        if (book.purpose_tags or []) != purposes:
            book.purpose_tags = purposes or None
            updated += 1
    session.commit()
    return {
        "matched_books": len(books),
        "labeled_books": sum(bool(purposes) for purposes in by_fingerprint.values()),
        "updated": updated,
    }
