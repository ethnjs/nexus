from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import false, func
from sqlalchemy.orm import Query, Session, selectinload

from app.models.models import MembershipPerson, TournamentMembership, User

# Safe at module scope where the tournament schemas aren't: person.py sits at
# the bottom of the import graph on purpose (see its docstring).
from app.schemas.person import PersonRefResponse, PersonRoleRead

if TYPE_CHECKING:
    # Annotations only. Every one of these is imported for real inside the
    # builder that uses it, because importing them here at runtime cycles:
    # schemas/tournament/membership.py -> schemas/tournament/role.py ->
    # core/tournament/permissions.py -> back to this module.
    from app.schemas.tournament.membership import (
        MembershipCustomAnswerRead,
        MembershipEventPreferenceRead,
        MembershipLunchRead,
    )
    from app.schemas.tournament.track import MembershipTrackStatusRead


def get_membership_by_user(
    db: Session, tournament_id: int, user_id: int, *options
) -> TournamentMembership | None:
    """
    Fetch a membership by (tournament_id, user_id) rather than by membership
    id — the .../members/me/ routes' lookup shape. Nullable, not a 404
    helper: callers that must 404 on a missing row do that themselves
    (get_my_membership's GET route instead synthesizes a response for the
    admin-without-a-row case).
    """
    query = db.query(TournamentMembership).filter(
        TournamentMembership.tournament_id == tournament_id,
        TournamentMembership.user_id == user_id,
    )
    if options:
        query = query.options(*options)
    return query.first()


def awaiting_memberships(db: Session, user: User) -> Query[TournamentMembership]:
    """Pending memberships with no account yet whose entered email is `user`'s verified one:
    where an import added them before they were linked. Accepting links one."""
    query = (
        db.query(TournamentMembership)
        .join(MembershipPerson, MembershipPerson.membership_id == TournamentMembership.id)
        .filter(
            TournamentMembership.user_id.is_(None),
            TournamentMembership.is_guest == False,  # noqa: E712
            func.lower(MembershipPerson.email) == user.email.lower(),
        )
    )
    return query if user.email_verified else query.filter(false())


def get_awaiting_membership(
    db: Session, tournament_id: int, user: User, *options
) -> TournamentMembership | None:
    return (
        awaiting_memberships(db, user)
        .filter(TournamentMembership.tournament_id == tournament_id)
        .options(*options)
        .first()
    )


def get_own_membership(
    db: Session, tournament_id: int, user: User, *options
) -> TournamentMembership | None:
    """`user`'s own membership: the one linked to their account, else the one awaiting them."""
    return get_membership_by_user(db, tournament_id, user.id, *options) or (
        get_awaiting_membership(db, tournament_id, user, *options)
    )


def resolve_person_refs(
    db: Session,
    tournament_id: int,
    user_ids: set[int | None],
) -> dict[int | None, PersonRefResponse]:
    """
    Resolve a batch of user ids to name-and-roles references, for any response
    that surfaces "who did this" — join-code creators, audit log actors, form
    authors.

    Returns one shape, not a union. It used to hand back a whole
    the whole roster for anyone with a membership, which meant every
    "invited by" line carried that person's email, phone, age flags, lunch
    choices and custom form answers — and their age flags never passed
    through gate_age_flags on the way. `roles=None` now carries the "no
    membership in this tournament" fact the bare-user branch used to.
    """
    memberships = (
        db.query(TournamentMembership)
        .options(
            selectinload(TournamentMembership.track_assignments),
            selectinload(TournamentMembership.user),
        )
        .filter(
            TournamentMembership.tournament_id == tournament_id,
            TournamentMembership.user_id.in_(user_ids),
        )
        .all()
    )
    resolved: dict[int | None, PersonRefResponse] = {}
    for m in memberships:
        assert m.user is not None
        resolved[m.user_id] = PersonRefResponse(
            user_id=m.user_id,
            membership_id=m.id,
            first_name=m.user.first_name,
            last_name=m.user.last_name,
            # m.roles is the distinct TournamentRole list now, not join rows.
            roles=[PersonRoleRead(id=r.id, label=r.label) for r in m.roles],
        )
    missing_ids = user_ids - resolved.keys()
    if missing_ids:
        users = db.query(User).filter(User.id.in_(missing_ids)).all()
        resolved.update(
            {
                u.id: PersonRefResponse(
                    user_id=u.id, first_name=u.first_name, last_name=u.last_name
                )
                for u in users
            }
        )
    # A null credit FK — the account was deleted. Keyed on None so callers
    # can index by the raw column value without special-casing it.
    if None in user_ids:
        resolved[None] = PersonRefResponse(user_id=None)
    return resolved


