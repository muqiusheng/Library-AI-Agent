from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_conversation_memory import answer, recommendation, send
from test_conversation_memory import memory_session as memory_session

from app.api.v1.book_details import get_book_detail
from app.core.config import get_settings
from app.core.exam_intent import exam_intent
from app.core.exam_subjects import EXAM_SUBJECTS
from app.db.models import Book, DataVersion, Holding
from app.integrations.library.local import LocalLibraryAdapter
from app.schemas.conversation import LearningNeedState
from app.services.conversation_constraint_service import ConversationConstraintService
from app.services.exam_selection import exam_boost, exam_series_key, version
from app.services.profile_fact_extractor import exam_goal, explicit_foundation
from app.services.recommendation_service import RecommendationService

DS, CO, OS, NET = EXAM_SUBJECTS


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "exam408_enabled", True)


@pytest.fixture
def catalog(memory_session):
    session, _, _ = memory_session
    vid = session.scalar(select(DataVersion.id))

    def add(subject, title, role="考研基础", available=True):
        b = Book(
            data_version_id=vid,
            title=title,
            normalized_title=title,
            source_fingerprint=uuid4().hex,
            responsible_person="同一作者编著",
            publication_year=2021,
            purpose_tags=[role],
            exam_subjects=[subject],
        )
        b.holdings = [
            Holding(
                source_row_no=1,
                book_status="available",
                circulation_status="lendable" if available else "not_lendable",
            )
        ]
        session.add(b)
        return b

    for s, n in zip(EXAM_SUBJECTS, (55, 4, 4, 4), strict=True):
        for i in range(n):
            add(s, f"基础教材 {s[4:]} {i}")
    add(CO, "2022计算机组成原理精深解读", "考研专项")
    add(OS, "2022年操作系统考研复习指导", "考研专项")
    add(OS, "2023年操作系统考研复习指导", "考研专项", False)
    add(OS, "考研真题解析", "考研专项")
    session.commit()
    return memory_session


@pytest.mark.parametrize(
    "text",
    [
        "期末计网",
        "软考真题",
        "HTTP 408",
        "第408页",
        "408是什么",
        "不考研了",
        "计算机考研",
        "iOS",
        "我准备考研",
        "《408 计算机》",
    ],
)
def test_not_408(text):
    assert not exam_intent(text)


def test_aliases_and_profile():
    assert exam_intent("408 DS、计组、OS、计网")["exam_subjects"] == list(EXAM_SUBJECTS)
    assert exam_intent("408 iOS")["exam_subjects"] == list(EXAM_SUBJECTS)
    assert exam_intent("考研数学") == {"exam_type": "kaoyan_other"}
    assert [f["topic"] for f in explicit_foundation("我会写 C++")] == ["C++"]
    assert {
        f["topic"] for f in explicit_foundation("不会C，熟悉OS，学过计组，熟悉计网，DS基础")
    } == {"C语言", "操作系统", "计算机组成原理", "计算机网络", "数据结构"}
    assert exam_goal("我准备考研408").value == ["计算机考研408"]
    assert exam_goal("我不考研了").operation == "remove"
    assert exam_goal("我同学准备考研408") is None
    assert LearningNeedState().exam_subjects == []
    assert exam_boost(50, ("考研专项",), "考研专项") == 55
    assert exam_boost(50, ("考研基础",), "考研专项") == 52
    assert exam_boost(50, (), None) == 50


def test_version_and_series():
    assert version("数据结构高分笔记:2022版 天勤第10版") == (2022, 10)
    assert version("2022计算机组成原理精深解读") == (2022, None)
    assert version("2010-2023年真题") == (None, None)

    def key(title, author="编者"):
        return exam_series_key(Book(id=uuid4(), title=title, responsible_person=author))

    assert key("2023年计网") == key("2022年计网")
    assert key("教材 C") != key("教材 C++")
    assert key("教材上卷") != key("教材下卷")
    assert key("教材", "甲") != key("教材", "乙")
    assert key("教材", None) != key("教材", None)


