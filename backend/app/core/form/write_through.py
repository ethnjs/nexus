"""Writes reserved-key answers through to their tables as deltas, so rows outside an answer's
scope are never touched; track status only upserts. Callers commit, in the answers' transaction.
See backend/docs/form-edit-lifecycle.md."""

from sqlalchemy.orm import Session

from app.core.form.validation import (
    AVAILABILITY_FIELD_KEY_PATTERN,
    EVENT_PREFERENCE_FIELD_KEY_PATTERN,
    LUNCH_FIELD_KEY_PATTERN,
    option_shift_ids,
    option_track_assignments,
    track_status_enabled,
)
from app.models.models import (
    FormField,
    FormResponse,
    TournamentMembership,
    TournamentMembershipAvailability,
    TournamentMembershipEventPreference,
    TournamentMembershipLunch,
    TournamentMembershipTrackStatus,
    TournamentShift,
)


def parse_lunch_field_key(field_key: str) -> tuple[int, str]:
    """Splits a key already matching LUNCH_FIELD_KEY_PATTERN into its track and category."""
    match = LUNCH_FIELD_KEY_PATTERN.match(field_key)
    assert match is not None
    return int(match.group(1)), match.group(2)


def parse_availability_field_key(field_key: str) -> int:
    """The track of a key already matching AVAILABILITY_FIELD_KEY_PATTERN."""
    match = AVAILABILITY_FIELD_KEY_PATTERN.match(field_key)
    assert match is not None
    return int(match.group(1))


def parse_event_preference_field_key(field_key: str) -> int:
    """The track of a key already matching EVENT_PREFERENCE_FIELD_KEY_PATTERN."""
    match = EVENT_PREFERENCE_FIELD_KEY_PATTERN.match(field_key)
    assert match is not None
    return int(match.group(1))


def shift_ids_on_tracks(db: Session, tournament_id: int, track_ids: set[int]) -> set[int]:
    """Every shift on the tracks, whether or not an availability option names it."""
    if not track_ids:
        return set()
    return {
        shift_id
        for (shift_id,) in db.query(TournamentShift.id).filter(
            TournamentShift.tournament_id == tournament_id,
            TournamentShift.track_id.in_(track_ids),
        )
    }


def sync_availability(
    db: Session, membership_id: int, selected_shift_ids: set[int], owned_shift_ids: set[int]
) -> None:
    """Changes only `owned_shift_ids`, every shift on the answered tracks. Scoping by track, not by
    the options, means a shift an option stops naming is still removed when unpicked."""
    existing_ids = {
        shift_id
        for (shift_id,) in db.query(TournamentMembershipAvailability.tournament_shift_id)
        .filter(TournamentMembershipAvailability.membership_id == membership_id)
        .all()
    }

    to_remove = (existing_ids & owned_shift_ids) - selected_shift_ids
    if to_remove:
        db.query(TournamentMembershipAvailability).filter(
            TournamentMembershipAvailability.membership_id == membership_id,
            TournamentMembershipAvailability.tournament_shift_id.in_(to_remove),
        ).delete(synchronize_session=False)

    for shift_id in selected_shift_ids - existing_ids:
        db.add(
            TournamentMembershipAvailability(
                membership_id=membership_id, tournament_shift_id=shift_id
            )
        )

    db.flush()


def sync_lunch(
    db: Session,
    membership_id: int,
    track_id: int,
    category: str,
    values: list[dict],
) -> None:
    """Diffs `values` (`{"value", "label"}` each) against this track and category's rows only."""
    existing_rows = (
        db.query(TournamentMembershipLunch)
        .filter(
            TournamentMembershipLunch.membership_id == membership_id,
            TournamentMembershipLunch.track_id == track_id,
            TournamentMembershipLunch.category == category,
        )
        .all()
    )
    existing_by_value = {row.value: row for row in existing_rows}
    incoming_by_value = {str(item["value"]): item for item in values}

    for value, row in existing_by_value.items():
        if value not in incoming_by_value:
            db.delete(row)

    for value in set(incoming_by_value) - set(existing_by_value):
        item = incoming_by_value[value]
        db.add(
            TournamentMembershipLunch(
                membership_id=membership_id,
                track_id=track_id,
                category=category,
                value=value,
                label=item["label"],
            )
        )

    db.flush()


