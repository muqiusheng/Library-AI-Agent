from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.content_orientation import ContentOrientation


class HoldingCard(BaseModel):
    id: UUID
    call_number: str | None
    collection_location: str | None
    current_location: str | None
    shelf_number: str | None
    book_status: str
    circulation_status: str


class ScoreBreakdown(BaseModel):
    goal: float
    difficulty: float
    major: float
    interest: float
    semantic: float
    availability: float
    orientation: float | None = None


class RecommendationCard(BaseModel):
    book_id: UUID
    title: str
    purpose_tags: list[str] = Field(default_factory=list)
    exam_subjects: list[str] = Field(default_factory=list)
    matched_exam_subjects: list[str] = Field(default_factory=list)
    matched_purposes: list[str] = Field(default_factory=list)
    exam_year: int | None = None
    edition_no: int | None = None
    target_exam_year: int | None = None
    responsible_person: str | None
    isbn: str | None
    publisher: str | None
    publication_year: int | None
    description: str | None
    cover_url: str | None = None
    content_orientation: ContentOrientation | None = None
    topics: list[str]
    difficulty: str
    learning_stage: str
    total_score: float
    scores: ScoreBreakdown
    reason: str
    holdings_count: int
    available_count: int
    holdings: list[HoldingCard]


class RecommendationSetRead(BaseModel):
    id: UUID
    query: str
    summary: str
    created_at: datetime
    items: list[RecommendationCard]


class RefineRequest(BaseModel):
    instruction: str
    only_available: bool | None = None
