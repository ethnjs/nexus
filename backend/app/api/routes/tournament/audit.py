from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import AfterValidator, ValidationError
from sqlalchemy import (
    ColumnElement,
    TableValuedAlias,
    Text,
    and_,
    case,
    cast,
    column,
    func,
    literal,
    select,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.orm import Query as SAQuery
from sqlalchemy.orm import Session

from app.core.filter_conditions import validate_filter
from app.core.tournament.audit import (
    DATA_EXPORTED,
    INVITE_EMAIL_SENT,
    MEMBER_INVITE_SENT,
    log_action,
)
from app.core.tournament.audit_filters import (
    ACTIVITY_FILTER_KEYS,
    EMAIL_FILTER_KEYS,
    FilterColumns,
    audit_filter_clause,
)
from app.core.tournament.memberships import resolve_person_refs
from app.core.tournament.permissions import MANAGE_MEMBERS, MANAGE_TOURNAMENT, require_permission
from app.db.session import get_db
from app.models.models import AuditLogEntry, OutboxEmail, TournamentRole, User
from app.schemas.tournament.audit import (
    AuditLogActor,
    AuditLogEntryRead,
    AuditLogPage,
    DataExportLog,
    TournamentEmailPage,
    TournamentEmailRead,
)
from app.schemas.tournament.display_config import FilterGroup
from app.schemas.tournament.role import RoleRead

router = APIRouter(prefix="/tournaments/{tournament_id}/audit-log", tags=["tournaments"])


def _known_zone(name: str) -> str:
    if name not in available_timezones():
        raise ValueError("Unknown time zone")
    return name


# Whose midnight a filter's days start at. `Query` goes in here because, as a parameter's
# default, it makes FastAPI drop the validator.
TimeZone = Annotated[str, AfterValidator(_known_zone), Query()]


def _filter_param(
    filter: str | None = Query(default=None, description="A FilterGroup, as JSON"),
) -> FilterGroup | None:
    if filter is None:
        return None
    try:
        return FilterGroup.model_validate_json(filter)
    except ValidationError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Malformed filter"
        ) from None


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/audit-log/actors/ — distinct actors who
# have logged entries in this tournament, most-active first. Feeds the
# "Filter by User" dropdown. manage_tournament only — deliberately not
# folded into members/ (gated manage_members, a different
# permission, and "who's in the log" isn't "who's a member" anyway).
# ---------------------------------------------------------------------------
@router.get("/actors/", response_model=list[AuditLogActor])
def list_audit_log_actors(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
):
    rows = (
        db.query(AuditLogEntry.actor_id, func.count(AuditLogEntry.id).label("count"))
        # A deleted actor can't be filtered on (actor_id is a user id), so
        # their entries show in the log but not in this dropdown.
        .filter(AuditLogEntry.tournament_id == tournament_id, AuditLogEntry.actor_id.isnot(None))
        .group_by(AuditLogEntry.actor_id)
        .order_by(func.count(AuditLogEntry.id).desc())
        .all()
    )

    actors = resolve_person_refs(db, tournament_id, {actor_id for actor_id, _ in rows})
    return [AuditLogActor(actor=actors[actor_id], count=count) for actor_id, count in rows]


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/audit-log/ — list audit log entries, newest first. manage_tournament only.
#
# Keyset-paginated on id (insert-order, monotonic PK) rather than offset —
# stays fast at any table size since it's an indexed WHERE id < before_id
# rather than a skip-N-rows scan. Pass the response's next_before_id back as
# ?before_id= to fetch the next page; null means no more results.
#
# Filters are ANDed together, all optional. An invite email batch shows once, on
# the page holding its newest entry, with every recipient (_merge_invite_batches).
# ---------------------------------------------------------------------------
@router.get("/", response_model=AuditLogPage)
def list_audit_log(
    tournament_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None),
    action: str | None = Query(default=None),
    target_type: str | None = Query(default=None),
    target_id: int | None = Query(default=None),
    actor_id: int | None = Query(default=None),
    filter: FilterGroup | None = Depends(_filter_param),
    time_zone: TimeZone = "UTC",
    q: str | None = Query(default=None, max_length=255),
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
):
    everything = db.query(AuditLogEntry).filter(AuditLogEntry.tournament_id == tournament_id)

    query = everything
    if action is not None:
        query = query.filter(AuditLogEntry.action == action)
    if target_type is not None:
        query = query.filter(AuditLogEntry.target_type == target_type)
    if target_id is not None:
        query = query.filter(AuditLogEntry.target_id == target_id)
    if actor_id is not None:
        query = query.filter(AuditLogEntry.actor_id == actor_id)
    if since is not None:
        query = query.filter(AuditLogEntry.created_at >= since)
    if until is not None:
        query = query.filter(AuditLogEntry.created_at <= until)
    if filter is not None:
        validate_filter(filter, ACTIVITY_FILTER_KEYS)
        columns = {
            "action": AuditLogEntry.action,
            "person": AuditLogEntry.actor_id,
            "date": AuditLogEntry.created_at,
        }
        clause = audit_filter_clause(filter, columns, ZoneInfo(time_zone))
        if clause is not None:
            query = query.filter(clause)
    if q:
        text = _entry_search_text()
        query = (
            query.outerjoin(User, AuditLogEntry.actor_id == User.id)
            .outerjoin(
                TournamentRole,
                and_(
                    AuditLogEntry.target_type == "role",
                    AuditLogEntry.target_id == TournamentRole.id,
                ),
            )
            # Each word on its own, since a name and its division are stored apart.
            .filter(*(text.icontains(word, autoescape=True) for word in q.split()))
        )

    next_before_id = before_id
    while True:
        # A page holding only a shown batch's older entries merges to nothing; skip past it.
        page = (
            query.filter(AuditLogEntry.id < next_before_id) if next_before_id is not None else query
        )
        items = page.order_by(AuditLogEntry.id.desc()).limit(limit).all()
        next_before_id = items[-1].id if len(items) == limit else None
        items, merged_extra = _merge_invite_batches(everything, query, items)
        if items or next_before_id is None:
            break

    actors = resolve_person_refs(db, tournament_id, {entry.actor_id for entry in items})

    role_ids = {
        entry.target_id
        for entry in items
        if entry.target_type == "role" and entry.target_id is not None
    }
    roles_by_id = (
        {
            role.id: RoleRead.model_validate(role)
            for role in db.query(TournamentRole).filter(TournamentRole.id.in_(role_ids)).all()
        }
        if role_ids
        else {}
    )

    entries = [
        AuditLogEntryRead(
            id=entry.id,
            tournament_id=entry.tournament_id,
            action=entry.action,
            target_type=entry.target_type,
            target_id=entry.target_id,
            extra_data=merged_extra.get(entry.id, entry.extra_data),
            created_at=entry.created_at,
            actor=actors[entry.actor_id],
            actor_name=entry.actor_name,
            actor_email=entry.actor_email,
            role=roles_by_id.get(entry.target_id) if entry.target_type == "role" else None,
        )
        for entry in items
    ]

    return {"items": entries, "next_before_id": next_before_id}