@pytest.mark.asyncio
async def test_direct_and_strict_and_history(catalog):
    session, user, c = catalog
    svc = RecommendationService(session, llm=SimpleNamespace(available=False))

    async def run(q, **kwargs):
        return await svc.recommend(user=user, conversation_id=c.id, query=q, **kwargs)

    r = await run("408 计组强化3本")
    assert len(r.items) == 3 and "1 本计组专项" in r.summary
    assert all(x.matched_exam_subjects == [CO] for x in r.items)
    assert all("基础补充" in x.reason for x in r.items[1:])
    old = svc.get_set(r.id, user.id)
    assert old.summary == r.summary and old.items[0].matched_exam_subjects == [CO]
    data = get_book_detail(
        r.items[0].book_id, SimpleNamespace(state=SimpleNamespace(request_id="test")), user, session
    )["data"]
    assert data["exam_subjects"] == [CO] and data["exam_year"] == 2022
    assert not (await run("408 只要计组真题")).items
    assert len((await run("408 只要计组专项")).items) == 1
    assert not (await run("408 只要计组专项", excluded_book_ids=[r.items[0].book_id])).items
    r = await run("408 OS 只要专项", only_available=True)
    assert len(r.items) == 2 and "较新版" in next(x.reason for x in r.items if x.exam_year)
    assert not (await run("408 OS 只要2023年版", only_available=True)).items
    r = await run("408 OS 只要2023年版")
    assert len(r.items) == 1 and "无可借册" in r.items[0].reason
    assert "指针" in (await run("408 跨考零基础")).summary
    assert "指针" not in (await run("408 跨考但会C")).summary
    assert "仅计算机 408" in (await run("考研政治")).summary


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["offline", "omit", "timeout"])
async def test_pool_and_replacement(catalog, mode):
    session, user, c = catalog
    seen = []

    class Model:
        available = mode != "offline"
        settings = SimpleNamespace(deepseek_chat_model="test")

        async def structured(self, messages, schema):
            if schema.__name__ == "EnrichedQuery":
                return schema(keywords="408")
            seen.append(messages[-1]["content"])
            if mode == "timeout":
                raise TimeoutError
            return schema(items=[])

    svc = RecommendationService(session, llm=Model())
    checkpoint = {}

    async def run(**kwargs):
        return await svc.recommend(
            user=user,
            conversation_id=c.id,
            query="408全科书单，计组最弱",
            on_checkpoint=checkpoint.update,
            **kwargs,
        )

    r = await run()
    assert len(r.items) == 5
    subjects = [i.matched_exam_subjects[0] for i in r.items]
    assert set(subjects[:4]) == set(EXAM_SUBJECTS) and subjects[-1] == CO
    if mode != "offline":
        assert seen and all(
            key in seen[0]
            for key in ("publication_year", "matched_exam_subjects", "target_exam_year")
        )
    assert "".join([x async for x in svc.stream_summary(r, user)]) == r.summary
    ids = [i.book_id for i in r.items]
    again = await run(
        resume_candidate_ids=[session.get(Book, k).id for k in ids], resume_semantic_scores={}
    )
    assert {i.book_id for i in again.items} == set(ids)
    replaced = await run(excluded_book_ids=[ids[1]], replacement_slots=[ids[0], None, *ids[2:]])
    assert replaced.items[1].book_id != ids[1]
    assert [x.book_id for x in replaced.items[2:]] == ids[2:]
    assert {x.matched_exam_subjects[0] for x in replaced.items} == set(EXAM_SUBJECTS)