def has_any_membership(user: User, tournament_id: int, db: Session) -> bool:
    """Whether the user is a member of `tournament_id`; site admins always are."""
    if user.role == "admin":
        return True
    return get_own_membership(db, tournament_id, user) is not None


def gate_age_flags(membership: TournamentMembership | None, data: dict) -> dict:
    """Drops `is_over_18`/`is_over_21` from a serialized membership response
    dict unless the tournament collects that specific flag AND this
    membership has consented (`age_consented_at`). Omitted
    entirely rather than sent as `null` — a careless frontend reading
    `null` as "under 18" would be exactly backwards. Applies identically
    regardless of viewer permission: manage_members does not override a
    member's withheld consent, and a pending member's flags stay hidden even after consent."""
    consented = (
        membership is not None
        and membership.age_consented_at is not None
        and not membership.is_pending
    )
    tournament = membership.tournament if membership is not None else None
    if not (consented and tournament is not None and tournament.collect_is_over_18):
        data.pop("is_over_18", None)
    if not (consented and tournament is not None and tournament.collect_is_over_21):
        data.pop("is_over_21", None)
    return data


def get_custom_form_answers(
    db: Session, tournament_id: int, membership_id: int
) -> list[MembershipCustomAnswerRead]:
    return get_custom_form_answers_bulk(db, tournament_id, [membership_id]).get(membership_id, [])


