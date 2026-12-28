from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.phone import normalize_phone
from app.schemas.person import PersonRefResponse
from app.schemas.tournament.assignment import AssignmentRead
from app.schemas.tournament.display_config import FilterGroup
from app.schemas.tournament.role import MemberRoleRead
from app.schemas.tournament.track import MembershipTrackStatusRead
from app.schemas.user import STUDENT_STATUS, MemberUserRead, UserFullResponse

# What became of an invitation: in the outbox, or not sent because the address bounced or complained.
type InviteResult = Literal["queued", "undeliverable"]


class AgeDisclosureRequest(BaseModel):
    """POST .../members/me/age-disclosure/ — one answer covers both
    is_over_18 and is_over_21, there is no partial consent."""

    consent: bool


class AcceptInvitationRequest(BaseModel):
    """POST .../members/me/accept/. Accepting a tournament that collects an age flag needs
    `age_disclosure_consent`, as joining by code does."""

    age_disclosure_consent: bool = False


class MembershipPersonWrite(BaseModel):
    """What staff enter for a guest or pending member, replacing it whole."""

    model_config = ConfigDict(extra="forbid")

    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    # For a guest, only how staff reach them: it never links them to an account.
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=32)
    pronouns: str | None = Field(default=None, max_length=100)
    student_status: STUDENT_STATUS | None = None
    university_id: int | None = None
    employer: str | None = Field(default=None, max_length=255)
    year_level: int | None = Field(default=None, ge=1, le=10)
    major: str | None = Field(default=None, max_length=255)
    graduation_year: int | None = Field(default=None, ge=1900, le=2100)
    shirt_size: str | None = Field(default=None, max_length=16)
    dietary_restriction: str | None = Field(default=None, max_length=500)
    competition_experience: str | None = None
    volunteer_experience: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_null(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip() or None
        return v

    @field_validator("phone", mode="before")
    @classmethod
    def _normalize_phone(cls, v: str | None) -> str | None:
        return normalize_phone(v)

    @field_validator("email")
    @classmethod
    def _lower_email(cls, v: str | None) -> str | None:
        return v.lower() if v is not None else None

    @model_validator(mode="after")
    def _named(self) -> Self:
        if not (self.first_name or self.last_name or self.email):
            raise ValueError("Enter a name or an email.")
        return self


class GuestCreate(BaseModel):
    person: MembershipPersonWrite


class MembershipCoordinatorUpdate(BaseModel):
    """manage_members override: day-of notes, a guest's details, and switching a guest or
    pending member between the two."""

    notes: str | None = None
    person: MembershipPersonWrite | None = None
    is_guest: bool | None = None


class MemberInvitesCreate(BaseModel):
    membership_ids: list[int] = Field(min_length=1, max_length=1000)
    # Who besides pending members to invite, making them pending. `guest` leaves out the declined.
    include: list[Literal["guest", "declined"]] = []


class MemberInviteRead(BaseModel):
    membership_id: int
    # `recently_invited` is an invitation in the last 24 hours, or one still queued.
    result: (
        InviteResult
        | Literal["recently_invited", "not_pending", "cannot_invite", "outranked", "not_found"]
    )
    # Why, for `cannot_invite`: a guest without an email, say, or one who's also a member.
    detail: str | None = None


class MembersQuery(BaseModel):
    # The display_config surface to render for: drops hidden items and, when `fields` is
    # absent, decides which groups to load.
    surface: str | None = None
    # Omitted means everything, or what `surface` implies; [] means identity only.
    fields: list[str] | None = None
    filter: FilterGroup | None = None
    role_id: int | None = None
    exclude_role_id: int | None = None
    max_rank: int | None = None


class MembershipJoinCodeInfo(BaseModel):
    """Minimal join-code info embedded on a membership response — code/label
    plus who created it ("invited by"). Not the full JoinCodeResponse:
    app.schemas.join_code imports from this module, so importing back would
    be circular — this duplicates just what's needed. Codes are never hard-
    deleted (deactivation only flips is_active), so this is populated for
    every membership with source == "join_code"."""

    id: int
    code: str
    label: str | None = None
    # The creator's membership in this tournament — falls back to the bare
    # user when they have none. Resolved server-side, same pattern as
    # JoinCodeResponse.creator / AuditLogEntry.actor.
    creator: PersonRefResponse

    model_config = {"from_attributes": True}


class MembershipEventPreferenceEventRead(BaseModel):
    """One event within a preference group — same {id, name, division} shape
    resolve_field_options gives an event_preference option's events, so a
    renderer can reuse the same event-display component either way."""

    id: int
    name: str | None = None
    division: str | None = None
    rank: int | None = None


class MembershipEventPreferenceOptionRead(BaseModel):
    """One picked option of an event_preference question, with the events it
    groups nested inside. The DB stores one flat row per event; the panel
    wants the option the member actually chose, since a single option can
    group 20+ events. Built by app.core.tournament.memberships.
    build_event_preferences — the reverse mapping needs the form's options,
    so it can't be derived from the membership rows alone."""

    # None only for an event that matched no option at all — see is_archived.
    option_id: str | None = None
    label: str
    rank: int | None = None
    # True when the option (or its whole field) has been archived, or when no
    # option matched. Flags an answer the TD's current form can no longer
    # produce, so the UI can prompt for a re-submit.
    is_archived: bool = False
    events: list[MembershipEventPreferenceEventRead]

    model_config = {"from_attributes": True}


class MembershipEventPreferenceRead(BaseModel):
    """One event_preference_{track_id} question's answer, grouped by track then
    by the option picked. Each track is its own independent axis — a member
    ranks Day 1's events separately from Test Writing's — so this is a list,
    not a single preference."""

    track_id: int
    track_name: str
    options: list[MembershipEventPreferenceOptionRead]

    model_config = {"from_attributes": True}


class MembershipAvailabilityRead(BaseModel):
    """One availability_{track_id} answer, resolved to its shift's label/start/end
    — the row itself only carries the shift id, same reason
    MembershipTrackStatusRead.from_row exists for track rows.

    `track_id` is what the members table and the panel key their availability
    columns off — availability is scoped to a track, not a day, so two sites
    running the same Saturday stay separate.

    `day` is the tournament-local calendar date the shift falls on, kept for
    display grouping. It is resolved server-side, not derived from `start` in
    the browser: a shift's start is an instant and the viewer's timezone need
    not match the tournament's, so a client-side conversion drifts a day near
    midnight.
    """

    shift_id: int
    track_id: int
    label: str
    start: datetime
    end: datetime
    day: str

    @classmethod
    def from_row(cls, row, tournament=None) -> MembershipAvailabilityRead:
        """`tournament` is optional only so single-row callers can skip it —
        the fallback is a relationship hop, which costs an extra query per
        row for anyone resolving a whole roster. Pass it when you have it."""
        from app.core.tournament import tournament_local_date

        shift = row.tournament_shift
        return cls(
            shift_id=row.tournament_shift_id,
            track_id=shift.track_id,
            label=shift.label,
            start=shift.start,
            end=shift.end,
            day=tournament_local_date(tournament or shift.tournament, shift.start).isoformat(),
        )


class MembershipLunchRead(BaseModel):
    """One lunch_{track_id}_{category} answer.

    `value` rather than `label`: the row carries both, and value is the short
    canonical form ("Sofritas") while label is the full option text the form
    showed ("Sofritas (Vegan)") — the panel renders these as badges, where
    the short form is what fits.

    `track_name` rides along so a renderer never needs a second catalog
    request, the same treatment MembershipTrackStatusRead gives track rows."""

    track_id: int
    track_name: str
    category: str
    value: str
    # The source question's type — a picked option and a typed answer land in
    # identical columns, so this is the only thing that tells a renderer
    # which it's looking at. Resolved by build_lunch, which has the field;
    # None when the field is gone (deleted form) or the response was built
    # straight from the ORM rows.
    question_type: str | None = None

    model_config = {"from_attributes": True}


class GridRowRead(BaseModel):
    option_id: str
    label: str


class MembershipCustomAnswerRead(BaseModel):
    """One answer to a non-reserved (not availability_/lunch_/track_status_/
    event_preference_) form field — everything that doesn't have a dedicated
    structural field of its own. Built by
    app.core.tournament.memberships.get_custom_form_answers, which runs the
    cross-model query this can't do from a plain TournamentMembership
    relationship alone."""

    form_title: str
    field_label: str
    # The answer's identity, and what the panel labels it by: forms may share
    # a key, and this is the member's latest answer to it.
    field_key: str
    question_type: str
    value: Any
    # A grid answer is keyed by row id, so this names its rows, archived ones included.
    rows: list[GridRowRead] | None = None


def _flatten_track_statuses(v):
    """The ORM rows don't carry the track name, it's a relationship hop away.
    Routes that build this from a TournamentMembership get the flattening for
    free; anything passing already-built schema objects passes straight
    through."""
    if v and hasattr(v[0], "track"):
        return [MembershipTrackStatusRead.from_row(row) for row in v]
    return v


class MembershipBaseResponse(BaseModel):
    """The membership data the member themselves owns — what they answered,
    what they were assigned, what they're available for.

    Everything here is readable by the member on /members/me and by
    manage_members on the roster and detail routes. There is deliberately no
    member-only data: the one asymmetry in the system runs the other way
    (date_of_birth is never serialized to anyone, only the derived
    is_over_18/21 flags are). The staff-side fields — notes, provenance,
    display-config artifacts — live on MembershipFullResponse instead.

    Every field defaults, because /members/me has to answer for a user who
    may have no membership row at all (a site admin who never joined) — see
    the identity fields below, which MembershipFullResponse then narrows back
    to required.
    """

    # None only on /members/me for a caller with no membership row.
    # MembershipFullResponse re-declares all four as required: a roster row
    # that couldn't say who it was about would be meaningless.
    id: int | None = None
    # When they joined THIS tournament — distinct from user.created_at
    # (their NEXUS account age).
    created_at: datetime | None = None
    updated_at: datetime | None = None
    user: UserFullResponse | None = None

    # Aliased to held_role_details, not the bare `roles` alias: the cell
    # renders track pills, which only the detailed shape carries.
    roles: list[MemberRoleRead] = Field(default=[], validation_alias="held_role_details")
    track_statuses: list[MembershipTrackStatusRead] = []

    # Omitted entirely, not nulled, unless the tournament collects the flag
    # and the member consented — see gate_age_flags.
    is_over_18: bool | None = None
    is_over_21: bool | None = None

    # The ORM relationships are named availability_shifts/lunch_selections —
    # validation_alias points from_attributes at the actual attribute names.
    availability: list[MembershipAvailabilityRead] = Field(
        default=[], validation_alias="availability_shifts"
    )
    lunch: list[MembershipLunchRead] = Field(default=[], validation_alias="lunch_selections")
    event_preferences: list[MembershipEventPreferenceRead] = []
    # Not an ORM relationship — get_custom_form_answers runs a cross-model
    # query, so this stays empty until a route assigns it.
    custom_responses: list[MembershipCustomAnswerRead] = []

    # populate_by_name so a route can construct these by field name
    # (availability=..., lunch=...) despite the validation_alias, which
    # otherwise makes the alias the only accepted key.
    model_config = {"from_attributes": True, "populate_by_name": True}

    @field_validator("track_statuses", mode="before")
    @classmethod
    def _validate_track_statuses(cls, v):
        return _flatten_track_statuses(v)

    @field_validator("event_preferences", mode="before")
    @classmethod
    def _drop_unresolved_event_preferences(cls, v):
        """The ORM relationship holds one flat row per event; the grouped
        shape can only be built by build_event_preferences, which needs the
        form's options. Drop the raw rows rather than fail validation."""
        if v and hasattr(v[0], "tournament_event_id"):
            return []
        return v

    # availability rows only carry a shift id — resolve the shift's
    # label/start/end/day the same way _flatten_track_statuses resolves a
    # track's name off the raw ORM rows.
    @field_validator("availability", mode="before")
    @classmethod
    def _resolve_availability(cls, v):
        if v and hasattr(v[0], "tournament_shift_id"):
            return [MembershipAvailabilityRead.from_row(row) for row in v]
        return v


class MembershipOnboardingStepRead(BaseModel):
    form_id: str
    name: str
    status: Literal["published", "archived"]
    completed: bool


class MembershipOnboardingRead(BaseModel):
    """The steps on this member's onboarding path, in order."""

    completed: int
    total: int
    steps: list[MembershipOnboardingStepRead]


class MembershipDiscordServerRead(BaseModel):
    track_id: int
    name: str
    state: Literal["not_joined", "joined", "verified"]


class MembershipFullResponse(MembershipBaseResponse):
    """Manager-facing view of one membership. The roster row and the detail
    panel are the same shape, narrowed by the `fields` query parameter rather
    than by a second schema. Only reachable with manage_members."""

    # Required here, unlike on the base — this route always has a row.
    id: int  # ty: ignore[incompatible-mutable-override]
    created_at: datetime  # ty: ignore[incompatible-mutable-override]
    updated_at: datetime  # ty: ignore[incompatible-mutable-override]
    user: MemberUserRead = Field(validation_alias="member_user")  # ty: ignore[incompatible-mutable-override]

    tournament_id: int
    source: str
    is_invited: bool = False
    # Invited and not yet accepted: `user` is the details entered for them.
    is_pending: bool = False
    is_guest: bool = False
    # A guest who declined their last invitation.
    is_declined: bool = False
    # A guest whose entered email is a member's account email here: likely one person twice.
    also_member: bool = False
    # Resolved server-side — see MembershipJoinCodeInfo. None when source
    # isn't "join_code". Supersedes the bare join_code_id FK.
    join_code: MembershipJoinCodeInfo | None = None
    # null (unanswered) or "consented".
    age_disclosure: str | None = None
    notes: str | None = None
    # What this member is staffing. On the manager view rather than the shared
    # base on purpose: members do not see their own assignments yet, and the
    # base is what /members/me returns.
    assignments: list[AssignmentRead] = []
    # Null when no step is on this member's path — "0/0" would misstate it.
    onboarding: MembershipOnboardingRead | None = None
    # One per built track server with lobot in it; empty unless the member's account is linked
    # to Discord.
    discord_servers: list[MembershipDiscordServerRead] = []

    # Sections the surface's display config emptied out — set by
    # apply_display_config, never by the ORM. The panel renders a section even
    # when a member has no data for it ("No info yet"), so it needs this to
    # tell that apart from a section the TD turned off. Reports display_config
    # removals only: a group the client never asked for via `fields` is absent
    # from the response, which is not the same as hidden.
    hidden_sections: list[str] = []

    @field_validator("assignments", mode="before")
    @classmethod
    def _build_assignments(cls, v):
        """AssignmentRead is nested rather than from_attributes-flat, so
        model_validate can't build it off the ORM rows — same reason
        MembershipTrackStatusRead has a from_row."""
        if not v:
            return []
        return [
            row if isinstance(row, AssignmentRead) else AssignmentRead.from_row(row) for row in v
        ]


class MembershipUpdateResponse(MembershipFullResponse):
    # Null unless the edit made a guest pending, which emails them an invitation.
    invite_result: InviteResult | None = None


class MembershipMeResponse(MembershipBaseResponse):
    """GET .../members/me/ — the caller's own membership plus what they may
    do here. The membership data itself is the base; everything added below
    answers "who am I in this tournament", which is meaningless for anyone
    else and so has no place on the manager view.

    The membership data itself is identical to what manage_members reads
    about someone else — a member is not shown less about themselves than a
    coordinator is. The one asymmetry runs the other way: date_of_birth is
    serialized to nobody, only the derived is_over_18/21 flags are."""

    is_owner: bool = False
    permissions: list[str] = []
    # True when the tournament collects an age flag and this non-owner member
    # hasn't answered yet; drives the blocking consent modal.
    needs_age_consent: bool = False
    # True while the member owes an onboarding step and holds no tournament
    # permission. The dashboard sends them into the sequence until it's False.
    needs_onboarding: bool = False
    # An import added this existing account and the member hasn't accepted yet; drives the
    # blocking accept-or-leave modal, which comes before the age prompt.
    needs_acceptance: bool = False
