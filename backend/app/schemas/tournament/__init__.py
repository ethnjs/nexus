from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo, available_timezones

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from app.schemas.tournament.role import RoleRead
from app.schemas.tournament.track import TournamentTrackCreate, TournamentTrackRead
from app.schemas.university import UniversityResponse
from app.schemas.user import UserSlimResponse

VALID_LEVELS = {"regionals", "state", "nationals", "invitational"}
VALID_DIVISIONS = {"A", "B", "C"}
VALID_STATES = {
    "Alabama",
    "Alaska",
    "Arizona",
    "Arkansas",
    "Colorado",
    "Connecticut",
    "Delaware",
    "Florida",
    "Georgia",
    "Hawaii",
    "Idaho",
    "Illinois",
    "Indiana",
    "Iowa",
    "Kansas",
    "Kentucky",
    "Louisiana",
    "Maine",
    "Maryland",
    "Massachusetts",
    "Michigan",
    "Minnesota",
    "Mississippi",
    "Missouri",
    "Montana",
    "Nebraska",
    "Nevada",
    "New Hampshire",
    "New Jersey",
    "New Mexico",
    "New York",
    "North Carolina",
    "North Dakota",
    "Ohio",
    "Oklahoma",
    "Oregon",
    "Pennsylvania",
    "Rhode Island",
    "South Carolina",
    "South Dakota",
    "Tennessee",
    "Texas",
    "Utah",
    "Vermont",
    "Virginia",
    "Washington",
    "West Virginia",
    "Wisconsin",
    "Wyoming",
    "Southern California",
    "Northern California",
}


def _validate_name(v: str) -> str:
    if any(char.isdigit() for char in v):
        raise ValueError("name must not contain numbers (year is derived from start_date)")
    return v


def _validate_state(v: str) -> str:
    if v not in VALID_STATES:
        raise ValueError(f"state must be one of: {sorted(VALID_STATES)}")
    return v


def _validate_level(v: str) -> str:
    if v not in VALID_LEVELS:
        raise ValueError(f"level must be one of: {sorted(VALID_LEVELS)}")
    return v


def _validate_timezone(v: str) -> str:
    if v not in available_timezones():
        raise ValueError("timezone must be a valid IANA timezone name")
    return v


class TournamentFieldValidators:
    """Shared field validators for TournamentCreate/TournamentUpdate. Mixed in
    rather than inherited from a common BaseModel because the two differ on
    which fields are required — see Pydantic's "validators in reusable
    mixins" pattern. Every field here is optional on at least one of the two
    models, so validators uniformly guard for None (a value Create's required
    fields will never actually receive)."""

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str | None) -> str | None:
        return _validate_name(v) if v is not None else v

    @field_validator("state")
    @classmethod
    def validate_state(cls, v: str | None) -> str | None:
        return _validate_state(v) if v is not None else v

    @field_validator("level")
    @classmethod
    def validate_level(cls, v: str | None) -> str | None:
        return _validate_level(v) if v is not None else v


class TournamentCreate(TournamentFieldValidators, BaseModel):
    """No dates, venue or divisions here — those belong to tracks, and a
    tournament is created with at least one primary track carrying them (or
    deliberately not: a primary track with no dates or venue is TBD). The
    simple single-site case sends exactly one track; a multi-site regional
    sends one per venue/day.

    extra="forbid" so a caller still sending the old flat start_date/location/
    division is rejected outright rather than quietly creating a tournament
    with no schedule at all."""

    model_config = ConfigDict(extra="forbid")

    name: str
    short_name: str | None = None
    state: str
    level: str
    tracks: list[TournamentTrackCreate]
    # Picked once at creation and intentionally absent from TournamentUpdate:
    # shifts are stored as instants, so changing it would move them.
    timezone: str

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, v: str) -> str:
        return _validate_timezone(v)

    @model_validator(mode="after")
    def validate_tracks(self) -> TournamentCreate:
        primary = [t for t in self.tracks if t.is_primary]
        if not primary:
            raise ValueError("a tournament needs at least one primary track")
        names = [t.name for t in self.tracks]
        if len(set(names)) != len(names):
            raise ValueError("track names must be unique within a tournament")
        # Checked here rather than on the track itself: a *new* tournament
        # can't be in the past, but an existing track legitimately can be
        # (editing a venue on a tournament already underway). A TBD track has
        # no start_date to judge, and skipping it is the point — "we're
        # running, we don't know when" is exactly when a tournament is made.
        today = datetime.now(ZoneInfo(self.timezone)).date()
        if any(t.start_date and t.start_date < today for t in primary):
            raise ValueError("start_date cannot be in the past")
        return self


