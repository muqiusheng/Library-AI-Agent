from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_conversation_memory import memory_session as memory_session
from test_conversation_memory import recommendation, send
from test_need_clarification import REAL_EXTRACT, extraction_sequence, need

from app.core.errors import AppError
from app.db.models import Message, MessageRole
from app.schemas.conversation import (
    ClarificationQuestion,
    ClarificationSubmission,
    LearningNeedState,
    MessageCreate,
)
from app.services.need_clarification_service import NeedClarificationService, NeedExtraction


def question(key="project_task", label="你的项目要解决什么问题？"):
    return ClarificationQuestion(id=key, label=label, placeholder="例如：预测商品销量")


def form_event(events):
    return next(data for kind, data in events if kind == "clarification_form")


@pytest.mark.asyncio
async def test_model_selects_custom_questions_and_form_survives_reload(memory_session, monkeypatch):
    session, user, conversation = memory_session
    extraction_sequence(
        monkeypatch,
        NeedExtraction(
            topic="Python",
            next_action="ask",
            questions=[question()],
            decision_reason="项目任务会改变推荐书籍",
        ),
    )
    events = await send(memory_session, "推荐 Python 项目参考书")
    form = form_event(events)
    assert [item["id"] for item in form["questions"]] == ["project_task"]
    assert form["can_recommend"] is True
    assert not any(kind == "recommendation_ready" for kind, _ in events)
    message = session.scalar(select(Message).where(Message.role == MessageRole.ASSISTANT))
    assert message.structured_payload["clarification_form"] == form
    session.expire_all()
    state = need(memory_session)
    assert str(state.pending_form.id) == form["id"]
    assert state.pending_fields == []
    assert state.decision_reason == "项目任务会改变推荐书籍"
    assert NeedClarificationService(session).is_waiting(conversation)
    assert user.id == conversation.user_id


@pytest.mark.asyncio
async def test_form_answers_reach_recommendation_even_without_model_mapping(
    memory_session, monkeypatch
):
    extraction_sequence(
        monkeypatch,
        NeedExtraction(
            topic="Python",
            next_action="ask",
            questions=[
                question(),
                question("reading_obstacle", "你目前卡在哪一步？"),
            ],
        ),
        NeedExtraction(next_action="recommend"),
    )
    form = form_event(await send(memory_session, "推荐 Python 项目图书"))
    events = await send(
        memory_session,
        "",
        clarification_response={
            "form_id": form["id"],
            "answers": {"project_task": "预测商品销量", "reading_obstacle": ""},
            "additional_notes": "只有三周时间",
        },
    )
    query = recommendation(events)["query"]
    assert "预测商品销量" in query and "只有三周时间" in query
    assert "跳过" not in query and "reading_obstacle" not in query
    state = need(memory_session)
    assert state.answers["reading_obstacle"].status == "skipped"
    assert state.pending_form is None


@pytest.mark.asyncio
async def test_direct_button_applies_filled_preferences_before_recommendation(
    memory_session, monkeypatch
):
    extract = extraction_sequence(
        monkeypatch,
        NeedExtraction(
            topic="Python",
            next_action="ask",
            questions=[
                question("content_preference", "你偏向哪种内容？"),
            ],
        ),
        NeedExtraction(content_preference="practice", next_action="ask", questions=[question()]),
    )
    form = form_event(await send(memory_session, "推荐 Python 书"))
    events = await send(
        memory_session,
        "",
        clarification_response={
            "form_id": form["id"],
            "answers": {"content_preference": "案例和项目实践"},
            "direct": True,
        },
    )
    assert "偏重案例和项目实践" in recommendation(events)["query"]
    assert extract.await_count == 2
    assert need(memory_session).pending_form is None


