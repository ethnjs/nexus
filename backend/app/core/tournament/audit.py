"""
Per-tournament audit log — records who did what, to what, when. Not
cross-tournament, not chapter-wide (tournaments don't live inside chapters).
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models.models import AuditLogEntry, User

# ---------------------------------------------------------------------------
# Action constants
# ---------------------------------------------------------------------------
ROLE_CREATED = "role_created"
ROLE_UPDATED = "role_updated"
ROLE_DELETED = "role_deleted"
JOIN_CODE_CREATED = "join_code_created"
JOIN_CODE_UPDATED = "join_code_updated"
JOIN_CODE_DEACTIVATED = "join_code_deactivated"
INVITE_EMAIL_SENT = "invite_email_sent"
TOURNAMENT_UPDATED = "tournament_updated"
TOURNAMENT_VERIFIED = "tournament_verified"
TOURNAMENT_REQUEST_CREATED = "tournament_request_created"
TOURNAMENT_REQUEST_DECLINED = "tournament_request_declined"
EMAIL_LIMIT_UPDATED = "email_limit_updated"
TOURNAMENT_ARCHIVED = "tournament_archived"
TOURNAMENT_UNARCHIVED = "tournament_unarchived"
OWNERSHIP_TRANSFERRED = "ownership_transferred"
TRACK_CREATED = "track_created"
TRACK_UPDATED = "track_updated"
# Track deletion is two-phase when shifts or form fields still point at the
# track: it's marked pending, then purged once the last one is repointed.
# Both transitions are logged because the second one happens as a side effect
# of an unrelated edit, with no TD action naming the track at all.
TRACK_DELETE_PENDING = "track_delete_pending"
TRACK_DELETE_CANCELLED = "track_delete_cancelled"
TRACK_PURGED = "track_purged"
EVENT_CREATED = "event_created"
EVENT_UPDATED = "event_updated"
EVENT_DELETED = "event_deleted"
SHIFT_CREATED = "shift_created"
SHIFT_UPDATED = "shift_updated"
SHIFT_DELETED = "shift_deleted"
ZONE_CREATED = "zone_created"
ZONE_UPDATED = "zone_updated"
ZONE_DELETED = "zone_deleted"
ASSIGNMENT_CREATED = "assignment_created"
ASSIGNMENT_UPDATED = "assignment_updated"
ASSIGNMENT_DELETED = "assignment_deleted"
BUILDING_CREATED = "building_created"
BUILDING_UPDATED = "building_updated"
BUILDING_DELETED = "building_deleted"
ROOM_CREATED = "room_created"
ROOM_UPDATED = "room_updated"
ROOM_DELETED = "room_deleted"
FORM_CREATED = "form_created"
FORM_UPDATED = "form_updated"
FORM_QUESTIONS_UPDATED = "form_questions_updated"
FORM_QUESTION_DELETED = "form_question_deleted"
FORM_DELETED = "form_deleted"
FORM_RESPONSE_SUBMITTED = "form_response_submitted"
FORM_RESPONSE_UPDATED = "form_response_updated"
FORM_RESPONSE_DELETED = "form_response_deleted"
ONBOARDING_FORM_ADDED = "onboarding_form_added"
ONBOARDING_FORM_REMOVED = "onboarding_form_removed"
ONBOARDING_REORDERED = "onboarding_reordered"
DISCORD_SERVER_LINKED = "discord_server_linked"
DISCORD_SERVER_UNLINKED = "discord_server_unlinked"
DISCORD_SETTINGS_UPDATED = "discord_settings_updated"
FORM_IMPORTED = "form_imported"
ACCOUNT_CREATED = "account_created"
MEMBER_JOINED = "member_joined"
MEMBER_ADDED = "member_added"
MEMBER_REMOVED = "member_removed"
MEMBER_LEFT = "member_left"
MEMBERSHIP_ACCEPTED = "membership_accepted"
MEMBERSHIP_DECLINED = "membership_declined"
MEMBER_DETAILS_UPDATED = "member_details_updated"
MEMBER_SWITCHED = "member_switched"
MEMBER_ROLES_UPDATED = "member_roles_updated"
MEMBER_INVITE_SENT = "member_invite_sent"
DATA_EXPORTED = "data_exported"

ALL_ACTIONS: list[str] = [
    ROLE_CREATED,
    ROLE_UPDATED,
    ROLE_DELETED,
    JOIN_CODE_CREATED,
    JOIN_CODE_UPDATED,
    JOIN_CODE_DEACTIVATED,
    INVITE_EMAIL_SENT,
    TOURNAMENT_UPDATED,
    TOURNAMENT_VERIFIED,
    TOURNAMENT_REQUEST_CREATED,
    TOURNAMENT_REQUEST_DECLINED,
    EMAIL_LIMIT_UPDATED,
    TOURNAMENT_ARCHIVED,
    TOURNAMENT_UNARCHIVED,
    OWNERSHIP_TRANSFERRED,
    TRACK_CREATED,
    TRACK_UPDATED,
    TRACK_DELETE_PENDING,
    TRACK_DELETE_CANCELLED,
    TRACK_PURGED,
    EVENT_CREATED,
    EVENT_UPDATED,
    EVENT_DELETED,
    SHIFT_CREATED,
    SHIFT_UPDATED,
    SHIFT_DELETED,
    ZONE_CREATED,
    ZONE_UPDATED,
    ZONE_DELETED,
    ASSIGNMENT_CREATED,
    ASSIGNMENT_UPDATED,
    ASSIGNMENT_DELETED,
    BUILDING_CREATED,
    BUILDING_UPDATED,
    BUILDING_DELETED,
    ROOM_CREATED,
    ROOM_UPDATED,
    ROOM_DELETED,
    FORM_CREATED,
    FORM_UPDATED,
    FORM_QUESTIONS_UPDATED,
    FORM_QUESTION_DELETED,
    FORM_DELETED,
    FORM_RESPONSE_SUBMITTED,
    FORM_RESPONSE_UPDATED,
    FORM_RESPONSE_DELETED,
    ONBOARDING_FORM_ADDED,
    ONBOARDING_FORM_REMOVED,
    ONBOARDING_REORDERED,
    DISCORD_SERVER_LINKED,
    DISCORD_SERVER_UNLINKED,
    DISCORD_SETTINGS_UPDATED,
    FORM_IMPORTED,
    ACCOUNT_CREATED,
    MEMBER_JOINED,
    MEMBER_ADDED,
    MEMBER_REMOVED,
    MEMBER_LEFT,
    MEMBERSHIP_ACCEPTED,
    MEMBERSHIP_DECLINED,
    MEMBER_DETAILS_UPDATED,
    MEMBER_SWITCHED,
    MEMBER_ROLES_UPDATED,
    MEMBER_INVITE_SENT,
    DATA_EXPORTED,
]


def changed_fields(before: dict, after: dict) -> list[dict]:
    """The fields of `after` that differ from `before`, in an entry's `changes` shape."""
    return [
        {"field": field, "old": before.get(field), "new": value}
        for field, value in after.items()
        if before.get(field) != value
    ]


