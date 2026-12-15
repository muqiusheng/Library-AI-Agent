import json
from uuid import UUID

import pytest
from openpyxl import Workbook
from sqlalchemy import insert, select
from test_conversation_memory import memory_session as memory_session

from app.cli import build_parser
from app.core.book_purposes import requested_book_purposes
from app.core.exam_subjects import parse_exam_subjects, validate_exam_labels
from app.db.models import Book, Holding, ImportIssue
from app.pipelines.book_purposes import backfill_book_purposes, restore_book_purposes
from app.pipelines.import_excel import ExcelLibraryImporter
from app.pipelines.index import BookIndexService, IndexBatchError


class Importer(ExcelLibraryImporter):
    def _copy_rows(self, table, columns, rows):
        model = {"books": Book, "holdings": Holding, "import_issues": ImportIssue}[table]
        self.session.execute(insert(model), rows)


def source():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(
        [
            "序号",
            "题名",
            "索书号",
            "馆藏地",
            "所在地",
            "书刊状态",
            "流通状态",
            "ISBN",
            "用途",
            "考研科目",
        ]
    )
    for i in [1, 2]:
        sheet.append(
            [i, "网络原理", "TP/1", "A", "A", "可借", "在架", "9787111689966", "课程学习", None]
        )
    sheet.append([3, "软件设计师", "TP/2", "A", "A", "可借", "在架", None, "考试备考", None])
    return workbook


def label(sheet):
    for n in [2, 3]:
        sheet[f"I{n}"] = "考试备考；考研专项"
        sheet[f"J{n}"] = "408-计算机网络"


def test_parse_and_general_intent():
    assert parse_exam_subjects("408-计算机网络、408-数据结构;408-计算机网络") == [
        "408-数据结构",
        "408-计算机网络",
    ]
    assert requested_book_purposes("备考期末真题") == ("考试备考",)
    with pytest.raises(ValueError, match="未知"):
        parse_exam_subjects("计网")
    with pytest.raises(ValueError, match="考试备考"):
        validate_exam_labels(["考研专项"], ["408-计算机网络"])
    with pytest.raises(SystemExit):
        build_parser().parse_args(["backfill-book-purposes", "a.xlsx", "--dry-run", "--reindex"])


@pytest.mark.parametrize("action", ["unknown", "conflict", "unpaired", "subject_only"])
def test_new_workbook_validation(memory_session, tmp_path, action):
    session, _, _ = memory_session
    wb = source()
    label(wb.active)
    if action == "unknown":
        wb.active["J2"] = "408"
    elif action == "conflict":
        wb.active["J3"] = "408-数据结构"
    elif action == "unpaired":
        wb.active["J2"] = None
    else:
        wb.active["I2"] = "考试备考"
    path = tmp_path / "invalid.xlsx"
    wb.save(path)
    with pytest.raises(ValueError, match="行"):
        Importer(session).import_file(path, publish=False)
    assert not session.scalar(select(Book).where(Book.title == "网络原理"))


def test_preview_apply_drift_and_rollback(memory_session, tmp_path):
    session, _, _ = memory_session
    path = tmp_path / "input.xlsx"
    snapshot = tmp_path / "snapshot.json"
    wb = source()
    wb.save(path)
    vid = UUID(Importer(session).import_file(path, publish=False).data_version_id)
    book = session.scalar(select(Book).where(Book.data_version_id == vid, Book.title == "网络原理"))
    book.cover_url = "existing"
    book.toc = "第1章 网络层"
    session.commit()
    original = book.id
    label(wb.active)
    wb.save(path)
    result = backfill_book_purposes(session, vid, path, dry_run=True, snapshot=snapshot)
    assert result["updated"] == result["exam_books"] == 1
    assert not snapshot.exists() and book.exam_subjects is None
    assert result["removals"] == 1
    with pytest.raises(ValueError, match="移除"):
        backfill_book_purposes(session, vid, path)
    with pytest.raises(ValueError, match="预览"):
        backfill_book_purposes(session, vid, path, expected_plan="stale")
    backfill_book_purposes(session, vid, path, snapshot=snapshot, expected_plan=result["plan"])
    assert book.exam_subjects == ["408-计算机网络"]
    assert book.id == original and book.cover_url == "existing" and book.toc == "第1章 网络层"
    assert backfill_book_purposes(session, vid, path)["updated"] == 0
    text = BookIndexService.document_for(book)
    assert "用途：考试备考、考研专项" in text and "考研科目：408-计算机网络" in text
    assert "用途：" not in BookIndexService.document_for(book, include_labels=False)
    wb.active.delete_rows(3)
    wb.save(path)
    with pytest.raises(ValueError, match="来源行"):
        backfill_book_purposes(session, vid, path)
    assert restore_book_purposes(session, vid, snapshot) == 1
    assert book.exam_subjects is None and book.purpose_tags == ["课程学习"]
    with pytest.raises(ValueError, match="停止恢复"):
        restore_book_purposes(session, vid, snapshot)
    assert json.loads(snapshot.read_text("utf-8"))["payload"]["version"] == str(vid)


def test_old_sheet_cannot_clear_exam_labels(memory_session, tmp_path):
    session, _, _ = memory_session
    path = tmp_path / "sheet.xlsx"
    wb = source()
    label(wb.active)
    wb.save(path)
    vid = UUID(Importer(session).import_file(path, publish=False).data_version_id)
    old = source()
    old.active.delete_cols(10)
    old.save(path)
    backfill_book_purposes(session, vid, path)
    book = session.scalar(select(Book).where(Book.data_version_id == vid, Book.title == "网络原理"))
    assert book.exam_subjects == ["408-计算机网络"]
    assert book.purpose_tags == ["课程学习", "考试备考", "考研专项"]

    class Broken:
        def upsert(self, **kwargs):
            return 0

    with pytest.raises(IndexBatchError) as error:
        BookIndexService(session, store=Broken()).build(vid, batch_size=1)
    assert error.value.start == 0 and error.value.count == 1