# Every string in an entry's extra_data but ids, dates, and codes the log words its own way.
_SEARCHED_EXTRA = """
$.** ? (
    @.type() == "object" && !(@.field like_regex "^(start|end|start_date|end_date)$")
).keyvalue() ? (
    !(@.key like_regex "^(field|kind|source|status|report|to|match|start|end|output|fields)$")
    && !(@.key like_regex "^(batch|message_id|form_id|guild_id)$")
    && !(@.key like_regex "^(response_ids|overwritten_response_ids)$")
).value[*] ? (
    @.type() == "string" && !(@ like_regex "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:")
)
"""


def _entry_search_text() -> ColumnElement[str]:
    """Who did it and the names its entry mentions, for a query joined to User and
    TournamentRole."""
    names = func.jsonb_path_query_array(
        cast(AuditLogEntry.extra_data, JSONB), cast(_SEARCHED_EXTRA, JSONPATH)
    )
    return func.concat_ws(
        " ",
        User.first_name,
        User.last_name,
        AuditLogEntry.actor_name,
        AuditLogEntry.actor_email,
        TournamentRole.label,
        cast(names, Text),
    )


def _invite_batch(entry: AuditLogEntry) -> str | None:
    if entry.action != INVITE_EMAIL_SENT or not entry.extra_data:
        return None
    return entry.extra_data.get("batch")


def _merge_invite_batches(
    everything: SAQuery[AuditLogEntry],
    filtered: SAQuery[AuditLogEntry],
    items: list[AuditLogEntry],
) -> tuple[list[AuditLogEntry], dict[int, dict[str, Any]]]:
    """The outbox logs one invite_email_sent entry per email, so one request's entries can
    span pages. Keeps each batch's newest entry (among those matching the filters), and
    returns its extra_data with every recipient of the batch, each with its own email's
    `report`, keyed by entry id."""
    batches = {batch for entry in items if (batch := _invite_batch(entry))}
    if not batches:
        return items, {}
    in_batches = and_(
        AuditLogEntry.action == INVITE_EMAIL_SENT,
        AuditLogEntry.extra_data["batch"].as_string().in_(batches),
    )
    rows = everything.filter(in_batches).order_by(AuditLogEntry.id.desc()).all()
    matching = {id_ for (id_,) in filtered.filter(in_batches).with_entities(AuditLogEntry.id)}
    newest: dict[str, int] = {}
    recipients: dict[str, list[Any]] = {}
    for row in rows:
        batch = _invite_batch(row)
        assert batch is not None and row.extra_data is not None
        if row.id in matching:
            newest.setdefault(batch, row.id)
        report = row.extra_data.get("report")
        recipients.setdefault(batch, []).extend(
            {**recipient, "report": report} if report else recipient
            for recipient in row.extra_data.get("recipients", [])
        )
    kept: list[AuditLogEntry] = []
    merged: dict[int, dict[str, Any]] = {}
    for entry in items:
        batch = _invite_batch(entry)
        if batch is None:
            kept.append(entry)
        elif newest[batch] == entry.id:
            assert entry.extra_data is not None
            kept.append(entry)
            merged[entry.id] = {**entry.extra_data, "recipients": recipients[batch]}
    return kept, merged


