from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.schemas.event import EventResponse
from app.schemas.tournament import VALID_DIVISIONS
from app.schemas.tournament.building import TournamentRoomRead, blank_to_none, sorted_rooms
from app.schemas.tournament.shift import TournamentShiftBase, TournamentShiftRead
from app.schemas.tournament.track import TournamentTrackRead

VALID_EVENT_TYPES = {"standard", "trial"}
VALID_EVENT_FORMATS = {"test", "hybrid", "build"}


def validate_event_format(v: str | None) -> str | None:
    if v is not None and v not in VALID_EVENT_FORMATS:
        raise ValueError(f"format must be one of: {VALID_EVENT_FORMATS}")
    return v


def reject_null[T](v: T | None) -> T:
    """For an update field whose None means "not sent": an explicit null can't be stored."""
    if v is None:
        raise ValueError("can't be null")
    return v


class EventStaffingNeed(BaseModel):
    """How many people in one role an event wants on one track.

    The role is required. A need with no role is a number nobody can act on —
    a board could say an event was two people short without saying what to
    look for — so "any volunteer" is a role a TD creates, not a hole here.
    """

    model_config = ConfigDict(extra="forbid")

    role_id: int
    count: int

    @field_validator("count")
    @classmethod
    def _check_count(cls, v: int) -> int:
        if v < 1:
            raise ValueError("count must be at least 1")
        return v


class EventStaffingNeedRead(EventStaffingNeed):
    """Carries the role's label for the same reason a track detail carries the
    building's name: nothing else in an event response can supply it."""

    role_label: str

    @classmethod
    def from_row(cls, need) -> EventStaffingNeedRead:
        return cls(role_id=need.role_id, count=need.count, role_label=need.role.label)


class EventTrackDetail(BaseModel):
    """One track an event runs on, plus where it happens there: its rooms,
    all in one building on that track, and an optional floor override. No
    rooms means not placed yet."""

    model_config = ConfigDict(extra="forbid")

    track_id: int
    floor: str | None = None
    room_ids: list[int] = []
    # Whole-set within the entry: sending one with no `needs` clears them, and
    # one with no `room_ids` unplaces it. Leave the track out of
    # `track_details` entirely to keep what it already has.
    needs: list[EventStaffingNeed] = []
    # Across roles, how many assigned people must be 18+ / 21+. Null is none.
    over_18_needed: int | None = None
    over_21_needed: int | None = None

    @field_validator("over_18_needed", "over_21_needed")
    @classmethod
    def _check_age_counts(cls, v: int | None) -> int | None:
        if v is not None and v < 1:
            raise ValueError("must be at least 1, or null for no requirement")
        return v

    @field_validator("needs")
    @classmethod
    def _check_needs(cls, v: list[EventStaffingNeed]) -> list[EventStaffingNeed]:
        roles = [need.role_id for need in v]
        if len(roles) != len(set(roles)):
            raise ValueError("needs must not name the same role twice")
        return v

    @field_validator("floor")
    @classmethod
    def _clean_floor(cls, v: str | None) -> str | None:
        return blank_to_none(v)

    @field_validator("room_ids")
    @classmethod
    def _dedupe_room_ids(cls, v: list[int]) -> list[int]:
        return list(dict.fromkeys(v))


class EventTrackDetailRead(EventTrackDetail):
    """The read shape, with the building the rooms are in spelled out."""

    building_id: int | None = None
    building_name: str | None = None
    building_short_name: str | None = None
    rooms: list[TournamentRoomRead] = []
    needs: list[EventStaffingNeedRead] = []  # ty: ignore[incompatible-attribute-override]

    @classmethod
    def from_row(cls, detail) -> EventTrackDetailRead:
        rooms = sorted_rooms(detail.rooms)
        return cls(
            track_id=detail.track_id,
            building_id=detail.building.id if detail.building else None,
            building_name=detail.building.name if detail.building else None,
            building_short_name=detail.building.short_name if detail.building else None,
            floor=detail.floor,
            room_ids=[room.id for room in rooms],
            rooms=rooms,
            needs=[EventStaffingNeedRead.from_row(need) for need in detail.needs],
            over_18_needed=detail.over_18_needed,
            over_21_needed=detail.over_21_needed,
        )


class EventBase(BaseModel):
    # extra="forbid" so a caller still sending the old start_time/end_time is
    # rejected outright rather than quietly creating an event whose schedule
    # silently didn't save.
    model_config = ConfigDict(extra="forbid")

    # A custom event's name, or on a catalog-linked one an optional override
    # of the joined Event.name (see TournamentEvent.display_name). See the
    # model_validator below.
    name: str | None = None
    division: str | None = None
    event_type: str = "standard"
    # Left out on create, these are copied from the season event matching the
    # catalog event, division and the tournament's season (see the route).
    format: str | None = None
    has_impound: bool = False
    has_self_schedule: bool = False
    event_id: int | None = None
    # An event's schedule *is* its shifts, and the tracks it runs on are
    # stated outright. Both are whole-set: a PATCH sending shift_ids replaces
    # the event's shifts, it doesn't add to them. Omit either to leave it
    # alone. Setting shift_ids also adds those shifts' tracks to
    # track_details — see the route.
    shift_ids: list[int] | None = None
    track_details: list[EventTrackDetail] | None = None

    @field_validator("division")
    @classmethod
    def validate_division(cls, v: str | None) -> str | None:
        if v is not None and v not in VALID_DIVISIONS:
            raise ValueError(f"division must be one of: {VALID_DIVISIONS}")
        return v

    @field_validator("event_type")
    @classmethod
    def validate_event_type(cls, v: str) -> str:
        if v not in VALID_EVENT_TYPES:
            raise ValueError(f"event_type must be one of: {VALID_EVENT_TYPES}")
        return v

    _validate_format = field_validator("format")(validate_event_format)

    @model_validator(mode="after")
    def validate_name_or_event_id(self) -> EventBase:
        if self.name is None and self.event_id is None:
            raise ValueError("at least one of name or event_id must be set")
        return self