# `json` stores these, but casting them to `jsonb`, as searching the log does, fails.
_NOT_JSONB = re.compile("[\x00\ud800-\udfff]")


def _jsonb_safe(value: Any) -> Any:
    if isinstance(value, str):
        return _NOT_JSONB.sub("", value)
    if isinstance(value, dict):
        return {key: _jsonb_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonb_safe(item) for item in value]
    return value


def delete_answer_edits(db: Session, user_id: int, tournament_id: int | None = None) -> None:
    """Deletes the entries holding the old and new form answers `user_id` gave, in one
    tournament or in all of them, for when their responses are deleted. Does not commit."""
    entries = delete(AuditLogEntry).where(
        AuditLogEntry.actor_id == user_id, AuditLogEntry.action == FORM_RESPONSE_UPDATED
    )
    if tournament_id is not None:
        entries = entries.where(AuditLogEntry.tournament_id == tournament_id)
    db.execute(entries)


def log_action(
    db: Session,
    tournament_id: int,
    actor_id: int | None,
    action: str,
    target_type: str | None = None,
    target_id: int | None = None,
    extra_data: dict | None = None,
) -> AuditLogEntry:
    """Records an audit log entry, copying the actor's current name and email
    onto it. Does not commit."""
    actor = db.get(User, actor_id) if actor_id is not None else None
    actor_name = f"{actor.first_name or ''} {actor.last_name or ''}".strip() if actor else ""
    entry = AuditLogEntry(
        tournament_id=tournament_id,
        actor_id=actor_id,
        actor_name=actor_name or None,
        actor_email=actor.email if actor else None,
        action=action,
        target_type=target_type,
        target_id=target_id,
        extra_data=_jsonb_safe(extra_data),
    )
    db.add(entry)
    return entry