_EMAIL_ACTIONS = (INVITE_EMAIL_SENT, MEMBER_INVITE_SENT)


@router.get("/emails/", response_model=TournamentEmailPage)
def list_emails(
    tournament_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    before: str | None = Query(default=None, pattern=r"^(queued|sent):\d{1,18}$"),
    q: str | None = Query(default=None, max_length=255),
    filter: FilterGroup | None = Depends(_filter_param),
    time_zone: TimeZone = "UTC",
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
):
    """The invite and invitation emails the tournament has sent, one row per recipient: those
    still queued, then the rest newest first. `q` matches the recipient, the sender's name, and
    the invite or form. For the next page, pass `next_before` back as `before`."""
    queued_query = (
        db.query(OutboxEmail)
        .outerjoin(User, OutboxEmail.actor_id == User.id)
        .filter(
            OutboxEmail.tournament_id == tournament_id,
            OutboxEmail.status == "queued",
            OutboxEmail.audit["action"].as_string().in_(_EMAIL_ACTIONS),
        )
    )
    entry_query = db.query(AuditLogEntry).filter(
        AuditLogEntry.tournament_id == tournament_id,
        AuditLogEntry.action.in_(_EMAIL_ACTIONS),
    )
    if q:
        queued_text = _email_search_text(
            OutboxEmail.audit["extra_data"], OutboxEmail.to_email, User.first_name, User.last_name
        )
        addresses = func.jsonb_path_query_array(
            cast(AuditLogEntry.extra_data["recipients"], JSONB), cast("$[*].email", JSONPATH)
        )
        entry_text = _email_search_text(
            AuditLogEntry.extra_data, cast(addresses, Text), AuditLogEntry.actor_name
        )
        queued_query = queued_query.filter(queued_text.icontains(q, autoescape=True))
        entry_query = entry_query.filter(entry_text.icontains(q, autoescape=True))
    matching = None
    if filter is not None:
        validate_filter(filter, EMAIL_FILTER_KEYS)
        zone = ZoneInfo(time_zone)
        queued_clause = audit_filter_clause(filter, _QUEUED_COLUMNS, zone)
        if queued_clause is not None:
            queued_query = queued_query.filter(queued_clause)
        # By recipient, since an older entry's can each have their own status.
        recipient = _entry_recipients()
        entry_clause = audit_filter_clause(filter, _sent_columns(recipient.c.value), zone)
        if entry_clause is not None:
            matching = (
                select(AuditLogEntry.id, recipient.c.position)
                .join(recipient, true())
                .where(AuditLogEntry.tournament_id == tournament_id)
                .where(AuditLogEntry.action.in_(_EMAIL_ACTIONS), entry_clause)
            )
            entry_query = entry_query.filter(
                AuditLogEntry.id.in_(matching.with_only_columns(AuditLogEntry.id))
            )

    # Queued emails come first, so a "sent" cursor is already past them.
    phase, _, last_id = (before or "queued:").partition(":")
    queued: list[OutboxEmail] = []
    if phase == "queued":
        if last_id:
            queued_query = queued_query.filter(OutboxEmail.id < int(last_id))
        queued = queued_query.order_by(OutboxEmail.id.desc()).limit(limit + 1).all()
    else:
        # By time and not id alone: migration 09438f58a6be added entries for older emails.
        last_at = (
            db.query(AuditLogEntry.created_at)
            .filter(AuditLogEntry.id == int(last_id), AuditLogEntry.tournament_id == tournament_id)
            .scalar_subquery()
        )
        entry_query = entry_query.filter(
            tuple_(AuditLogEntry.created_at, AuditLogEntry.id) < tuple_(last_at, int(last_id))
        )
    entries = (
        entry_query.order_by(AuditLogEntry.created_at.desc(), AuditLogEntry.id.desc())
        .limit(limit + 1 - len(queued))
        .all()
    )
    next_before = None
    if len(queued) + len(entries) > limit:
        if entries:
            entries.pop()
        else:
            queued.pop()
        next_before = f"sent:{entries[-1].id}" if entries else f"queued:{queued[-1].id}"
    senders = resolve_person_refs(db, tournament_id, {row.actor_id for row in [*queued, *entries]})

    shown = None
    if matching is not None:
        on_page = matching.where(AuditLogEntry.id.in_([entry.id for entry in entries]))
        shown = {(entry_id, position) for entry_id, position in db.execute(on_page)}

    emails = []
    for row in queued:
        assert row.audit is not None
        extra = row.audit["extra_data"]
        emails.append(
            TournamentEmailRead(
                email=row.to_email,
                status="queued",
                sender=senders[row.actor_id],
                at=row.created_at,
                **_email_purpose(row.audit["action"], extra),
            )
        )
    for entry in entries:
        extra = entry.extra_data or {}
        # An invite entry from before the outbox lists every address of its request.
        recipients = extra.get("recipients", []) if entry.action == INVITE_EMAIL_SENT else [extra]
        for position, recipient in enumerate(recipients, start=1):
            if shown is not None and (entry.id, position) not in shown:
                continue
            emails.append(
                TournamentEmailRead(
                    email=recipient.get("email"),
                    status=_email_status(recipient["status"], extra.get("report")),
                    sender=senders[entry.actor_id],
                    sender_name=entry.actor_name,
                    at=entry.created_at,
                    **_email_purpose(entry.action, extra),
                )
            )
    return TournamentEmailPage(items=emails, next_before=next_before)