def build_event_preferences(
    db: Session, membership: TournamentMembership
) -> list[MembershipEventPreferenceRead]:
    """This membership's event preferences, grouped by the *form option* they
    picked rather than the flat per-event rows the DB stores.

    Selecting one option writes one row per event it groups (see
    backend/docs/form-question-types-reference.md), so a "Test Review" option covering 21
    events reads back as 21 rows — unusable in a panel. This reverses that
    expansion by mapping each stored event id back to the option whose `value`
    list contains it, and returns one entry per option with its events nested.

    Options are matched against archived fields and archived options too, not
    just live ones: an answer given before the TD reworked the question still
    has to render. Anything matched that way is flagged `is_archived` so the
    UI can warn that the answer is out of date; an event matching no option at
    all falls back to a single-event group, also flagged."""
    from app.core.form.validation import EVENT_PREFERENCE_FIELD_KEY_PATTERN
    from app.models.models import Form, FormField
    from app.schemas.tournament.membership import (
        MembershipEventPreferenceEventRead,
        MembershipEventPreferenceOptionRead,
        MembershipEventPreferenceRead,
    )

    rows = membership.event_preferences
    if not rows:
        return []

    track_ids = {row.track_id for row in rows}
    fields = (
        db.query(FormField)
        .join(Form, FormField.form_id == Form.id)
        .filter(
            Form.owner_type == "tournament",
            Form.tournament_id == membership.tournament_id,
            FormField.field_key.in_({f"event_preference_{tid}" for tid in track_ids}),
        )
        # Forms may share the key, and only the first field's option claims
        # an event: live before archived, then oldest. The builder warns TDs
        # to group events the same way on every form.
        .order_by(FormField.is_archived, FormField.id)
        .all()
    )

    # (track id, event id) -> option details
    option_by_event: dict[tuple[int, int], dict] = {}
    for field in fields:
        if not EVENT_PREFERENCE_FIELD_KEY_PATTERN.match(field.field_key):
            continue
        key = int(field.field_key[len("event_preference_") :])
        for order, option in enumerate((field.config or {}).get("options", [])):
            value = option.get("value")
            if not isinstance(value, list):
                continue
            for event_id in value:
                option_by_event.setdefault(
                    (key, event_id),
                    {
                        "option_id": option.get("option_id"),
                        "label": option.get("label") or "",
                        "order": order,
                        "is_archived": bool(option.get("is_archived") or field.is_archived),
                    },
                )

    track_names = {row.track_id: row.track.name for row in rows}

    groups: list[MembershipEventPreferenceRead] = []
    # Ordered by track name, not id: the reader is looking at "Day 1" and
    # "Test Writing", and creation order means nothing to them.
    for key in sorted(track_ids, key=lambda t: track_names.get(t, "")):
        key_rows = sorted(
            (row for row in rows if row.track_id == key),
            key=lambda r: (r.rank is None, r.rank or 0, r.tournament_event_id),
        )

        # option_id is only unique within a field, and an orphan has none, so
        # the bucket key falls back to the event id to keep orphans separate.
        buckets: dict[object, dict] = {}
        for row in key_rows:
            event = MembershipEventPreferenceEventRead(
                id=row.tournament_event_id,
                name=row.tournament_event.display_name,
                division=row.tournament_event.division,
                rank=row.rank,
            )
            match = option_by_event.get((key, row.tournament_event_id))
            bucket_id = match["option_id"] if match else f"event:{row.tournament_event_id}"
            bucket = buckets.get(bucket_id)
            if bucket:
                bucket["events"].append(event)
                continue
            buckets[bucket_id] = {
                "option_id": match["option_id"] if match else None,
                # An orphan has no option to name it, so it labels itself.
                "label": match["label"] if match else (event.name or "Unknown event"),
                "order": match["order"]
                if match
                else len(option_by_event) + row.tournament_event_id,
                "is_archived": match["is_archived"] if match else True,
                "rank": row.rank,
                "events": [event],
            }

        groups.append(
            MembershipEventPreferenceRead(
                track_id=key,
                track_name=track_names[key],
                options=[
                    MembershipEventPreferenceOptionRead(
                        **{k: v for k, v in bucket.items() if k != "order"}
                    )
                    for bucket in sorted(
                        buckets.values(),
                        key=lambda b: (b["rank"] is None, b["rank"] or 0, b["order"]),
                    )
                ],
            )
        )
    return groups


def lunch_field_key(row) -> str:
    """The FormField key that produced one lunch row."""
    return f"lunch_{row.track_id}_{row.category}"


def lunch_question_types(db: Session, tournament_id: int, field_keys: set[str]) -> dict[str, str]:
    """field_key -> question_type for a tournament's lunch questions.

    Split out of build_lunch so a roster resolves the whole table's types in
    one query rather than one per member — the mapping is tournament-wide,
    nothing about it varies by membership.
    """
    from app.models.models import Form, FormField

    if not field_keys:
        return {}

    type_by_key: dict[str, str] = {}
    for field_key, question_type in (
        db.query(FormField.field_key, FormField.question_type)
        .join(Form, FormField.form_id == Form.id)
        .filter(
            Form.owner_type == "tournament",
            Form.tournament_id == tournament_id,
            FormField.field_key.in_(field_keys),
        )
        # Live fields first, then setdefault, so a live question wins over an
        # archived one sharing its key; question_type decides whether a row
        # renders as free text or a badge. Live fields on different forms can
        # share a key with different types, and the row doesn't record which
        # one wrote it, so the first live field wins.
        .order_by(FormField.is_archived, FormField.id)
    ):
        type_by_key.setdefault(field_key, question_type)
    return type_by_key


