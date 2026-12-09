import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_conversation_memory import memory_session as memory_session

from app.api.v1.book_details import get_book_detail
from app.db.models import Book
from app.integrations.library.local import LocalLibraryAdapter
from app.pipelines.index import BookIndexService
from app.schemas.recommendation import ScoreBreakdown
from app.services.catalog_service import CatalogService
from app.services.reading_interest_service import ReadingInterestService
from app.services.recommendation_service import (
    RecommendationService,
    RerankItem,
    RerankOutput,
    ScoredBook,
)


def test_api_and_list_responses_expose_cover_url_and_detail_toc(memory_session) -> None:
    session, user, _ = memory_session
    book = session.scalar(select(Book).where(Book.title.like("Python%")))
    assert book is not None
    book.cover_url = "/api/v1/media/covers/testcover123.webp"
    book.toc = "第1章 Python 基础\n第2章 数据处理"
    session.commit()

    detail_resp = get_book_detail(
        book.id,
        SimpleNamespace(state=SimpleNamespace(request_id="test-req")),
        user,
        session,
    )
    assert detail_resp["success"] is True
    detail = detail_resp["data"]
    assert detail["cover_url"] == "/api/v1/media/covers/testcover123.webp"
    assert detail["toc"] == "第1章 Python 基础\n第2章 数据处理"

    catalog_result = CatalogService(session).search(book.title)
    assert catalog_result.items
    matched_catalog = next(item for item in catalog_result.items if item.book_id == str(book.id))
    assert matched_catalog.cover_url == "/api/v1/media/covers/testcover123.webp"
    assert not hasattr(matched_catalog, "toc")

    interest_item = ReadingInterestService.book_data(book)
    assert interest_item["cover_url"] == "/api/v1/media/covers/testcover123.webp"
    assert "toc" not in interest_item

    recommender = RecommendationService(
        session,
        library=SimpleNamespace(),
        llm=SimpleNamespace(available=False),
    )
    card = recommender._card(
        ScoredBook(
            book=book,
            scores=ScoreBreakdown(
                goal=80,
                difficulty=80,
                major=60,
                interest=60,
                semantic=70,
                availability=100,
            ),
            total=75,
            reason="测试理由",
        )
    )
    assert card.cover_url == "/api/v1/media/covers/testcover123.webp"
    assert not hasattr(card, "toc")


def test_index_document_appends_toc_summary_only_when_present() -> None:
    with_toc = Book(
        id=uuid4(),
        title="强化学习导论",
        description="介绍强化学习基础。",
        toc="前辅文\n第1章\u3000MDP 基础\t1\n1.7\u3000小结\t15\n第2章\u3000策略梯度\t16",
    )
    without_toc = Book(
        id=uuid4(),
        title="无目录图书",
        description="仅含简介。",
        toc=None,
    )

    doc_with = BookIndexService.document_for(with_toc)
    assert doc_with.splitlines()[-1].startswith("目录摘要：")
    summary_part = doc_with.splitlines()[-1].removeprefix("目录摘要：")
    assert len(summary_part) <= 300
    assert "第1章 MDP 基础" in summary_part
    assert "第2章 策略梯度" in summary_part
    assert "前辅文" not in summary_part
    assert "小结" not in summary_part

    doc_without = BookIndexService.document_for(without_toc)
    assert "目录摘要：" not in doc_without


def test_lexical_search_recalls_toc_only_match_after_title_match(memory_session) -> None:
    session, _, _ = memory_session
    books = list(session.scalars(select(Book)))[:2]
    toc_only_book, title_book = books[0], books[1]
    toc_only_book.title = "深度学习基础"
    toc_only_book.description = None
    toc_only_book.toc = "第1章 马尔可夫决策过程\t1\n第2章 策略梯度\t20"

    title_book.title = "马尔可夫决策过程导论"
    title_book.description = None
    title_book.toc = None
    session.commit()

    library = LocalLibraryAdapter(session, vector_store=SimpleNamespace(query=lambda **kw: []))
    results = library.search_candidates("马尔可夫决策过程", limit=10)
    ids = [book.id for book in results]

    assert title_book.id in ids
    assert toc_only_book.id in ids
    assert ids.index(title_book.id) < ids.index(toc_only_book.id)


def test_score_uses_toc_for_goal_and_prefers_description_evidence(memory_session) -> None:
    session, user, _ = memory_session
    service = RecommendationService(
        session,
        library=SimpleNamespace(),
        llm=SimpleNamespace(available=False),
    )

    toc_book = Book(
        id=uuid4(),
        title="人工智能原理",
        description=None,
        toc="第1章 深度强化学习\n第2章 实战项目开发",
        holdings=[],
        tags=[],
    )
    scored_toc = service._score(
        toc_book,
        "强化学习",
        user,
        purpose="完成实战项目",
    )
    assert scored_toc.scores.goal > 20
    assert "目录提到“" in scored_toc.reason

    both_book = Book(
        id=uuid4(),
        title="强化学习导论",
        description="包含丰富的项目案例分析。",
        toc="第1章 强化学习\n第2章 实战训练",
        holdings=[],
        tags=[],
    )
    scored_both = service._score(
        both_book,
        "强化学习",
        user,
        purpose="完成项目",
    )
    assert "简介提到“" in scored_both.reason
    assert "目录提到“" not in scored_both.reason


@pytest.mark.asyncio
async def test_rerank_includes_toc_excerpt_and_grounding_prompt() -> None:
    with_toc = ScoredBook(
        book=Book(
            id=uuid4(),
            title="强化学习指南",
            description="系统介绍强化学习。",
            toc="前辅文\n第1章 强化学习基础\t1\n第2章 DQN 算法\t20",
        ),
        scores=ScoreBreakdown(
            goal=85,
            difficulty=80,
            major=70,
            interest=70,
            semantic=80,
            availability=100,
        ),
        total=82,
        reason="初筛理由",
    )
    without_toc = ScoredBook(
        book=Book(
            id=uuid4(),
            title="机器学习基础",
            description="系统介绍机器学习。",
            toc=None,
        ),
        scores=ScoreBreakdown(
            goal=80,
            difficulty=80,
            major=70,
            interest=70,
            semantic=75,
            availability=100,
        ),
        total=78,
        reason="初筛理由",
    )

    provider = SimpleNamespace(
        available=True,
        structured=AsyncMock(
            return_value=RerankOutput(
                items=[
                    RerankItem(book_id=with_toc.book.id, rank=1, reason="目录覆盖 DQN 算法。"),
                ]
            )
        ),
    )
    service = RecommendationService(
        SimpleNamespace(),
        library=SimpleNamespace(),
        llm=provider,
    )

    result = await service._rerank("想学 DQN 强化学习", [with_toc, without_toc])

    messages, schema = provider.structured.call_args.args
    assert schema is RerankOutput
    system_prompt = messages[0]["content"]
    assert "toc_excerpt" in system_prompt
    assert "不能仅凭章节标题臆造" in system_prompt
    assert "不因此排除或扣分" in system_prompt

    payload = json.loads(messages[1]["content"].split("候选：", 1)[1])
    assert payload[0]["toc_excerpt"] == "第1章 强化学习基础；第2章 DQN 算法"
    assert payload[1]["toc_excerpt"] is None
    assert [item.book.id for item in result] == [with_toc.book.id]
    assert result[0].reason == "目录覆盖 DQN 算法。"
