from __future__ import annotations

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Text, cast, func
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.orm import Query as SAQuery
from sqlalchemy.orm import Session, aliased

from app.api.routes.tournament.audit import TimeZone, _filter_param
from app.core.auth import get_current_session, get_current_user, require_admin
from app.core.filter_conditions import validate_filter
from app.core.security_log import full_name
from app.core.tournament.audit_filters import ACTIVITY_FILTER_KEYS, audit_filter_clause
from app.db.session import get_db
from app.models.models import User, UserAuditEntry, UserSession
from app.schemas.security_log import (
    AdminSecurityLogEntry,
    AdminSecurityLogPage,
    MySecurityLogEntry,
    MySecurityLogPage,
)
from app.schemas.tournament.display_config import FilterGroup

router = APIRouter(tags=["users"])


def _page(
    query: SAQuery[UserAuditEntry], limit: int, before_id: int | None
) -> tuple[list[UserAuditEntry], int | None]:
    """The newest `limit` entries older than `before_id`, and the next page's cursor."""
    if before_id is not None:
        query = query.filter(UserAuditEntry.id < before_id)
    rows = query.order_by(UserAuditEntry.id.desc()).limit(limit + 1).all()
    return rows[:limit], rows[limit - 1].id if len(rows) > limit else None


@router.get("/users/me/security-log/", response_model=MySecurityLogPage)
def list_my_security_log(
    limit: int = Query(default=10, ge=1, le=100),
    before_id: int | None = Query(default=None),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
):
    """Sign-ins and security changes on the current user's account, newest first."""
    entries, next_before_id = _page(
        db.query(UserAuditEntry).filter(UserAuditEntry.user_id == user.id), limit, before_id
    )
    items = [
        MySecurityLogEntry(
            id=entry.id,
            action=entry.action,
            extra_data=entry.extra_data,
            by_admin=entry.by_admin,
            # An admin's own, which users don't see.
            ip_address=None if entry.by_admin else entry.ip_address,
            user_agent=None if entry.by_admin else entry.user_agent,
            is_current=entry.session_id == session.id,
            created_at=entry.created_at,
        )
        for entry in entries
    ]
    return MySecurityLogPage(items=items, next_before_id=next_before_id)


@router.get("/admin/security-log/", response_model=AdminSecurityLogPage)
def list_security_log(
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=255),
    filter: FilterGroup | None = Depends(_filter_param),
    time_zone: TimeZone = "UTC",
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """
    Every account's sign-ins and security changes, newest first, including deleted accounts'.
    Admin only. An admin's action includes their IP address and browser; a user's own never does.
    `q` matches the names and emails of the user and whoever acted, and the details.
    `filter` takes `action`, `person` (the id of whoever acted), and `date`.
    """
    query = db.query(UserAuditEntry)
    if filter is not None:
        validate_filter(filter, ACTIVITY_FILTER_KEYS)
        columns = {
            "action": UserAuditEntry.action,
            "person": UserAuditEntry.actor_id,
            "date": UserAuditEntry.created_at,
        }
        clause = audit_filter_clause(filter, columns, ZoneInfo(time_zone))
        if clause is not None:
            query = query.filter(clause)
    if q:
        owner, actor = aliased(User), aliased(User)
        details = func.jsonb_path_query_array(
            cast(UserAuditEntry.extra_data, JSONB),
            cast('$.* ? (@.type() == "string")', JSONPATH),
        )
        text = func.concat_ws(
            " ",
            owner.first_name,
            owner.last_name,
            UserAuditEntry.user_name,
            UserAuditEntry.user_email,
            actor.first_name,
            actor.last_name,
            UserAuditEntry.actor_name,
            UserAuditEntry.actor_email,
            cast(details, Text),
        )
        query = (
            query.outerjoin(owner, UserAuditEntry.user_id == owner.id)
            .outerjoin(actor, UserAuditEntry.actor_id == actor.id)
            .filter(*(text.icontains(word, autoescape=True) for word in q.split()))
        )

    entries, next_before_id = _page(query, limit, before_id)
    ids = {id_ for entry in entries for id_ in (entry.user_id, entry.actor_id) if id_ is not None}
    # Someone who just signed up had no name yet, so the current one comes first.
    names = {user.id: full_name(user) for user in db.query(User).filter(User.id.in_(ids))}

    def name(user_id: int | None, copied: str | None) -> str | None:
        return (names.get(user_id) if user_id is not None else None) or copied

    items = [
        AdminSecurityLogEntry(
            id=entry.id,
            action=entry.action,
            extra_data=entry.extra_data,
            user_id=entry.user_id,
            user_name=name(entry.user_id, entry.user_name),
            user_email=entry.user_email,
            actor_id=entry.actor_id,
            actor_name=name(entry.actor_id, entry.actor_name),
            actor_email=entry.actor_email,
            by_admin=entry.by_admin,
            # A user's own, which admins don't see.
            ip_address=entry.ip_address if entry.by_admin else None,
            user_agent=entry.user_agent if entry.by_admin else None,
            created_at=entry.created_at,
        )
        for entry in entries
    ]
    return AdminSecurityLogPage(items=items, next_before_id=next_before_id)
