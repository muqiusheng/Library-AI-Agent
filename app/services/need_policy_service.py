"""Validate model decisions; use deterministic questions only as a fallback."""

from dataclasses import dataclass, field
from typing import Literal

from app.core.book_purposes import requested_book_purposes
from app.schemas.conversation import (
    ClarificationQuestion,
    ConstraintRead,
    ConstraintUpdate,
    LearningNeedState,
    NeedField,
    NeedScenario,
)

GENERIC_TOPICS = {"书", "图书", "好书", "推荐", "推荐几本书", "随便", "不限", "不知道"}
PROGRAMMING_TOPICS = ("数据挖掘", "机器学习", "深度学习", "人工智能", "数据分析", "python", "编程")


@dataclass
class NeedDecision:
    action: Literal["ask", "recommend", "refine", "relax", "cancel"]
    reason: str
    question_fields: list[NeedField] = field(default_factory=list)
    question: str | None = None
    suggested_changes: ConstraintUpdate | None = None
    questions: list[ClarificationQuestion] = field(default_factory=list)


class NeedPolicyService:
    @staticmethod
    def scenario(state: LearningNeedState) -> NeedScenario:
        if state.exam_type or any(
            label in (state.learning_goal or "") or label in (state.topic or "")
            for label in ("考研专项", "考研基础")
        ):
            return "exam"
        if state.scenario != "general":
            return state.scenario
        if not state.topic and not state.learning_goal:
            return "general"
        text = f"{state.topic or ''} {state.learning_goal or ''}".casefold()
        # An explicit task takes precedence over a subject or book-title keyword.
        purposes = requested_book_purposes(state.learning_goal or "") or requested_book_purposes(
            state.topic or ""
        )
        for scenario, labels in (
            ("exam", {"考试备考"}),
            ("research", {"项目实践", "学术工作支持"}),
            ("learning", {"课程学习", "工具查阅"}),
            ("interest", {"通识了解"}),
        ):
            if labels.intersection(purposes):
                return scenario
        for scenario, words in (
            ("exam", ("四六级",)),
            ("research", ("论文", "项目", "研究", "预测", "开发", "毕业设计")),
            ("interest", ("小说", "散文", "诗歌", "文学", "兴趣阅读")),
        ):
            if any(word in text for word in words):
                return scenario
        return "learning"

    def decide(
        self,
        state: LearningNeedState,
        *,
        direct: bool = False,
        cancel: bool = False,
        refine: bool = False,
        next_action: Literal["ask", "recommend"] | None = None,
        questions: list[ClarificationQuestion] | None = None,
    ) -> NeedDecision:
        if cancel:
            return NeedDecision("cancel", "user_cancelled")
        if refine:
            return NeedDecision("refine", "existing_list_adjustment")
        topic = (state.topic or "").strip().strip("。！？?! ")
        has_topic = bool(topic and topic not in GENERIC_TOPICS)
        if has_topic and (direct or state.stalled_rounds >= 2):
            return NeedDecision(
                "recommend",
                "user_requested_recommendation" if direct else "no_clarification_progress",
            )
        if next_action == "ask" and questions and not direct:
            asked_ids = {item.id for item in state.question_history} | set(state.asked_fields)
            asked_labels = {item.label.strip().rstrip("？?。 ") for item in state.question_history}
            selected = []
            for item in questions or []:
                if item.id in asked_ids or item.label.strip().rstrip("？?。 ") in asked_labels:
                    continue
                if item.id in state.answers or state.field_status.get(item.id, "unset") != "unset":
                    continue
                selected.append(item)
                asked_ids.add(item.id)
                asked_labels.add(item.label.strip().rstrip("？?。 "))
            if selected:
                return NeedDecision("ask", "model_selected_questions", questions=selected)
            if has_topic:
                return NeedDecision("recommend", "no_new_useful_question")
        if not has_topic:
            return NeedDecision("ask", "missing_topic", ["topic"])
        if direct:
            return NeedDecision("recommend", "user_requested_recommendation")
        if next_action == "recommend":
            return NeedDecision("recommend", "model_has_actionable_need")

        scenario = self.scenario(state)
        # A task and an explicit level are enough; optional style slots need not be filled.
        if state.learning_goal and (state.foundation or scenario == "interest"):
            return NeedDecision("recommend", "actionable_need")
        fields: list[NeedField] = ["learning_goal"]
        if scenario != "interest":
            fields.append("foundation")
        elif topic not in {"小说", "文学", "散文", "诗歌", "兴趣阅读"}:
            fields = []
        if scenario != "interest":
            fields.append("content_preference")
        if any(term in topic.casefold() for term in PROGRAMMING_TOPICS):
            fields.append("language_preference")
        if state.foundation and any(
            word in state.foundation for word in ("零基础", "没学过", "没有基础", "基础薄弱")
        ):
            fields.append("basics_preference")
        for name in fields:
            if state.field_status.get(name, "unset") == "unset" and name not in state.asked_fields:
                return NeedDecision("ask", "high_impact_missing_field", [name])
        return NeedDecision("recommend", "no_useful_question")

    @staticmethod
    def after_recommendation(
        constraints: ConstraintRead,
        stats: dict,
        *,
        has_items: bool,
    ) -> NeedDecision:
        if has_items:
            return NeedDecision("recommend", "results_available")
        # Only name a blocking condition when a real filter step emptied the pool.
        availability_blocked = any(
            step.get("id") == "availability"
            and step.get("applied")
            and step.get("before", 0) > 0
            and step.get("remaining") == 0
            for step in stats.get("steps", [])
        )
        if constraints.only_available and availability_blocked:
            return NeedDecision(
                "relax",
                "availability_removed_remaining_candidates",
                question="本轮剩余候选都因“只看可借”被筛除。是否取消这一限制，查看其他条件不变的书单？",
                suggested_changes=ConstraintUpdate(only_available=False),
            )
        return NeedDecision(
            "relax",
            "no_matching_candidates",
            question="本轮候选中暂未找到符合需求的图书。你可以补充具体用途，或说明希望调整哪项筛选条件。",
        )
