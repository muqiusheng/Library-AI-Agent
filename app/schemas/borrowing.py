from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class BorrowingRecord(BaseModel):
    id: str
    title: str
    author: str | None = None
    barcode: str | None = None
    borrowed_on: date
    due_on: date
    returned_on: date | None = None
    collection_location: str | None = None
    renewal_count: int = Field(default=0, ge=0)


class BorrowingOverview(BaseModel):
    connection_status: Literal["connected", "not_connected"]
    as_of: date
    due_soon_days: int = Field(default=7, ge=1)
    synced_at: datetime | None = None
    records: list[BorrowingRecord] = Field(default_factory=list)