def build_lunch_rows(rows, type_by_key: dict[str, str]) -> list[MembershipLunchRead]:
    """Read shapes for lunch rows already in hand, given a resolved type map."""
    from app.schemas.tournament.membership import MembershipLunchRead

    return [
        MembershipLunchRead(
            track_id=row.track_id,
            track_name=row.track.name,
            category=row.category,
            value=row.value,
            question_type=type_by_key.get(lunch_field_key(row)),
        )
        for row in rows
    ]


def build_lunch(db: Session, membership: TournamentMembership) -> list[MembershipLunchRead]:
    """This membership's lunch rows, each carrying the question_type of the
    question that produced it.

    The row itself can't tell you: a typed short_text answer and a picked
    option both land in the same value/label columns. The type lives on the
    FormField whose field_key is `lunch_{track_id}_{category}`, so this maps
    rows back to fields by reconstructing that key. Archived fields count too
    — an answer given before the question was retired still has to render the
    way it was written."""
    rows = membership.lunch_selections
    if not rows:
        return []
    types = lunch_question_types(
        db,
        membership.tournament_id,
        {lunch_field_key(row) for row in rows},
    )
    return build_lunch_rows(rows, types)


PENDING_TRACK_STATUS = "pending"


def build_track_statuses(
    db: Session, membership: TournamentMembership
) -> list[MembershipTrackStatusRead]:
    """Every track this member could hold a status on, not just the ones they
    do — a track with no row reads as "pending" rather than being absent.

    Absence is ambiguous on its own: "hasn't answered yet" and "this track
    doesn't exist" look identical to a panel, so a coordinator can't tell who
    still owes an answer. Padding the list makes the gap explicit.

    A pending-delete track (is_archived) drops out entirely — rows and all.
    It used to mean "retired, but the history stays readable"; it now means
    the TD has asked for the track to go and it is waiting on a shift or form
    field to be repointed. Showing a member a status on a track that is on its
    way out invites them to act on it, and the row is about to be cascaded
    away regardless. Tournament settings is the one surface that still sees
    these, so the TD can restore one deleted by mistake.

    Display config filtering runs after this and keys off track_id, so a
    hidden track drops out whether or not it had a row."""
    from app.models.models import TournamentTrack
    from app.schemas.tournament.track import MembershipTrackStatusRead

    live_tracks = (
        db.query(TournamentTrack)
        .filter(
            TournamentTrack.tournament_id == membership.tournament_id,
            TournamentTrack.is_archived == False,
        )
        .all()
    )
    live_ids = {track.id for track in live_tracks}
    existing = {row.track_id: row for row in membership.track_statuses if row.track_id in live_ids}

    entries = [MembershipTrackStatusRead.from_row(row) for row in existing.values()] + [
        MembershipTrackStatusRead(
            track_id=track.id,
            name=track.name,
            is_archived=track.is_archived,
            status=PENDING_TRACK_STATUS,
        )
        for track in live_tracks
        if track.id not in existing
    ]
    return sorted(entries, key=lambda e: e.name)


def get_custom_form_answers_bulk(
    db: Session,
    tournament_id: int,
    membership_ids: list[int],
) -> dict[int, list[MembershipCustomAnswerRead]]:
    """Each membership's answers to non-reserved fields on the tournament's
    published forms, one per field_key: forms may share a key, and the latest
    answer wins. Reserved keys (availability_, lunch_, ...) are left out; they
    have their own structural fields. Memberships with no answers are absent.
    """
    from app.core.form.validation import TOURNAMENT_PRESET_FIELD_KEY_PATTERNS
    from app.models.models import Form, FormAnswer, FormField, FormResponse
    from app.schemas.form import GRID_QUESTION_TYPES
    from app.schemas.tournament.membership import GridRowRead, MembershipCustomAnswerRead

    if not membership_ids:
        return {}

    rows = (
        db.query(FormAnswer, FormField, Form, FormResponse.membership_id)
        .join(FormField, FormAnswer.field_id == FormField.id)
        .join(Form, FormField.form_id == Form.id)
        .join(FormResponse, FormAnswer.response_id == FormResponse.id)
        .filter(
            FormResponse.membership_id.in_(membership_ids),
            Form.tournament_id == tournament_id,
            Form.answers_show_on_members(),
        )
        .order_by(FormAnswer.answered_at)
        .all()
    )

    by_membership: dict[int, dict[str, MembershipCustomAnswerRead]] = {}
    for answer, field, form, membership_id in rows:
        assert membership_id is not None
        if field.saves_to_account or any(
            pattern.match(field.field_key) for pattern in TOURNAMENT_PRESET_FIELD_KEY_PATTERNS
        ):
            continue
        by_membership.setdefault(membership_id, {})[field.field_key] = MembershipCustomAnswerRead(
            form_title=form.title or form.name,
            field_label=field.label,
            field_key=field.field_key,
            question_type=field.question_type,
            value=answer.value,
            rows=[
                GridRowRead(option_id=row["option_id"], label=row["label"])
                for row in (field.config or {})["rows"]
            ]
            if field.question_type in GRID_QUESTION_TYPES
            else None,
        )
    return {membership_id: list(latest.values()) for membership_id, latest in by_membership.items()}


