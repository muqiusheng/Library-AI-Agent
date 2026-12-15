"""Preview and synchronize book annotations without replacing the catalog."""

import hashlib
import json
from collections import Counter
from io import BytesIO
from pathlib import Path
from uuid import UUID

from openpyxl import load_workbook
from sqlalchemy import null, select
from sqlalchemy.orm import Session

from app.core.book_purposes import PURPOSE_COLUMNS, combine_book_purposes, parse_book_purposes
from app.core.exam_subjects import (
    EXAM_COLUMN,
    EXAM_PURPOSES,
    parse_exam_subjects,
    validate_exam_labels,
)
from app.db.models import Book, Holding
from app.pipelines.clean import clean_text, normalize_isbn
from app.pipelines.import_excel import _aggregate_key, _book_fingerprint, _purpose_value


def _read_labels(content: bytes):
    labels = {}
    first_rows = {}
    identities = Counter()
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        rows = workbook.worksheets[0].values
        headers = [clean_text(v) for v in next(rows, ())]
        if (
            not {"题名", "ISBN"}.issubset(headers)
            or sum(headers.count(c) for c in PURPOSE_COLUMNS) != 1
            or headers.count(EXAM_COLUMN) > 1
        ):
            raise ValueError("工作簿必须包含题名、ISBN 和唯一的用途列，考研科目列不可重复")
        strict = EXAM_COLUMN in headers
        for row_no, values in enumerate(rows, start=2):
            row = {h: clean_text(v) for h, v in zip(headers, values, strict=False)}
            if not row.get("题名"):
                if strict and any(row.values()):
                    raise ValueError(f"第 {row_no} 行：缺少题名")
                continue
            isbn10, isbn13, _ = normalize_isbn(row.get("ISBN"))
            key = _book_fingerprint(_aggregate_key(row, isbn10, isbn13))
            try:
                purposes = parse_book_purposes(_purpose_value(row))
                subjects = parse_exam_subjects(row.get(EXAM_COLUMN))
                if strict:
                    validate_exam_labels(purposes, subjects)
                    number = int(float(row.get("序号") or row_no - 1))
                    identities[key, number, row["题名"]] += 1
                    if key in labels and labels[key] != (purposes, subjects):
                        raise ValueError(f"与第 {first_rows[key]} 行同一图书的用途或考研科目不一致")
                elif key in labels:
                    purposes = combine_book_purposes(labels[key][0], purposes)
            except ValueError as exc:
                raise ValueError(f"第 {row_no} 行：{exc}") from exc
            labels[key] = purposes, subjects
            first_rows.setdefault(key, row_no)
    finally:
        workbook.close()
    return labels, identities, strict


def _check_sources(session, version_id, identities):
    # Compare each holding too: deleting one duplicate does not change the fingerprint set.
    rows = session.execute(
        select(
            Book.source_fingerprint,
            Holding.source_row_no,
            Holding.raw_payload["题名"].as_string(),
            Book.title,
        )
        .join(Holding, Holding.book_id == Book.id)
        .where(Book.data_version_id == version_id)
    )
    actual = Counter((key, no, title or fallback) for key, no, title, fallback in rows)
    if actual != identities:
        raise ValueError(
            f"工作簿与目标版本的来源行不一致，缺少 {sum((actual - identities).values())} 行，"
            f"额外 {sum((identities - actual).values())} 行，请核对序号、ISBN 和题名"
        )


def _books(session, version_id, *, lock):
    stmt = (
        select(Book)
        .where(Book.data_version_id == version_id)
        .order_by(Book.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    return list(session.scalars(stmt))


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _save(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


def _assign(book, values):
    purposes, subjects = values
    if book.purpose_tags != purposes:
        book.purpose_tags = purposes if purposes is not None else null()
    if book.exam_subjects != subjects:
        book.exam_subjects = subjects


def backfill_book_purposes(
    session: Session,
    version_id: UUID,
    path: Path,
    *,
    dry_run: bool = False,
    snapshot: Path | None = None,
    expected_plan: str | None = None,
    report_path: Path | None = None,
    detailed: bool = False,
) -> dict:
    content = path.read_bytes()
    labels, identities, strict = _read_labels(content)
    books = _books(session, version_id, lock=not dry_run)
    keys = {b.source_fingerprint for b in books}
    if not books or labels.keys() != keys:
        raise ValueError(
            f"工作簿与目标版本的图书不一致，缺少 {len(keys - labels.keys())} 项，"
            f"额外 {len(labels.keys() - keys)} 项，请选用该版本对应的完整工作簿"
        )
    if strict:
        _check_sources(session, version_id, identities)
    changes = []
    removed = labeled = exam_books = 0
    for book in books:
        purposes, subjects = labels[book.source_fingerprint]
        old = book.purpose_tags or []
        if not strict:
            # An old purpose workbook is not authoritative for the 408 annotation pair.
            protected = [t for t in old if t in EXAM_PURPOSES]
            if "考研专项" in protected:
                protected.append("考试备考")
            purposes = combine_book_purposes(purposes, protected)
            subjects = book.exam_subjects or []
        validate_exam_labels(purposes, subjects)
        labeled += bool(purposes)
        exam_books += bool(subjects)
        if old == purposes and (book.exam_subjects or []) == subjects:
            continue
        if set(old) - set(purposes) or set(book.exam_subjects or []) - set(subjects):
            removed += 1
        changes.append(
            {
                "id": str(book.id),
                "source_fingerprint": book.source_fingerprint,
                "before": [book.purpose_tags, book.exam_subjects],
                "after": [purposes or None, subjects or None],
            }
        )
    plan = {
        "version": str(version_id),
        "sha256": hashlib.sha256(content).hexdigest(),
        "matched_books": len(books),
        "changes": changes,
    }
    token = _digest(plan)
    summary = {"matched_books": len(books), "labeled_books": labeled, "updated": len(changes)}
    if detailed or dry_run or strict:
        summary.update(
            dry_run=dry_run,
            exam_books=exam_books,
            removals=removed,
            unchanged=len(books) - len(changes),
            sha256=plan["sha256"],
            plan=token,
        )
    if report_path:
        _save(report_path, {**plan, "summary": summary})
    if dry_run:
        return summary
    if expected_plan is not None and expected_plan != token:
        raise ValueError("预览与当前版本、文件或变更内容不一致，请重新预览")
    if strict and removed and not expected_plan:
        raise ValueError("包含标签移除或清空，请先 --dry-run 核对，再指定 --expect-plan")
    if changes and snapshot:
        _save(snapshot, {"plan": token, "payload": plan})
        summary["snapshot"] = str(snapshot)
    by_id = {str(b.id): b for b in books}
    for change in changes:
        _assign(by_id[change["id"]], change["after"])
    session.commit()
    return summary


def restore_book_purposes(session: Session, version_id: UUID, path: Path) -> int:
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    payload = snapshot["payload"]
    if snapshot["plan"] != _digest(payload) or payload["version"] != str(version_id):
        raise ValueError("快照校验失败或版本不一致")
    books = {str(b.id): b for b in _books(session, version_id, lock=True)}
    if len(books) != payload["matched_books"]:
        raise ValueError("快照与当前版本图书数不一致")
    for change in payload["changes"]:
        book = books.get(change["id"])
        if (
            not book
            or book.source_fingerprint != change["source_fingerprint"]
            or [book.purpose_tags, book.exam_subjects] != change["after"]
        ):
            raise ValueError("快照与当前记录不一致，停止恢复以保留后续修改")
    for change in payload["changes"]:
        _assign(books[change["id"]], change["before"])
    session.commit()
    return len(payload["changes"])