class TournamentUpdate(TournamentFieldValidators, BaseModel):
    """Partial update — all fields optional. Dates, venue and divisions are
    absent by design; they're edited per track through /tracks/, and
    extra="forbid" turns sending one into a 422 rather than a silent no-op."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    short_name: str | None = None
    state: str | None = None
    level: str | None = None
    collect_is_over_18: bool | None = None
    collect_is_over_21: bool | None = None


class TransferOwnershipRequest(BaseModel):
    new_owner_id: int


class TournamentRead(BaseModel):
    # dates/university/location/division are derived from the tournament's
    # primary tracks, not stored — see Tournament's properties.
    # location/university resolve only when there's exactly one primary track;
    # with more than one, a caller renders `tracks` per row instead.
    id: int
    name: str
    short_name: str | None = None
    # Every day the tournament runs, not a first/last pair. A tournament with
    # Day 1 on Feb 13 and Day 2 on Feb 20 runs on two days; a range would
    # claim it also runs on the six days between them.
    dates: list[date] = []
    # Null until a primary track has dates. See Tournament.season_year.
    season_year: int | None = None
    university: UniversityResponse | None = None
    location: str | None = None
    state: str
    level: str
    division: list[str] = []
    # Aliased to the model's `live_tracks` property so pending-delete tracks
    # never reach a non-settings audience; the raw `tracks` relationship is
    # accepted too, for the settings listing that deliberately includes them.
    tracks: list[TournamentTrackRead] = Field(
        default=[], validation_alias=AliasChoices("live_tracks", "tracks")
    )
    timezone: str
    is_verified: bool
    is_archived: bool
    # Null once the owner deletes their account — see Tournament.owner_id.
    owner_id: int | None = None
    roles: list[RoleRead] = []
    # TD opt-in to collecting each age threshold — see TournamentMembership's
    # age_consented_at for the per-member consent this gates.
    collect_is_over_18: bool = False
    collect_is_over_21: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}

    @computed_field
    @property
    def is_multi_day(self) -> bool:
        return len(self.dates) > 1


class TournamentPublic(BaseModel):
    """Shared minimal, non-sensitive tournament fields — what any viewer,
    member or not, needs to identify a tournament and decide whether to
    engage with it. No owner/roles/registration internals. Base for
    TournamentSummary (dashboard list) and JoinPreviewTournament (public
    invite preview) — deliberately has no id/target_id field since the two
    callers use different names for it."""

    name: str
    short_name: str | None = None
    # See TournamentRead.dates — a list of days, never a range.
    dates: list[date] = []
    university: UniversityResponse | None = None
    location: str | None = None
    state: str
    level: str
    division: list[str] = []
    # Carried so a card with several primary tracks can list them; a
    # single-track tournament renders the scalars above exactly as before.
    tracks: list[TournamentTrackRead] = Field(
        default=[], validation_alias=AliasChoices("live_tracks", "tracks")
    )
    is_verified: bool
    # Surfaced here (not just on TournamentRead) so an unauthenticated join
    # preview can tell whether to show the age-disclosure consent step
    # before the visitor even signs in.
    collect_is_over_18: bool = False
    collect_is_over_21: bool = False

    model_config = {"from_attributes": True}


class TournamentSummary(TournamentPublic):
    """GET /tournaments/me/ — lightweight card view, no roles/owner."""

    id: int
    season_year: int | None = None
    is_archived: bool
    event_count: int
    volunteer_count: int
    created_at: datetime
    updated_at: datetime


class AdminTournamentRead(TournamentRead):
    """GET /admin/tournaments/ — the platform-admin audience.

    A separate schema because the audience is different, not because the
    caller is: a platform admin reads tournaments it holds no membership in,
    and is the only reader entitled to identify their owner by name. Members
    keep TournamentRead, which carries owner_id and nothing more.

    No track counts: TournamentRead already ships the full `tracks` list, so
    a reader that wants "how many sites" counts the primary ones itself.
    """

    # Null when the owner deleted their account — the tournament outlives them.
    owner: UserSlimResponse | None = None
    event_count: int
    volunteer_count: int
    # Emails it can send every 24 hours, and how many count toward that now.
    daily_email_limit: int
    emails_used: int