def _email_search_text(extra: Any, *columns: Any) -> ColumnElement[str]:
    """`columns` and the names in an email entry's `extra_data`, joined for a search."""
    keys = ("email", "name", "join_code", "label", "form_name")
    return func.concat_ws(" ", *columns, *(extra[key].as_string() for key in keys))


_QUEUED_COLUMNS: FilterColumns = {
    "status": literal("queued"),
    "purpose": case(
        (OutboxEmail.audit["action"].as_string() == INVITE_EMAIL_SENT, "join_code"),
        else_=OutboxEmail.audit["extra_data"]["source"].as_string(),
    ),
    "person": OutboxEmail.actor_id,
    "date": OutboxEmail.created_at,
}


def _entry_recipients() -> TableValuedAlias:
    """An email entry's recipients, each with its position: its `recipients`, or itself."""
    extra = cast(AuditLogEntry.extra_data, JSONB)
    return (
        func.jsonb_array_elements(func.coalesce(extra["recipients"], func.jsonb_build_array(extra)))
        .table_valued(column("value", JSONB), with_ordinality="position", name="recipient")
        .render_derived()
    )


def _sent_columns(recipient: ColumnElement[Any]) -> FilterColumns:
    """The Emails tab's filter fields for one of an entry's recipients, as _email_status and
    _email_purpose give them."""
    report = AuditLogEntry.extra_data["report"].as_string()
    return {
        "status": case(
            (report == "bounce", "bounced"),
            (report == "complaint", "complained"),
            else_=recipient["status"].as_string(),
        ),
        "purpose": case(
            (AuditLogEntry.action == INVITE_EMAIL_SENT, "join_code"),
            else_=AuditLogEntry.extra_data["source"].as_string(),
        ),
        "person": AuditLogEntry.actor_id,
        "date": AuditLogEntry.created_at,
    }


def _email_status(
    status: Literal["sent", "failed"], report: Literal["bounce", "complaint"] | None
) -> Literal["sent", "failed", "bounced", "complained"]:
    if report is None:
        return status
    return "bounced" if report == "bounce" else "complained"


def _email_purpose(action: str, extra: dict[str, Any]) -> dict[str, Any]:
    """The fields of TournamentEmailRead saying what an email was for and who it's to."""
    if action == INVITE_EMAIL_SENT:
        return {
            "purpose": "join_code",
            "join_code": extra.get("join_code"),
            "join_code_label": extra.get("label"),
        }
    return {
        "purpose": extra["source"],
        "name": extra.get("name"),
        "form_name": extra.get("form_name"),
    }


# Exports are built in the browser, which reports each one here after copying
# or downloading it. Gated like the roster fetch an export reads from.
@router.post("/exports/", status_code=status.HTTP_204_NO_CONTENT)
def log_data_export(
    tournament_id: int,
    body: DataExportLog,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    """Records in the tournament's audit log that the current user exported member data."""
    log_action(
        db,
        tournament_id,
        current_user.id,
        DATA_EXPORTED,
        extra_data=body.model_dump(exclude_none=True),
    )
    db.commit()
