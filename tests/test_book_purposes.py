import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from openpyxl import Workbook
from sqlalchemy import insert, select
from test_conversation_memory import memory_session as memory_session
from test_need_clarification import REAL_EXTRACT, extraction_sequence

from app.core.book_purposes import PURPOSE_LABELS, requested_book_purposes
from app.db.models import Book, Holding, ImportIssue
from app.integrations.library.local import LocalLibraryAdapter
from app.pipelines.book_purposes import backfill_book_purposes
from app.pipelines.import_excel import ExcelLibraryImporter
from app.schemas.conversation import (
    ClarificationForm,
    ClarificationQuestion,
    ClarificationSubmission,
    LearningNeedState,
    NeedAnswer,
)
from app.services.need_clarification_service import NeedClarificationService, NeedExtraction
from app.services.need_policy_service import NeedPolicyService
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
        "matched_books": 3,
        "labeled_books": 2,
        "updated": 1,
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
            return_value=RerankOutput(
                items=[
                    RerankItem(book_id=matching.id, rank=1, reason="用途适配"),
                    RerankItem(book_id=books[0].id, rank=2, reason="主题适配"),
                ]
            )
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


@pytest.mark.parametrize(
    ("topic", "goal", "expected"),
    [
        ("Java", "课程学习，完成课后作业", "learning"),
        ("Java课程", None, "learning"),
        ("Java", "课程学习兼顾期末考试", "exam"),
        ("Java", "不是备考而是用于课程学习", "learning"),
        ("Java", "不是考试而是完成项目", "research"),
        ("Java考试教材", "完成开发项目", "research"),
        ("Java", "工具查阅，查接口", "learning"),
        ("机器学习", "文献管理与研究方法", "research"),
        ("机器学习", "通识了解，增长见识", "interest"),
    ],
)
def test_scenario_distinguishes_coursework_from_exam_preparation(topic, goal, expected):
    assert (
        NeedPolicyService.scenario(LearningNeedState(topic=topic, learning_goal=goal)) == expected
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "target"),
    [
        ("purpose", None),
        ("reading_purpose", None),
        ("project_task", None),
        ("task_details", "learning_goal"),
    ],
)
@pytest.mark.parametrize("direct", [False, True])
async def test_dynamic_purpose_submission_reaches_ranking_without_model_mapping(
    memory_session,
    monkeypatch,
    key,
    target,
    direct,
):
    session, user, conversation = memory_session
    service = NeedClarificationService(session)
    form = ClarificationForm(
        id=uuid4(),
        questions=[
            ClarificationQuestion(
                id=key,
                target_field=target,
                label="课程学习、考试备考还是项目实践？",
                placeholder="例如：考试备考",
            )
        ],
    )
    service.constraints.save_learning_need(
        conversation,
        LearningNeedState(
            topic="Java",
            learning_goal="三周内完成",
            pending_form=form,
            question_history=form.questions,
        ),
    )
    extraction_sequence(monkeypatch, None)
    submission = ClarificationSubmission(
        form_id=form.id,
        answers={key: "完成项目，开发选课系统"},
        direct=direct,
    )
    result = await service.process(
        conversation,
        user,
        service.submission_text(conversation, submission),
        submission=submission,
    )
    state = service.constraints.get(conversation).learning_need
    assert "三周内完成" in state.learning_goal
    assert "开发选课系统" in state.learning_goal
    assert requested_book_purposes(state.learning_goal) == ("项目实践",)
    assert state.scenario == "research"
    assert state.content_preference is None and not state.orientation_required

    books = list(session.scalars(select(Book)))[:3]
    for book, labels in zip(books, [None, ["考试备考"], ["项目实践"]], strict=True):
        book.title = "Java 教程"
        book.description = "Java 技术知识"
        book.purpose_tags = labels
    session.commit()
    recommender = RecommendationService(session)
    recommender.library.search_candidates = lambda query, **kwargs: books
    recommendations = await recommender.recommend(
        user=user,
        conversation_id=conversation.id,
        query=result.query,
        constraints=service.constraints.get(conversation).model_dump(mode="json"),
    )
    assert recommendations.items[0].book_id == books[2].id
    assert "项目实践" in recommendations.items[0].reason
    assert {item.book_id for item in recommendations.items} == {book.id for book in books}


def test_goal_and_task_answers_merge_regardless_of_form_order():
    form = ClarificationForm(
        id=uuid4(),
        questions=[
            ClarificationQuestion(
                id="task_details", label="具体任务", target_field="learning_goal"
            ),
            ClarificationQuestion(id="learning_goal", label="用途"),
        ],
    )
    state = LearningNeedState(topic="Java", pending_form=form)
    NeedClarificationService._apply_submission(
        state,
        ClarificationSubmission(
            form_id=form.id,
            answers={"task_details": "开发选课系统", "learning_goal": "项目实践"},
        ),
    )
    assert state.learning_goal == "项目实践\n开发选课系统"


def test_chat_answers_update_purpose_without_replaying_retracted_answer():
    question = ClarificationQuestion(id="purpose", label="用途")
    state = LearningNeedState(
        topic="Java",
        learning_goal="考试备考",
        scenario="exam",
        question_history=[question],
        answers={"purpose": NeedAnswer(label="用途", value="考试备考")},
    )
    state = NeedClarificationService._merge(
        state,
        NeedExtraction(answer_updates={"purpose": "项目实践"}),
    )
    assert requested_book_purposes(state.learning_goal) == ("项目实践",)
    assert state.scenario == "research"
    assert state.content_preference is None and not state.orientation_required
    state = NeedClarificationService._merge(
        state,
        NeedExtraction(
            learning_goal="课程学习，完成课后作业",
            scenario="learning",
        ),
    )
    assert requested_book_purposes(state.learning_goal) == ("课程学习",)


@pytest.mark.parametrize("text,status", [("", "skipped"), ("不知道", "unknown")])
def test_empty_purpose_answers_do_not_invent_a_goal(text, status):
    form = ClarificationForm(
        id=uuid4(), questions=[ClarificationQuestion(id="purpose", label="用途")]
    )
    state = LearningNeedState(topic="Java", pending_form=form)
    NeedClarificationService._apply_submission(
        state,
        ClarificationSubmission(
            form_id=form.id,
            answers={"purpose": text},
        ),
    )
    assert state.learning_goal is None
    assert state.answers["purpose"].status == status


@pytest.mark.asyncio
async def test_prompt_receives_shared_purposes_and_the_goal_mapping_contract(
    memory_session,
    monkeypatch,
):
    session, user, conversation = memory_session
    monkeypatch.setattr(NeedClarificationService, "_extract", REAL_EXTRACT)
    structured = AsyncMock(return_value=NeedExtraction(topic="Java", next_action="recommend"))
    service = NeedClarificationService(
        session, SimpleNamespace(available=True, structured=structured)
    )
    await service.process(conversation, user, "推荐 Java 课程学习的书，做课后作业")
    messages, _ = structured.call_args.args
    assert json.loads(messages[1]["content"])["purpose_options"] == list(PURPOSE_LABELS)
    assert "课程学习不等于考试备考" in messages[0]["content"]
    assert "target_field=learning_goal" in messages[0]["content"]
    assert "不能只剩分类名称" in messages[0]["content"]
