from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.db.models import User
from app.db.session import get_db
from app.schemas.borrowing import (
    BorrowingReader,
    BorrowingStats,
    LoanCreate,
    LoanRenew,
    LoanReturn,
    ManagedLoan,
    ManagedLoansPage,
    ReaderBindingRead,
    ReaderBindingWrite,
)
from app.schemas.common import ApiResponse, success_response
from app.services.borrowing_service import BorrowingService

router = APIRouter(prefix="/api/v1/admin/borrowing", tags=["admin-borrowing"])
Admin = Annotated[User, Depends(require_admin)]
Database = Annotated[Session, Depends(get_db)]


@router.get("/readers", response_model=ApiResponse[list[BorrowingReader]])
def readers(request: Request, _: Admin, session: Database, query: str = Query("", max_length=100)):
    return success_response(request.state.request_id, BorrowingService(session).readers(query))


@router.put("/readers/{user_id}/binding", response_model=ApiResponse[ReaderBindingRead])
def save_binding(
    user_id: UUID,
    payload: ReaderBindingWrite,
    request: Request,
    _: Admin,
    session: Database,
):
    return success_response(
        request.state.request_id, BorrowingService(session).save_binding(user_id, payload.reader_id)
    )


@router.get("/loans", response_model=ApiResponse[ManagedLoansPage])
def loans(
    request: Request,
    _: Admin,
    session: Database,
    query: str = Query("", max_length=100),
    state: Literal["all", "current", "overdue", "returned"] = "all",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return success_response(
        request.state.request_id,
        BorrowingService(session).list_loans(query, state, page, page_size),
    )


@router.post("/loans", response_model=ApiResponse[ManagedLoan], status_code=201)
def create_loan(payload: LoanCreate, request: Request, admin: Admin, session: Database):
    return success_response(
        request.state.request_id, BorrowingService(session).create(payload, admin.id)
    )


@router.post("/loans/{loan_id}/return", response_model=ApiResponse[ManagedLoan])
def return_loan(loan_id: UUID, payload: LoanReturn, request: Request, _: Admin, session: Database):
    return success_response(
        request.state.request_id,
        BorrowingService(session).return_loan(loan_id, payload.returned_on),
    )


@router.post("/loans/{loan_id}/renew", response_model=ApiResponse[ManagedLoan])
def renew_loan(loan_id: UUID, payload: LoanRenew, request: Request, _: Admin, session: Database):
    return success_response(
        request.state.request_id, BorrowingService(session).renew(loan_id, payload.due_on)
    )


@router.get("/stats", response_model=ApiResponse[BorrowingStats])
def stats(
    request: Request,
    _: Admin,
    session: Database,
    from_date: date | None = None,
    to_date: date | None = None,
):
    return success_response(
        request.state.request_id, BorrowingService(session).stats(from_date, to_date)
    )