@pytest.mark.asyncio
async def test_stale_or_unknown_fields_are_rejected_before_saving_a_message(
    memory_session, monkeypatch
):
    session, _, conversation = memory_session
    extraction_sequence(
        monkeypatch, NeedExtraction(topic="Python", next_action="ask", questions=[question()])
    )
    form = form_event(await send(memory_session, "推荐 Python 项目书"))
    before = list(session.scalars(select(Message)))
    for form_id, answers, code in [
        (str(uuid4()), {}, "CLARIFICATION_EXPIRED"),
        (form["id"], {"unasked": "不属于本表单"}, "INVALID_CLARIFICATION"),
    ]:
        with pytest.raises(AppError) as caught:
            await send(
                memory_session,
                "",
                clarification_response={
                    "form_id": form_id,
                    "answers": answers,
                },
            )
        assert caught.value.code == code
    assert len(list(session.scalars(select(Message)))) == len(before)
    assert str(need(memory_session).pending_form.id) == form["id"]
    assert conversation.id is not None


@pytest.mark.asyncio
async def test_skipped_and_repeated_questions_are_not_asked_again(memory_session, monkeypatch):
    extraction_sequence(
        monkeypatch,
        NeedExtraction(topic="Python", next_action="ask", questions=[question()]),
        NeedExtraction(next_action="ask", questions=[question(), question("other_task")]),
    )
    form = form_event(await send(memory_session, "推荐 Python 项目书"))
    # Both ids have the same label: changing the id must not repeat the question.
    events = await send(
        memory_session,
        "",
        clarification_response={
            "form_id": form["id"],
            "answers": {"project_task": ""},
        },
    )
    assert recommendation(events)
    assert need(memory_session).answers["project_task"].status == "skipped"


@pytest.mark.asyncio
async def test_useful_clarification_can_continue_beyond_two_rounds(memory_session, monkeypatch):
    extraction_sequence(
        monkeypatch,
        NeedExtraction(
            topic="Python", next_action="ask", questions=[question("project_task", "任务是什么？")]
        ),
        NeedExtraction(next_action="ask", questions=[question("dataset", "准备用什么数据？")]),
        NeedExtraction(next_action="ask", questions=[question("deadline", "什么时候需要完成？")]),
        NeedExtraction(next_action="recommend"),
    )
    events = await send(memory_session, "推荐 Python 项目书")
    for key, value in [
        ("project_task", "预测销量"),
        ("dataset", "商店历史销售记录"),
        ("deadline", "三周后"),
    ]:
        form = form_event(events)
        events = await send(
            memory_session,
            "",
            clarification_response={
                "form_id": form["id"],
                "answers": {key: value},
            },
        )
    assert need(memory_session).clarification_rounds == 3
    query = recommendation(events)["query"]
    assert all(value in query for value in ["预测销量", "商店历史销售记录", "三周后"])


@pytest.mark.asyncio
async def test_no_progress_stops_questions_without_a_total_round_limit(memory_session, monkeypatch):
    extraction_sequence(
        monkeypatch,
        NeedExtraction(topic="Python", next_action="ask", questions=[question()]),
        NeedExtraction(next_action="ask", questions=[question("deadline", "预计什么时候完成？")]),
        NeedExtraction(next_action="ask", questions=[question("dataset", "有什么数据？")]),
    )
    await send(memory_session, "推荐 Python 项目书")
    second = await send(memory_session, "嗯")
    assert form_event(second)["questions"][0]["id"] == "deadline"
    third = await send(memory_session, "嗯")
    assert recommendation(third)
    assert need(memory_session).stalled_rounds == 2


@pytest.mark.asyncio
async def test_chat_answers_and_topic_changes_handle_dynamic_state(memory_session, monkeypatch):
    extraction_sequence(
        monkeypatch,
        NeedExtraction(topic="Python", next_action="ask", questions=[question()]),
        NeedExtraction(answer_updates={"project_task": "销量预测"}, next_action="recommend"),
        NeedExtraction(topic="Java", new_topic=True, next_action="ask", questions=[question()]),
    )
    await send(memory_session, "推荐 Python 项目书")
    assert "销量预测" in recommendation(await send(memory_session, "做销量预测"))["query"]
    events = await send(memory_session, "换成 Java 项目图书")
    assert form_event(events)
    assert need(memory_session).answers == {}
    assert need(memory_session).topic == "Java"


