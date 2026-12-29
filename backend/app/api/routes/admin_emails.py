from __future__ import annotations

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.api.routes.tournament.audit import TimeZone, _filter_param
from app.core.auth import get_current_session, get_request_client, require_admin
from app.core.email_suppression import allow_email_again
from app.core.filter_conditions import validate_filter
from app.core.security_log import RequestClient, full_name
from app.core.tournament import tournament_display_name
from app.core.tournament.audit_filters import (
    ADMIN_EMAIL_FILTER_KEYS,
    FilterColumns,
    audit_filter_clause,
)
from app.core.tournament.email_quota import MAX_DAILY_EMAIL_LIMIT, account_usage
from app.db.session import get_db
from app.models.models import (
    EmailSuppression,
    OutboxEmail,
    Tournament,
    User,
    UserEmail,
    UserSession,
)
from app.schemas.admin_email import (
    AdminEmailPage,
    AdminEmailRead,
    AdminEmailUsageRead,
    BlockedEmailAccount,
    BlockedEmailPage,
    BlockedEmailRead,
)
from app.schemas.tournament.display_config import FilterGroup

router = APIRouter(prefix="/admin/emails", tags=["admin"])

_STATUS = case(
    (OutboxEmail.report == "bounce", "bounced"),
    (OutboxEmail.report == "complaint", "complained"),
    else_=OutboxEmail.status,
)
_FILTER_COLUMNS: FilterColumns = {
    "status": _STATUS,
    "kind": OutboxEmail.kind,
    "tournament": OutboxEmail.tournament_id,
    "person": OutboxEmail.actor_id,
    "date": OutboxEmail.created_at,
}


@router.get("/", response_model=AdminEmailPage)
def list_all_emails(
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=255),
    filter: FilterGroup | None = Depends(_filter_param),
    time_zone: TimeZone = "UTC",
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """
    Every email NEXUS has queued, one per recipient, newest first. Admin only. Emails are kept
    for 30 days after they're sent, skipped, or fail. `q` matches the recipient,
    subject, sender, tournament, and the invite or form. `filter` takes `status`, `kind`,
    `tournament` (an id), `person` (the sender's id), and `date`.
    """
    query = (
        db.query(OutboxEmail, _STATUS, User, Tournament)
        .outerjoin(User, OutboxEmail.actor_id == User.id)
        .outerjoin(Tournament, OutboxEmail.tournament_id == Tournament.id)
    )
    if before_id is not None:
        query = query.filter(OutboxEmail.id < before_id)
    if filter is not None:
        validate_filter(filter, ADMIN_EMAIL_FILTER_KEYS)
        clause = audit_filter_clause(filter, _FILTER_COLUMNS, ZoneInfo(time_zone))
        if clause is not None:
            query = query.filter(clause)
    if q:
        extra = OutboxEmail.audit["extra_data"]
        text = func.concat_ws(
            " ",
            OutboxEmail.to_email,
            OutboxEmail.subject,
            User.first_name,
            User.last_name,
            User.email,
            Tournament.name,
            Tournament.short_name,
            *(extra[key].as_string() for key in ("name", "join_code", "label", "form_name")),
        )
        query = query.filter(*(text.icontains(word, autoescape=True) for word in q.split()))

    rows = query.order_by(OutboxEmail.id.desc()).limit(limit + 1).all()
    items = []
    for row, email_status, sender, tournament in rows[:limit]:
        extra_data = row.audit["extra_data"] if row.audit is not None else {}
        items.append(
            AdminEmailRead(
                id=row.id,
                email=row.to_email,
                name=extra_data.get("name"),
                subject=row.subject,
                kind=row.kind,
                status=email_status,
                error=row.last_error,
                created_at=row.created_at,
                finished_at=row.finished_at,
                announcement_id=row.announcement_id,
                tournament_id=row.tournament_id,
                tournament_name=tournament_display_name(tournament) if tournament else None,
                from_tournament=row.unsolicited and row.tournament_id is not None,
                sender_id=row.actor_id,
                sender_name=(full_name(sender) or sender.email) if sender else None,
                join_code=extra_data.get("join_code"),
                join_code_label=extra_data.get("label"),
                form_id=extra_data.get("form_id"),
                form_name=extra_data.get("form_name"),
            )
        )
    next_before_id = items[-1].id if len(rows) > limit else None
    return AdminEmailPage(items=items, next_before_id=next_before_id)


@router.get("/usage/", response_model=AdminEmailUsageRead)
def get_email_usage(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """How many emails NEXUS sent in the last 24 hours, across every tournament and account, out
    of the most it can. Admin only."""
    used, freed = account_usage(db)
    return AdminEmailUsageRead(
        limit=MAX_DAILY_EMAIL_LIMIT,
        used=used,
        next_freed_at=freed[0] if freed else None,
        next_freed_count=freed[1] if freed else 0,
    )


@router.get("/blocked/", response_model=BlockedEmailPage)
def list_blocked_emails(
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=255),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """
    Every address that bounced or reported NEXUS as spam, newest first, whether or not an account
    has it. Admin only. `q` matches the address and the account's name.
    """
    query = (
        db.query(EmailSuppression, User)
        .outerjoin(UserEmail, UserEmail.email == EmailSuppression.email)
        .outerjoin(User, UserEmail.user_id == User.id)
    )
    if before_id is not None:
        query = query.filter(EmailSuppression.id < before_id)
    if q:
        text = func.concat_ws(" ", EmailSuppression.email, User.first_name, User.last_name)
        query = query.filter(*(text.icontains(word, autoescape=True) for word in q.split()))
    rows = query.order_by(EmailSuppression.id.desc()).limit(limit + 1).all()
    items = [
        BlockedEmailRead(
            id=row.id,
            email=row.email,
            reason=row.reason,
            detail=row.detail,
            created_at=row.created_at,
            account=BlockedEmailAccount(id=user.id, name=full_name(user)) if user else None,
        )
        for row, user in rows[:limit]
    ]
    return BlockedEmailPage(items=items, next_before_id=items[-1].id if len(rows) > limit else None)


@router.delete(
    "/blocked/{blocked_id}/",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={502: {"description": "SES couldn't remove the address from its suppression list"}},
)
def allow_blocked_email(
    blocked_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
    session: UserSession = Depends(get_current_session),
    client: RequestClient = Depends(get_request_client),
):
    """
    Lets email reach an address again after a bounce or complaint, once it's confirmed to work.
    Admin only. Also removes it from the SES account suppression list, which would otherwise keep
    dropping it. If an account has the address, it stays unverified after a bounce until a code
    sent to it is entered. Does nothing if the address is already allowed.
    """
    suppression = db.get(EmailSuppression, blocked_id)
    if suppression is not None:
        allow_email_again(db, suppression, client=client, session=session)