def onboarding_reads(
    db: Session, tournament_id: int, memberships: list, paths: dict | None = None
) -> list:
    """One MembershipOnboardingRead (or None) per membership, in order —
    shared by the roster and the detail route so both count the same way.
    Pass `paths` when the caller already has them."""
    from app.core.tournament.onboarding import onboarding_paths
    from app.schemas.tournament.membership import (
        MembershipOnboardingRead,
        MembershipOnboardingStepRead,
    )

    if paths is None:
        paths = onboarding_paths(db, tournament_id, [m.id for m in memberships])
    return [
        MembershipOnboardingRead(
            completed=sum(step.completed for step in path),
            total=len(path),
            steps=[MembershipOnboardingStepRead(**vars(step)) for step in path],
        )
        if (path := paths[m.id])
        else None
        for m in memberships
    ]


def enrich_built_groups(
    db: Session,
    tournament,
    requested,
    memberships: list,
    responses: list,
    *,
    onboarding_paths: dict | None = None,
) -> None:
    """Fills the roster's *built* field groups — the ones whose final value
    can't come off the ORM rows alone (see field_groups.FieldGroup.built).
    Everything else `fields` selects is loaded by field_groups.loader_options.

    Each group is resolved for the whole page in one query, never per
    membership. Mutates `responses` in place, positionally paired with
    `memberships`. Pass `onboarding_paths` when the caller already has them.
    """
    from app.core.tournament.field_groups import CUSTOM, EVENT_PREFS, LUNCH, ONBOARDING, wants

    if not memberships:
        return

    if wants(requested, ONBOARDING):
        for response, progress in zip(
            responses,
            onboarding_reads(db, tournament.id, memberships, onboarding_paths),
            strict=True,
        ):
            response.onboarding = progress

    if wants(requested, LUNCH):
        # The rows are already loaded (loader_options selectinloads them when
        # the group is wanted); only the question_type map needs fetching,
        # and it is tournament-wide rather than per member.
        keys = {
            lunch_field_key(row)
            for membership in memberships
            for row in membership.lunch_selections
        }
        types = lunch_question_types(db, tournament.id, keys)
        for membership, response in zip(memberships, responses, strict=True):
            response.lunch = build_lunch_rows(membership.lunch_selections, types)

    if wants(requested, CUSTOM):
        by_membership = get_custom_form_answers_bulk(
            db,
            tournament.id,
            [m.id for m in memberships],
        )
        for membership, response in zip(memberships, responses, strict=True):
            response.custom_responses = by_membership.get(membership.id, [])

    if wants(requested, EVENT_PREFS):
        # Still per membership: build_event_preferences reverses each answer
        # against the form options that produced it, and the reversal is
        # keyed by which questions that member actually answered. No client
        # asks a roster for this today; batch it if one starts.
        for membership, response in zip(memberships, responses, strict=True):
            response.event_preferences = build_event_preferences(db, membership)