def sync_event_preferences(
    db: Session,
    membership_id: int,
    track_id: int,
    items: list[dict],
) -> None:
    """Replaces this track's rows with `items` (`{"tournament_event_id", "rank"}` each), updating
    a kept event's rank in place. One question per track, so the latest submission wins."""
    existing_rows = (
        db.query(TournamentMembershipEventPreference)
        .filter(
            TournamentMembershipEventPreference.membership_id == membership_id,
            TournamentMembershipEventPreference.track_id == track_id,
        )
        .all()
    )
    existing_by_event = {row.tournament_event_id: row for row in existing_rows}
    incoming_by_event = {item["tournament_event_id"]: item for item in items}

    for event_id, row in existing_by_event.items():
        if event_id not in incoming_by_event:
            db.delete(row)
        elif row.rank != incoming_by_event[event_id]["rank"]:
            row.rank = incoming_by_event[event_id]["rank"]

    for event_id in set(incoming_by_event) - set(existing_by_event):
        item = incoming_by_event[event_id]
        db.add(
            TournamentMembershipEventPreference(
                membership_id=membership_id,
                track_id=track_id,
                tournament_event_id=event_id,
                rank=item["rank"],
            )
        )

    db.flush()


# ---------------------------------------------------------------------------
# answer -> rows
# ---------------------------------------------------------------------------


def lunch_values_from_answer(field, value) -> list[dict]:
    """One lunch answer as `{"value", "label"}` rows for sync_lunch. Blank free text gives no
    rows, so an erased answer reads as never answered."""
    from app.core.form.validation import LUNCH_FREE_TEXT_QUESTION_TYPES

    if field.question_type in LUNCH_FREE_TEXT_QUESTION_TYPES:
        text = value.strip() if isinstance(value, str) else ""
        return [{"value": text, "label": text}] if text else []

    options_by_id = {opt["option_id"]: opt for opt in (field.config or {}).get("options", [])}
    selected = value if isinstance(value, list) else ([value] if value else [])
    return [
        {"value": options_by_id[v]["value"], "label": options_by_id[v]["label"]}
        for v in selected
        if v in options_by_id
    ]


def event_preference_items_from_answer(field, value) -> list[dict]:
    """One event-preference answer as rows for sync_event_preferences, one per event an option
    groups: ranked_choice carries its ranks, a dropdown is rank 1, checkboxes are unranked."""
    options_by_id = {opt["option_id"]: opt for opt in (field.config or {}).get("options", [])}
    items: list[dict] = []

    if field.question_type == "ranked_choice":
        for rank, option_id in (value if isinstance(value, dict) else {}).items():
            option = options_by_id.get(option_id)
            if option is None:
                continue
            for event_id in option.get("value") or []:
                items.append({"tournament_event_id": event_id, "rank": int(rank)})
        return items

    # validate_event_preference_options keeps an event in one option, so picks never collide.
    rank = 1 if field.question_type == "single_select_dropdown" else None
    selected = value if isinstance(value, list) else ([value] if value else [])
    for option_id in selected:
        option = options_by_id.get(option_id)
        if option is None:
            continue
        for event_id in option.get("value") or []:
            items.append({"tournament_event_id": event_id, "rank": rank})
    return items


TRACK_STATUSES = ("interested", "confirmed", "declined")


def can_set_track_status(current: str | None, incoming: str) -> bool:
    """Whether a write may move a track from `current` to `incoming`: anything
    except `confirmed` back to `interested`. See backend/docs/track-status-rules.md."""
    return incoming != "interested" or current != "confirmed"