@pytest.mark.asyncio
async def test_single_model_call_contains_dynamic_decision_contract(memory_session, monkeypatch):
    session, user, conversation = memory_session
    monkeypatch.setattr(NeedClarificationService, "_extract", REAL_EXTRACT)
    structured = AsyncMock(
        return_value=NeedExtraction(
            topic="Python",
            next_action="ask",
            questions=[question()],
        )
    )
    service = NeedClarificationService(
        session, SimpleNamespace(available=True, structured=structured)
    )
    result = await service.process(conversation, user, "推荐 Python 项目书")
    assert result.form.questions[0].id == "project_task"
    structured.assert_awaited_once()
    prompt = structured.call_args.args[0][0]["content"]
    assert "没有固定问题顺序或总轮数限制" in prompt
    assert "answer_updates" in prompt


@pytest.mark.asyncio
async def test_missing_model_plan_and_failure_still_offer_a_form(memory_session, monkeypatch):
    session, user, conversation = memory_session
    extraction_sequence(monkeypatch, None)
    result = await NeedClarificationService(session).process(conversation, user, "推荐几本书")
    assert result.action == "ask"
    assert result.form.questions[0].id == "topic"
    assert result.form.can_recommend is False


@pytest.mark.asyncio
async def test_general_entry_uses_dynamic_form_instead_of_plain_question(
    memory_session, monkeypatch
):
    extraction_sequence(
        monkeypatch,
        NeedExtraction(
            next_action="ask",
            questions=[question("topic", "你想学习哪个领域？")],
        ),
    )
    events = await send(memory_session, "入门一个新领域")
    assert form_event(events)["questions"][0]["label"] == "你想学习哪个领域？"
    assert not any(kind == "recommendation_ready" for kind, _ in events)


@pytest.mark.asyncio
async def test_changed_goal_can_trigger_dynamic_question_after_a_recommendation(
    memory_session,
    monkeypatch,
):
    extraction_sequence(
        monkeypatch,
        NeedExtraction(
            topic="Python",
            learning_goal="课程练习",
            foundation="会 Python",
            next_action="recommend",
        ),
        NeedExtraction(
            learning_goal="销量预测项目",
            next_action="ask",
            questions=[
                question("dataset", "你的项目准备使用什么数据？"),
            ],
        ),
    )
    assert recommendation(await send(memory_session, "推荐 Python 图书，用于课程练习，我会 Python"))
    events = await send(memory_session, "改为用于销量预测项目")
    assert form_event(events)["questions"][0]["id"] == "dataset"
    assert need(memory_session).learning_goal == "销量预测项目"


@pytest.mark.asyncio
async def test_form_answers_are_retained_if_model_is_unavailable(memory_session, monkeypatch):
    extraction_sequence(
        monkeypatch,
        NeedExtraction(topic="Python", next_action="ask", questions=[question()]),
        None,
    )
    form = form_event(await send(memory_session, "推荐 Python 项目书"))
    await send(
        memory_session,
        "",
        clarification_response={
            "form_id": form["id"],
            "answers": {"project_task": "销量预测"},
            "direct": True,
        },
    )
    assert need(memory_session).answers["project_task"].value == "销量预测"
    assert need(memory_session).pending_form is None


def test_submission_and_legacy_state_validation():
    from pydantic import ValidationError

    assert LearningNeedState(clarification_rounds=8).clarification_rounds == 8
    assert LearningNeedState.model_validate({"topic": "Python"}).pending_form is None
    with pytest.raises(ValidationError):
        MessageCreate(content=" ")
    with pytest.raises(ValidationError):
        ClarificationSubmission(form_id=uuid4(), answers={"project_task": "a" * 701})
    with pytest.raises(ValidationError):
        ClarificationQuestion(id="invalid id", label="问题")