class EventCreate(EventBase):
    tournament_id: int


class EventUpdate(BaseModel):
    """Partial update — all fields optional. Only the fields actually sent
    are validated against each other (mirrors current + incoming values is
    the route's job, not this schema's)."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    division: str | None = None
    event_type: str | None = None
    format: str | None = None
    has_impound: bool | None = None
    has_self_schedule: bool | None = None
    event_id: int | None = None
    # Whole-set, like on create. None means "not sent"; [] means "clear".
    shift_ids: list[int] | None = None
    track_details: list[EventTrackDetail] | None = None

    @field_validator("division")
    @classmethod
    def validate_division(cls, v: str | None) -> str | None:
        if v is not None and v not in VALID_DIVISIONS:
            raise ValueError(f"division must be one of: {VALID_DIVISIONS}")
        return v

    @field_validator("event_type")
    @classmethod
    def validate_event_type(cls, v: str | None) -> str | None:
        if v is not None and v not in VALID_EVENT_TYPES:
            raise ValueError(f"event_type must be one of: {VALID_EVENT_TYPES}")
        return v

    _validate_format = field_validator("format")(validate_event_format)
    _reject_null_flags = field_validator("has_impound", "has_self_schedule")(reject_null)


class EventRead(BaseModel):
    id: int
    tournament_id: int
    name: str | None = None
    division: str | None = None
    event_type: str
    format: str | None = None
    has_impound: bool = False
    has_self_schedule: bool = False
    event_id: int | None = None
    # Joined canonical event — set only when event_id is set. Carries
    # category, since TournamentEvent no longer has its own category field.
    event: EventResponse | None = None
    # Where the event happens, per track it runs on. Its own group in
    # `fields` (location), separate from `tracks` above: a board that only
    # draws chips wants the track names and none of this.
    track_details: list[EventTrackDetailRead] = []
    shifts: list[TournamentShiftRead] = []
    # The tracks themselves, not just their ids: every staff-side reader of
    # an event wants the track's name and dates, and re-joining them against
    # a separately fetched catalog is the only alternative.
    tracks: list[TournamentTrackRead] = []
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}

    @field_validator("track_details", mode="before")
    @classmethod
    def _build_track_details(cls, value):
        """Link rows into read shapes, in schedule order.

        from_attributes can't do this alone: `building_name` lives a join away
        (detail.building.name), so plain attribute mapping renders every
        building nameless. Sorting happens here rather than on the
        relationship for the same reason — ordering by the *track's* date
        needs a join the relationship can't express. Cosmetic tracks have no
        date and sort last, matching how `tracks` already orders.
        """
        if value is None:
            return []
        rows = [row for row in value if not isinstance(row, (EventTrackDetailRead, dict))]
        if not rows:
            return list(value)
        return [
            EventTrackDetailRead.from_row(row)
            for row in sorted(
                value,
                key=lambda d: (
                    d.track is None or d.track.start_date is None,
                    d.track.start_date if d.track and d.track.start_date else date.min,
                    d.track_id,
                ),
            )
        ]


class EventMemberRead(BaseModel):
    """The member-facing event shape (?public=true), and the shape any other
    response embeds when it needs to name an event — an assignment, say.

    Still not the staff shape: `track_details` carries the physical room
    assignment, which stays staff-side until the day, along with the staffing
    needs, which are a target rather than anything a member acts on.

    `shifts` used to be excluded on the grounds that publishing them implied a
    schedule the TD hadn't committed to. That no longer holds: members already
    answer availability questions built from these exact shifts, so the
    schedule is not a secret being leaked — it is the thing they were asked
    about. `event_type`, `format` and the impound and self-schedule flags join
    it because a member should know what kind of event they're signing up for.
    """

    id: int
    name: str | None = None
    division: str | None = None
    event_type: str = "standard"
    format: str | None = None
    has_impound: bool = False
    has_self_schedule: bool = False
    shifts: list[TournamentShiftBase] = []

    @classmethod
    def from_row(cls, event) -> EventMemberRead:
        # display_name, not name: a catalog-linked event carries its name on
        # the joined canonical Event, leaving its own column null.
        return cls(
            id=event.id,
            name=event.display_name,
            division=event.division,
            event_type=event.event_type,
            format=event.format,
            has_impound=event.has_impound,
            has_self_schedule=event.has_self_schedule,
            shifts=[TournamentShiftBase.model_validate(s) for s in event.shifts],
        )


class EventLoadDefaultsSkipped(BaseModel):
    event_id: int
    division: str
    name: str
    reason: str = "already loaded"


class EventLoadDefaultsResponse(BaseModel):
    created: list[EventRead]
    skipped: list[EventLoadDefaultsSkipped]
