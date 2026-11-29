from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class LibraryReaderBinding(TimestampMixin, Base):
    __tablename__ = "library_reader_bindings"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    reader_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    # Recording an identifier is not proof of ownership. A future school verifier sets this.
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LibraryLoan(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "library_loans"
    __table_args__ = (
        UniqueConstraint("source", "source_record_id"),
        CheckConstraint("due_on >= borrowed_on", name="loan_due_date"),
        CheckConstraint(
            "returned_on IS NULL OR returned_on >= borrowed_on", name="loan_return_date"
        ),
        CheckConstraint("renewal_count >= 0", name="loan_renewals"),
        Index("ix_library_loans_user_due", "user_id", "due_on"),
        Index(
            "uq_library_loans_local_active_barcode",
            "barcode",
            unique=True,
            postgresql_where=text("source = 'local' AND returned_on IS NULL"),
            sqlite_where=text("source = 'local' AND returned_on IS NULL"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(64), default="local", nullable=False)
    source_record_id: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    author: Mapped[str | None] = mapped_column(String(255))
    barcode: Mapped[str] = mapped_column(String(128), nullable=False)
    borrowed_on: Mapped[date] = mapped_column(Date, nullable=False)
    due_on: Mapped[date] = mapped_column(Date, nullable=False)
    returned_on: Mapped[date | None] = mapped_column(Date)
    collection_location: Mapped[str | None] = mapped_column(String(255))
    renewal_count: Mapped[int] = mapped_column(default=0, nullable=False)
    recorded_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
