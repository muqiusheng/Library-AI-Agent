from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import (
    Book,
    DataVersion,
    DataVersionStatus,
    Holding,
    LibraryLoan,
    LibraryReaderBinding,
    User,
)
from app.schemas.borrowing import (
    BorrowingOverview,
    BorrowingReader,
    BorrowingRecord,
    BorrowingStats,
    BorrowResult,
    LoanCreate,
    ManagedLoan,
    ManagedLoansPage,
    ReaderBindingRead,
)


def library_today() -> date:
    return datetime.now(timezone(timedelta(hours=8))).date()


class BorrowingService:
    """Local records only. School writes must go through the future school adapter."""

    def __init__(self, session: Session):
        self.session = session

    def borrow_holding(self, user_id: UUID, holding_id: UUID) -> BorrowResult:
        self.require_user(user_id)
        version = (
            select(DataVersion.id)
            .where(DataVersion.status == DataVersionStatus.PUBLISHED)
            .order_by(DataVersion.published_at.desc(), DataVersion.id)
            .limit(1)
            .scalar_subquery()
        )
        row = self.session.execute(
            select(Holding, Book)
            .join(Book, Book.id == Holding.book_id)
            .where(Holding.id == holding_id, Book.data_version_id == version)
            .with_for_update(of=Holding)
        ).one_or_none()
        if row is None:
            raise AppError(
                status_code=404, code="HOLDING_NOT_FOUND", message="该副本已不在当前馆藏中"
            )
        holding, book = row
        # The imported catalog has no standardized physical barcode. Keep a clearly
        # namespaced local copy ID; never pretend this is a school barcode.
        copy_id = f"local-holding:{holding.id}"
        existing = self.session.scalar(
            select(LibraryLoan).where(
                LibraryLoan.source == "local",
                LibraryLoan.barcode == copy_id,
                LibraryLoan.returned_on.is_(None),
            )
        )
        if existing is not None:
            if existing.user_id == user_id:
                return BorrowResult(
                    record=self.record(existing),
                    data_source="local",
                    message="你已借阅该副本，可在当前借阅中查看。",
                )
            raise AppError(
                status_code=409,
                code="COPY_ALREADY_BORROWED",
                message="该副本已有本地在借记录，请选择其他副本。",
            )
        if holding.book_status != "available" or holding.circulation_status != "lendable":
            raise AppError(
                status_code=409, code="HOLDING_NOT_AVAILABLE", message="该副本当前不可借阅"
            )
        today = library_today()
        # Use the same persistence/unique-copy constraint as administrator records.
        loan = self.create(
            LoanCreate(
                user_id=user_id,
                title=book.title,
                author=book.responsible_person,
                barcode=copy_id,
                borrowed_on=today,
                due_on=today + timedelta(days=get_settings().local_borrowing_days),
                collection_location=holding.collection_location,
            ),
            admin_id=None,
        )
        return BorrowResult(
            record=loan,
            data_source="local",
            message="本地借阅登记成功，实际取书请按图书馆流程办理。",
        )

    def binding(self, user_id: UUID) -> ReaderBindingRead | None:
        value = self.session.get(LibraryReaderBinding, user_id)
        if value is None:
            return None
        return ReaderBindingRead(
            reader_id=value.reader_id,
            status="verified" if value.verified_at else "pending_verification",
        )

    def renew_for_user(self, user_id: UUID, loan_id: UUID) -> BorrowResult:
        row = self.session.scalar(
            select(LibraryLoan)
            .where(
                LibraryLoan.id == loan_id,
                LibraryLoan.user_id == user_id,
                LibraryLoan.source == "local",
            )
            .with_for_update()
        )
        if row is None:
            raise AppError(status_code=404, code="LOAN_NOT_FOUND", message="本地借阅记录不存在")
        self.apply_renewal(row, max(row.due_on, library_today()) + timedelta(days=30))
        return BorrowResult(
            record=self.record(row),
            data_source="local",
            message=f"《{row.title}》续借成功，应还日期已延长至 {row.due_on}。本次续借机会已使用。",
        )

    def overview(self, user_id: UUID) -> BorrowingOverview:
        records = self.session.scalars(
            select(LibraryLoan)
            .where(LibraryLoan.user_id == user_id, LibraryLoan.source == "local")
            .order_by(LibraryLoan.due_on, LibraryLoan.id)
        ).all()
        return BorrowingOverview(
            connection_status="not_connected",
            data_source="local",
            as_of=library_today(),
            binding=self.binding(user_id),
            records=[self.record(row) for row in records],
        )

    @staticmethod
    def record(row: LibraryLoan) -> BorrowingRecord:
        holding_id = None
        if row.barcode.startswith("local-holding:"):
            try:
                holding_id = UUID(row.barcode.removeprefix("local-holding:"))
            except ValueError:
                pass
        return BorrowingRecord(
            id=str(row.id),
            title=row.title,
            author=row.author,
            barcode=row.barcode,
            borrowed_on=row.borrowed_on,
            due_on=row.due_on,
            returned_on=row.returned_on,
            collection_location=row.collection_location,
            renewal_count=row.renewal_count,
            source=row.source,
            holding_id=holding_id,
        )

    def require_user(self, user_id: UUID) -> User:
        user = self.session.get(User, user_id)
        if user is None or not user.is_active:
            raise AppError(status_code=404, code="READER_NOT_FOUND", message="读者不存在或已停用")
        return user

    def managed(self, row: LibraryLoan) -> ManagedLoan:
        user = self.session.get(User, row.user_id)
        assert user is not None
        return ManagedLoan(
            **self.record(row).model_dump(),
            user_id=user.id,
            student_no=user.student_no,
            display_name=user.display_name,
        )

    def readers(self, query: str) -> list[BorrowingReader]:
        statement = select(User).where(User.is_active.is_(True))
        if query:
            statement = statement.where(
                or_(
                    User.student_no.icontains(query, autoescape=True),
                    User.display_name.icontains(query, autoescape=True),
                )
            )
        return [
            BorrowingReader(
                user_id=user.id,
                student_no=user.student_no,
                display_name=user.display_name,
                binding=self.binding(user.id),
            )
            for user in self.session.scalars(statement.order_by(User.student_no).limit(20))
        ]

    def save_binding(self, user_id: UUID, reader_id: str) -> ReaderBindingRead:
        self.require_user(user_id)
        binding = self.session.get(LibraryReaderBinding, user_id)
        if binding is None:
            binding = LibraryReaderBinding(user_id=user_id, reader_id=reader_id)
            self.session.add(binding)
        elif binding.reader_id != reader_id:
            binding.reader_id = reader_id
            binding.verified_at = None
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise AppError(
                status_code=409, code="READER_ID_IN_USE", message="该读者编号已关联其他账号"
            ) from exc
        result = self.binding(user_id)
        assert result is not None
        return result

    def list_loans(
        self,
        query: str,
        state: str,
        page: int,
        page_size: int,
    ) -> ManagedLoansPage:
        statement = (
            select(LibraryLoan)
            .join(User, User.id == LibraryLoan.user_id)
            .where(LibraryLoan.source == "local")
        )
        if query:
            statement = statement.where(
                or_(
                    *[
                        column.icontains(query, autoescape=True)
                        for column in (
                            User.student_no,
                            User.display_name,
                            LibraryLoan.title,
                            LibraryLoan.barcode,
                        )
                    ]
                )
            )
        if state == "returned":
            statement = statement.where(LibraryLoan.returned_on.is_not(None))
        elif state in {"current", "overdue"}:
            statement = statement.where(LibraryLoan.returned_on.is_(None))
            if state == "overdue":
                statement = statement.where(LibraryLoan.due_on < library_today())
        total = self.session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        rows = self.session.scalars(
            statement.order_by(LibraryLoan.created_at.desc(), LibraryLoan.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return ManagedLoansPage(
            items=[self.managed(row) for row in rows], total=total, page=page, page_size=page_size
        )

    def create(self, payload: LoanCreate, admin_id: UUID | None) -> ManagedLoan:
        self.require_user(payload.user_id)
        if payload.borrowed_on > library_today():
            raise AppError(
                status_code=422, code="INVALID_LOAN_DATE", message="借阅日期不能晚于今天"
            )
        row = LibraryLoan(
            **payload.model_dump(),
            source="local",
            source_record_id=str(uuid4()),
            renewal_count=0,
            recorded_by=admin_id,
        )
        self.session.add(row)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise AppError(
                status_code=409,
                code="COPY_ALREADY_BORROWED",
                message="此条码已有未归还记录，请先核对归还情况",
            ) from exc
        return self.managed(row)

    def local_loan(self, loan_id: UUID) -> LibraryLoan:
        row = self.session.scalar(
            select(LibraryLoan)
            .where(LibraryLoan.id == loan_id, LibraryLoan.source == "local")
            .with_for_update()
        )
        if row is None:
            raise AppError(status_code=404, code="LOAN_NOT_FOUND", message="本地借阅记录不存在")
        return row

    def return_loan(self, loan_id: UUID, returned_on: date) -> ManagedLoan:
        row = self.local_loan(loan_id)
        if returned_on < row.borrowed_on or returned_on > library_today():
            raise AppError(
                status_code=422,
                code="INVALID_RETURN_DATE",
                message="归还日期应在借阅日期至今天之间",
            )
        if row.returned_on and row.returned_on != returned_on:
            raise AppError(
                status_code=409, code="LOAN_ALREADY_RETURNED", message="此记录已登记归还"
            )
        row.returned_on = returned_on
        self.session.commit()
        return self.managed(row)

    def renew(self, loan_id: UUID, due_on: date) -> ManagedLoan:
        row = self.local_loan(loan_id)
        if row.returned_on:
            raise AppError(
                status_code=409, code="LOAN_ALREADY_RETURNED", message="已归还记录不能续借"
            )
        if due_on == row.due_on:
            return self.managed(row)  # A retry must not count a second renewal.
        if row.renewal_count >= 1:
            raise AppError(
                status_code=409, code="RENEWAL_LIMIT_REACHED", message="每条借阅记录只能续借一次"
            )
        if due_on != max(row.due_on, library_today()) + timedelta(days=30):
            raise AppError(
                status_code=422,
                code="INVALID_RENEWAL_DATE",
                message="续借须延长 30 天；未逾期从原应还日计算，已逾期从今天计算",
            )
        self.apply_renewal(row, due_on)
        return self.managed(row)

    def apply_renewal(self, row: LibraryLoan, due_on: date) -> None:
        if row.returned_on:
            raise AppError(
                status_code=409, code="LOAN_ALREADY_RETURNED", message="已归还记录不能续借"
            )
        # The conditional update also enforces the limit for concurrent requests.
        renewed_id = self.session.scalar(
            update(LibraryLoan)
            .where(
                LibraryLoan.id == row.id,
                LibraryLoan.source == "local",
                LibraryLoan.returned_on.is_(None),
                LibraryLoan.renewal_count == 0,
            )
            .values(due_on=due_on, renewal_count=LibraryLoan.renewal_count + 1)
            .returning(LibraryLoan.id)
        )
        if renewed_id is None:
            raise AppError(
                status_code=409, code="RENEWAL_LIMIT_REACHED", message="每条借阅记录只能续借一次"
            )
        self.session.commit()

    def stats(self, from_date: date | None, to_date: date | None) -> BorrowingStats:
        if from_date and to_date and from_date > to_date:
            raise AppError(
                status_code=422, code="INVALID_DATE_RANGE", message="结束日期不能早于开始日期"
            )
        period = select(LibraryLoan).where(LibraryLoan.source == "local")
        if from_date:
            period = period.where(LibraryLoan.borrowed_on >= from_date)
        if to_date:
            period = period.where(LibraryLoan.borrowed_on <= to_date)
        subset = period.subquery()
        borrowed, borrowers, returned = self.session.execute(
            select(
                func.count(),
                func.count(func.distinct(subset.c.user_id)),
                func.count(case((subset.c.returned_on.is_not(None), 1))),
            ).select_from(subset)
        ).one()
        current, overdue = self.session.execute(
            select(
                func.count(),
                func.count(case((LibraryLoan.due_on < library_today(), 1))),
            ).where(LibraryLoan.source == "local", LibraryLoan.returned_on.is_(None))
        ).one()
        return BorrowingStats(
            as_of=library_today(),
            borrowed_count=borrowed,
            borrower_count=borrowers,
            returned_count=returned,
            current_count=current,
            overdue_count=overdue,
        )
