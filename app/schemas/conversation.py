from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator

from app.db.models.enums import MessageRole, MessageType


class ConversationCreate(BaseModel):
    title: str = Field(
        default="新会话",
        min_length=1,
        max_length=200,
    )


class ConversationUpdate(BaseModel):
    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
    )
    archived: bool | None = None


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None


NeedField = Literal[
    "exam_type",
    "exam_subjects",
    "preparation_stage",
    "weak_subjects",
    "target_exam_year",
    "topic",
    "learning_goal",
    "foundation",
    "basics_preference",
    "language_preference",
    "content_preference",
]

NeedScenario = Literal["general", "learning", "exam", "research", "interest"]
NeedStatus = Literal["unset", "confirmed", "any", "unknown", "skipped", "not_applicable"]
NEED_FIELDS: tuple[NeedField, ...] = (
    "exam_type",
    "exam_subjects",
    "preparation_stage",
    "weak_subjects",
    "target_exam_year",
    "topic",
    "learning_goal",
    "foundation",
    "basics_preference",
    "language_preference",
    "content_preference",
)
PREFERENCE_FIELDS: tuple[NeedField, ...] = (
    "basics_preference",
    "language_preference",
    "content_preference",
)


class ClarificationQuestion(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    label: str = Field(min_length=1, max_length=160)
    placeholder: str = Field(default="", max_length=240)
    target_field: Literal["learning_goal"] | None = None

    @property
    def updates_learning_goal(self) -> bool:
        # Preserve forms created before target_field was available.
        return self.target_field == "learning_goal" or self.id in {
            "learning_goal",
            "purpose",
            "book_purpose",
            "reading_purpose",
            "usage_purpose",
            "project_task",
            "reading_obstacle",
            "exam_scope",
        }


class ClarificationForm(BaseModel):
    id: UUID
    intro: str = Field(default="", max_length=2000)
    questions: list[ClarificationQuestion] = Field(min_length=1, max_length=3)
    can_recommend: bool = False


class ClarificationSubmission(BaseModel):
    form_id: UUID
    answers: dict[str, str] = Field(default_factory=dict, max_length=3)
    additional_notes: str = Field(default="", max_length=700)
    direct: bool = False

    @model_validator(mode="after")
    def validate_answers(self) -> "ClarificationSubmission":
        if any(len(value) > 700 for value in self.answers.values()):
            raise ValueError("每项回答最多 700 字")
        return self


class MessageCreate(BaseModel):
    content: str = Field(default="", max_length=4000)
    only_available: bool | None = None
    clarification_response: ClarificationSubmission | None = None

    @model_validator(mode="after")
    def require_message(self) -> "MessageCreate":
        if not self.content.strip() and self.clarification_response is None:
            raise ValueError("消息不能为空")
        return self


class NeedAnswer(BaseModel):
    label: str
    value: str = ""
    status: NeedStatus = "confirmed"


class ExamState(BaseModel):
    exam_type: Literal["408", "kaoyan_other"] | None = None
    exam_subjects: list[
        Literal["408-数据结构", "408-计算机组成原理", "408-操作系统", "408-计算机网络"]
    ] = Field(default_factory=list)
    preparation_stage: Literal["准备", "基础", "强化", "冲刺"] | None = None
    weak_subjects: list[
        Literal["408-数据结构", "408-计算机组成原理", "408-操作系统", "408-计算机网络"]
    ] = Field(default_factory=list)
    target_exam_year: int | None = Field(default=None, ge=2000, le=2099)


class LearningNeedState(ExamState):
    preferred_terms: list[str] = Field(default_factory=list, max_length=12)
    scenario: NeedScenario = "general"
    field_status: dict[NeedField, NeedStatus] = Field(default_factory=dict)
    topic: str | None = Field(default=None, max_length=4000)
    foundation: str | None = Field(default=None, max_length=1000)
    learning_goal: str | None = Field(
        default=None,
        max_length=8000,
    )
    basics_preference: Literal["first", "skip", "any"] | None = None

    language_preference: Literal["python", "non_python", "any", "not_applicable"] | None = None

    content_preference: Literal["theory", "practice", "balanced", "any"] | None = None
    orientation_required: bool = False

    pending_fields: list[NeedField] = Field(default_factory=list)
    asked_fields: list[NeedField] = Field(default_factory=list)

    clarification_rounds: int = Field(default=0, ge=0)
    pending_form: ClarificationForm | None = None
    question_history: list[ClarificationQuestion] = Field(default_factory=list)
    answers: dict[str, NeedAnswer] = Field(default_factory=dict)
    stalled_rounds: int = Field(default=0, ge=0)
    decision_reason: str = ""

    @model_validator(mode="after")
    def normalize_status(self) -> "LearningNeedState":
        # Old JSON states acquire statuses without changing their stored answers.
        for field in NEED_FIELDS:
            value = getattr(self, field)
            status = self.field_status.get(field, "unset")
            if value == "any" and field in PREFERENCE_FIELDS:
                status = "any"
            elif value == "not_applicable" and field == "language_preference":
                status = "not_applicable"
            elif value:
                status = "confirmed"
            elif status in {"confirmed", "any"} or (
                status == "not_applicable" and field in {"topic", "foundation"}
            ):
                status = "unset"
            self.field_status[field] = status
        return self


class ConstraintUpdate(BaseModel):
    only_available: bool | None = None

    difficulty: str | None = Field(
        default=None,
        pattern="^(beginner|intermediate|advanced)$",
    )

    excluded_terms: list[str] | None = Field(
        default=None,
        max_length=20,
    )


class ConstraintRead(BaseModel):
    only_available: bool = False
    difficulty: str | None = None
    excluded_terms: list[str] = Field(default_factory=list)

    learning_need: LearningNeedState = Field(default_factory=LearningNeedState)


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    role: MessageRole
    content: str
    message_type: MessageType
    structured_payload: dict[str, Any] | None
    created_at: datetime


class RecommendationRetry(BaseModel):
    stage: Literal["retrieving", "comparing", "generating"] = "retrieving"
    excluded_profile_keys: list[str] | None = Field(default=None, max_length=40)
    only_available: bool | None = None


class ConversationTask(BaseModel):
    pending_relaxation: ConstraintUpdate | None = None
    pending_profile_updates: list[dict[str, Any]] = Field(default_factory=list)
    pending_profile_request: str = ""
    topic: str = ""
    request: str = ""
    pending_question: str = ""
    excluded_book_ids: list[UUID] = Field(default_factory=list)
    focused_book_id: UUID | None = None

    @field_serializer("pending_relaxation")
    def serialize_relaxation(self, value: ConstraintUpdate | None) -> dict | None:
        # Persist the proposed patch, not defaults that could clear unrelated conditions.
        return value.model_dump(exclude_unset=True) if value is not None else None


class TurnResolution(BaseModel):
    action: Literal[
        "recommend",
        "refine",
        "explain",
        "availability",
        "chat",
        "clarify",
    ]
    topic: str = ""
    standalone_query: str = ""
    new_topic: bool = False
    need_changed: bool = False
    keep_constraints: bool = False
    target_rank: int | None = Field(default=None, ge=1)
    clarification: str = ""
    clarify_need: bool = False
    constraints: ConstraintUpdate = Field(default_factory=ConstraintUpdate)
