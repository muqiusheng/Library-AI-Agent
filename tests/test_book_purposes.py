import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from openpyxl import Workbook
from sqlalchemy import insert, select
from test_conversation_memory import memory_session as memory_session

from app.db.models import Book, Holding, ImportIssue
from app.integrations.library.local import LocalLibraryAdapter
from app.pipelines.book_purposes import backfill_book_purposes
from app.pipelines.import_excel import ExcelLibraryImporter
from app.schemas.conversation import LearningNeedState
from app.services.need_clarification_service import NeedClarificationService
from app.services.recommendation_service import RecommendationService, RerankItem, RerankOutput


def test_purpose_retrieval_adds_related_books_beyond_generic_cutoff(memory_session):
    session, _, _ = memory_session
    exact, matching, other = list(session.scalars(select(Book)))[:3]
    exact.title, matching.title, other.title = "Rust", "Rust 开发实训", "不相关图书"
    exact.purpose_tags = None
    matching.purpose_tags = ["课程学习", "项目实践"]
    other.purpose_tags = ["项目实践"]
    matching.description = other.description = None
    session.flush()
    library = LocalLibraryAdapter(session, vector_store=SimpleNamespace(query=lambda **kwargs: []))

    baseline = library.search_candidates("Rust", topic="Rust", limit=1)
    expanded = library.search_candidates(
        "Rust", topic="Rust", limit=1, requested_purposes=("项目实践",)
    )

    assert [book.id for book in baseline] == [exact.id]
    assert [book.id for book in expanded] == [exact.id, matching.id]


def test_purpose_import_and_backfill_keep_book_ids(memory_session, tmp_path):
    session, _, _ = memory_session

    class TestImporter(ExcelLibraryImporter):
        def _copy_rows(self, table, columns, rows):
            model = {"books": Book, "holdings": Holding, "import_issues": ImportIssue}[table]
            self.session.execute(insert(model), rows)

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(
        ["序号", "题名", "索书号", "馆藏地", "所在地", "书刊状态", "流通状态", "ISBN", "用途"]
    )
    for i, title, label in [
        (1, "Python 教程", "课程学习；考试备考"),
        (2, "Python 教程", "项目实践"),
        (3, "Python 原理", None),
        (4, "Python 语法", "未定义标签"),
    ]:
        sheet.append([i, title, f"TP/{i}", "测试馆", "测试馆", "可借", "在架", None, label])
    path = tmp_path / "purposes.xlsx"
    workbook.save(path)
    report = TestImporter(session).import_file(path, publish=False)
    version_id = UUID(report.data_version_id)
    books = list(session.scalars(select(Book).where(Book.data_version_id == version_id)))
    assert {book.title: book.purpose_tags for book in books} == {
        "Python 教程": ["课程学习", "考试备考", "项目实践"],
        "Python 原理": None,
        "Python 语法": None,
    }
    assert report.issues == 1

    sheet["I5"] = "工具查阅"
    workbook.save(path)
    assert backfill_book_purposes(session, version_id, path) == {
        "matched_books": 3, "labeled_books": 2, "updated": 1,
    }
    syntax_book_id = next(book.id for book in books if book.title == "Python 语法")
    assert session.get(Book, syntax_book_id).purpose_tags == ["工具查阅"]
    assert backfill_book_purposes(session, version_id, path)["updated"] == 0
    sheet.delete_rows(4)
    workbook.save(path)
    with pytest.raises(ValueError, match="目标版本"):
        backfill_book_purposes(session, version_id, path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        ("准备考试", "考试备考"),
        ("完成项目", "项目实践"),
        ("不是为了考试而是为了完成项目", "项目实践"),
    ],
)
async def test_purpose_priority_keeps_unlabeled_books(memory_session, goal, expected):
    session, user, conversation = memory_session
    books = list(session.scalars(select(Book)))[:3]
    for book, purpose in zip(books, [None, ["考试备考"], ["项目实践"]], strict=True):
        book.title = "Java 教程"
        book.description = "Java 技术知识"
        book.purpose_tags = purpose
    session.commit()
    clarifier = NeedClarificationService(session)
    if goal in {"准备考试", "完成项目"}:
        clarifier.constraints.save_learning_need(
            conversation, LearningNeedState(topic="Java", pending_fields=["learning_goal"])
        )
        await clarifier.process(conversation, user, goal)
        assert clarifier.constraints.get(conversation).learning_need.learning_goal == goal
    service = RecommendationService(session)
    service.library.search_candidates = lambda query, **kwargs: books
    args = {
        "user": user,
        "conversation_id": conversation.id,
        "query": f"Java，{goal}",
        "constraints": {"learning_need": {"topic": "Java", "learning_goal": goal}},
    }
    result = await service.recommend(**args)
    matching = next(book for book in books if expected in (book.purpose_tags or ()))
    assert result.items[0].book_id == matching.id
    assert expected in result.items[0].reason
    assert len(result.items) == 3
    assert {card.book_id for card in result.items} == {book.id for book in books}

    provider = SimpleNamespace(
        available=True,
        settings=SimpleNamespace(deepseek_chat_model="test-rerank"),
        structured=AsyncMock(
            return_value=RerankOutput(items=[
                RerankItem(book_id=matching.id, rank=1, reason="用途适配"),
                RerankItem(book_id=books[0].id, rank=2, reason="主题适配"),
            ])
        ),
    )
    service.llm = provider
    result = await service.recommend(**args, resume_candidate_ids=[book.id for book in books])
    messages, schema = provider.structured.call_args.args
    assert schema is RerankOutput
    payload = json.loads(messages[1]["content"].split("候选：", 1)[1])
    assert payload[0]["matched_purposes"] == [expected]
    unlabeled = next(item for item in payload if item["book_id"] == str(books[0].id))
    assert unlabeled["purpose_tags"] == []
    assert [card.book_id for card in result.items] == [matching.id, books[0].id]
