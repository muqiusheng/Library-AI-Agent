from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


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
    source: str = "school"
    holding_id: UUID | None = None


class BorrowRequest(BaseModel):
    # User identity, book metadata and loan dates are always resolved server-side.
    model_config = ConfigDict(extra="forbid")
    holding_id: UUID


class BorrowResult(BaseModel):
    record: BorrowingRecord
    data_source: Literal["local", "school"]
    message: str


class ReaderBindingRead(BaseModel):
    reader_id: str
    status: Literal["pending_verification", "verified"]


class ReaderBindingWrite(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    reader_id: str = Field(min_length=1, max_length=128)


class LoanCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    user_id: UUID
    title: str = Field(min_length=1, max_length=500)
    author: str | None = Field(default=None, max_length=255)
    barcode: str = Field(min_length=1, max_length=128)
    borrowed_on: date
    due_on: date
    collection_location: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def validate_dates(self) -> "LoanCreate":
        if self.due_on < self.borrowed_on:
            raise ValueError("应还日期不能早于借阅日期")
        return self


class LoanReturn(BaseModel):
    returned_on: date


class LoanRenew(BaseModel):
    due_on: date


class ManagedLoan(BorrowingRecord):
    user_id: UUID
    student_no: str
    display_name: str | None


class BorrowingReader(BaseModel):
    user_id: UUID
    student_no: str
    display_name: str | None
    binding: ReaderBindingRead | None = None


class BorrowingStats(BaseModel):
    as_of: date
    borrowed_count: int
    borrower_count: int
    current_count: int
    overdue_count: int
    returned_count: int


class ManagedLoansPage(BaseModel):
    items: list[ManagedLoan]
    total: int
    page: int
    page_size: int


class BorrowingOverview(BaseModel):
    connection_status: Literal["connected", "not_connected"]
    as_of: date
    due_soon_days: int = Field(default=7, ge=1)
    synced_at: datetime | None = None
    records: list[BorrowingRecord] = Field(default_factory=list)
    data_source: Literal["local", "school", "none"] = "none"
    binding: ReaderBindingRead | None = None