def sync_track_statuses(
    db: Session,
    membership_id: int,
    intended: dict[int, dict],
    response_id: str | None = None,
) -> None:
    """Upserts `intended` (track_id -> {"status", "field_id"}), silently skipping writes
    can_set_track_status refuses. Never deletes: every form's questions share these rows."""
    if not intended:
        return

    existing_by_track = {
        row.track_id: row
        for row in db.query(TournamentMembershipTrackStatus).filter(
            TournamentMembershipTrackStatus.membership_id == membership_id,
            TournamentMembershipTrackStatus.track_id.in_(intended),
        )
    }

    for track_id, write in intended.items():
        status = write["status"]
        row = existing_by_track.get(track_id)
        if not can_set_track_status(row.status if row else None, status):
            continue

        if row is None:
            db.add(
                TournamentMembershipTrackStatus(
                    membership_id=membership_id,
                    track_id=track_id,
                    status=status,
                    source_response_id=response_id,
                    source_field_id=write.get("field_id"),
                )
            )
        else:
            row.status = status
            row.source_response_id = response_id
            row.source_field_id = write.get("field_id")

    db.flush()


def write_through_reserved_fields(
    db: Session,
    membership: TournamentMembership,
    active_fields: list[FormField],
    answers_by_field: dict[str, object],
    response: FormResponse,
    track_scope_field_ids: set[str] | None = None,
) -> None:
    """Syncs every active reserved field, answered or not, so a blank one clears its rows.
    Availability syncs once across fields, since two questions on one track would undo each other.
    Only `track_scope_field_ids` (None for all) write track statuses, so a PATCH doesn't redo an
    untouched field's last-write-wins status."""
    availability_shift_ids: set[int] = set()
    availability_track_ids: set[int] = set()
    # Later fields overwrite earlier ones, so document order decides between two on one track.
    intended_track_statuses: dict[int, dict] = {}

    for field in active_fields:
        value = answers_by_field.get(field.id)
        selected = value if isinstance(value, list) else ([value] if value else [])
        options_by_id = {opt["option_id"]: opt for opt in (field.config or {}).get("options", [])}

        # Not an elif: an availability field can also set track statuses.
        in_track_scope = track_scope_field_ids is None or field.id in track_scope_field_ids
        if in_track_scope and track_status_enabled(field.field_key, field.config or {}):
            for option_id in selected:
                for assignment in option_track_assignments(options_by_id.get(option_id) or {}):
                    intended_track_statuses[assignment["id"]] = {
                        "status": assignment["status"],
                        "field_id": field.id,
                    }

        if AVAILABILITY_FIELD_KEY_PATTERN.match(field.field_key):
            # option_shift_ids, not `value`: an option with track statuses keeps them under a key.
            for option_id in selected:
                availability_shift_ids.update(option_shift_ids(options_by_id.get(option_id) or {}))
            availability_track_ids.add(parse_availability_field_key(field.field_key))
            continue

        if LUNCH_FIELD_KEY_PATTERN.match(field.field_key):
            lunch_track_id, category = parse_lunch_field_key(field.field_key)
            sync_lunch(
                db,
                membership.id,
                lunch_track_id,
                category,
                lunch_values_from_answer(field, value),
            )
            continue

        if EVENT_PREFERENCE_FIELD_KEY_PATTERN.match(field.field_key):
            sync_event_preferences(
                db,
                membership.id,
                parse_event_preference_field_key(field.field_key),
                event_preference_items_from_answer(field, value),
            )
            continue

    if availability_track_ids:
        sync_availability(
            db,
            membership.id,
            availability_shift_ids,
            shift_ids_on_tracks(db, membership.tournament_id, availability_track_ids),
        )

    sync_track_statuses(db, membership.id, intended_track_statuses, response.id)