@pytest.mark.asyncio
async def test_offline_dialogue(catalog):
    session, _, c = catalog
    events = await send(catalog, "我准备考研")
    form = next(data for event, data in events if event == "clarification_form")
    assert form["questions"][0]["id"] == "exam_type"
    events = await send(
        catalog,
        "",
        clarification_response={"form_id": form["id"], "answers": {"exam_type": "408 计组强化3本"}},
    )
    assert len(recommendation(events)["items"]) == 3
    assert "基础教材" in answer(events)
    events = await send(catalog, "换成OS，只要真题")
    assert [x["title"] for x in recommendation(events)["items"]] == ["考研真题解析"]
    events = await send(catalog, "推荐Python项目书")
    assert not ConversationConstraintService(session).get(c).learning_need.exam_type
    assert all(not x["matched_exam_subjects"] for x in recommendation(events)["items"])


def test_vector_failure_does_not_disable_direct(catalog):
    session, _, _ = catalog

    def fail(**kwargs):
        raise RuntimeError("unavailable")

    library = LocalLibraryAdapter(session, SimpleNamespace(query=fail))
    books = library.search_candidates("408", limit=1, exam_subjects=(CO, OS))
    assert len(books) >= 12


@pytest.mark.asyncio
async def test_switch_goals_and_cancel(catalog):
    from app.services.effective_profile_service import EffectiveProfileService

    session, user, c = catalog
    events = await send(catalog, "我准备考研408，2027年计组强化")
    assert recommendation(events)["items"]
    assert "计算机考研408" in EffectiveProfileService(session).build(user)["learning_goals"]
    state = ConversationConstraintService(session).get(c).learning_need
    assert state.target_exam_year == 2027 and state.exam_subjects == [CO]
    await send(catalog, "我不考研了，想找工作")
    assert "计算机考研408" not in EffectiveProfileService(session).build(user)["learning_goals"]
    assert ConversationConstraintService(session).get(c).learning_need.exam_type is None


@pytest.mark.asyncio
async def test_ordinary_topic_or_small_list(catalog):
    session, _, c = catalog
    events = await send(catalog, "408全科只要两本，计网最弱")
    result = recommendation(events)
    assert len(result["items"]) == 2 and "未覆盖" in result["summary"]
    assert NET in result["items"][0]["matched_exam_subjects"]
    events = await send(catalog, "推荐Python基础教材")
    assert ConversationConstraintService(session).get(c).learning_need.exam_type is None
    assert "408" not in recommendation(events)["summary"]


def test_408_subject_exclusions_and_year():
    assert exam_intent("408全科，不要计网")["exam_subjects"] == [DS, CO, OS]
    assert exam_intent("408 OS 2023年版")["target_exam_year"] is None
    assert not exam_intent("我想学Python基础", exam_intent("408"))
    assert not exam_goal("我要找408书单")


@pytest.mark.asyncio
async def test_disabled_keeps_legacy_route(catalog, monkeypatch):
    monkeypatch.setattr(get_settings(), "exam408_enabled", False)
    session, user, c = catalog
    library = LocalLibraryAdapter(session)
    calls = []

    def search(*args, **kwargs):
        calls.append(kwargs)
        return []

    monkeypatch.setattr(library, "search_candidates", search)
    svc = RecommendationService(session, library=library, llm=SimpleNamespace(available=False))
    r = await svc.recommend(user=user, conversation_id=c.id, query="408 计组专项")
    assert calls and "exam_subjects" not in calls[0]
    assert "408" not in r.summary and exam_goal("我准备考研408") is None


@pytest.mark.asyncio
async def test_only_past_questions_needs_evidence_and_topic(catalog):
    session, user, c = catalog
    b = session.scalar(select(Book).where(Book.title == "考研真题解析"))
    b.title = "专项汇编"
    b.description = "本书不含真题"
    session.commit()
    svc = RecommendationService(session, llm=SimpleNamespace(available=False))

    async def run():
        return await svc.recommend(user=user, conversation_id=c.id, query="408 OS 只看死锁真题")

    assert not (await run()).items
    b.description = "操作系统历年真题"
    session.commit()
    assert not (await run()).items
    b.toc = "第三章 死锁"
    session.commit()
    assert [x.book_id for x in (await run()).items] == [b.id]
