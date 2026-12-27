from __future__ import annotations

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.api.routes.tournament.audit import TimeZone, _filter_param
from app.core.auth import require_admin
from app.core.filter_conditions import validate_filter
from app.core.security_log import full_name
from app.core.tournament import tournament_display_name
from app.core.tournament.audit_filters import (
    ADMIN_EMAIL_FILTER_KEYS,
    FilterColumns,
    audit_filter_clause,
)
from app.db.session import get_db
from app.models.models import OutboxEmail, Tournament, User
from app.schemas.admin_email import AdminEmailPage, AdminEmailRead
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
    for row, status, sender, tournament in rows[:limit]:
        extra_data = row.audit["extra_data"] if row.audit is not None else {}
        items.append(
            AdminEmailRead(
                id=row.id,
                email=row.to_email,
                name=extra_data.get("name"),
                subject=row.subject,
                kind=row.kind,
                status=status,
                error=row.last_error,
                created_at=row.created_at,
                finished_at=row.finished_at,
                tournament_id=row.tournament_id,
                tournament_name=tournament_display_name(tournament) if tournament else None,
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
