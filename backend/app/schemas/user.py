from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    EmailStr,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from app.core.legal import TERMS_VERSION
from app.core.phone import normalize_phone as _normalize_phone
from app.models.models import EmailLabel
from app.schemas.university import UniversityResponse
from app.schemas.user_experience import CompetitionExperienceResponse, VolunteerExperienceResponse

ROLE = Literal["admin", "user"]
USER_STATUS = Literal["active", "invited", "deactivated", "locked"]
STUDENT_STATUS = Literal["Undergraduate", "Graduate", "Non-Student"]


class UserUpdate(BaseModel):
    """Partial update — all fields optional."""

    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    phone: str | None = None
    date_of_birth: date | None = None
    pronouns: str | None = Field(default=None, max_length=100)

    student_status: STUDENT_STATUS | None = None
    university_id: int | None = None
    major: str | None = Field(default=None, max_length=255)
    year_level: int | None = None
    graduation_year: int | None = None

    employer: str | None = Field(default=None, max_length=255)

    has_competition_experience: bool | None = None
    has_volunteer_experience: bool | None = None

    shirt_size: str | None = Field(default=None, max_length=16)
    dietary_restriction: str | None = Field(default=None, max_length=500)

    # Required with a date_of_birth under 18 until the user has confirmed it once.
    parent_consent: bool = False

    @field_validator("first_name", "last_name", "phone")
    @classmethod
    def reject_null(cls, v):
        if v is None:
            raise ValueError("Cannot be null")
        return v

    @field_validator("phone", mode="before")
    @classmethod
    def normalize_phone(cls, v: str | None) -> str | None:
        return _normalize_phone(v)


class AdminUserUpdate(BaseModel):
    role: Literal["user", "admin"] | None = None
    status: USER_STATUS | None = None
    email: EmailStr | None = None


class UserSlimResponse(BaseModel):
    id: int
    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr
    phone: str | None = None
    pronouns: str | None = None

    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AdminUserSlimResponse(UserSlimResponse):
    email_verified: bool
    role: ROLE
    status: USER_STATUS
    terms_version: str | None = None
    terms_accepted_at: datetime | None = None
    parent_consent_at: datetime | None = None
    age_locked_at: datetime | None = None

    @computed_field
    @property
    def needs_terms_acceptance(self) -> bool:
        """True until the user accepts the current terms, including after new terms come out."""
        return self.terms_version != TERMS_VERSION


class EmailSuppressionResponse(BaseModel):
    """SES reported the address as a permanent bounce or a spam complaint. A bounce stops
    every email to it; a complaint stops all but those about the account's security."""

    reason: Literal["bounce", "complaint"]
    detail: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class AdminUserEmailResponse(BaseModel):
    id: int
    email: str
    label: EmailLabel | None
    is_primary: bool
    verified: bool
    # It's the connected Google account's address, so removing it disconnects Google.
    google: bool
    suppression: EmailSuppressionResponse | None

    model_config = {"from_attributes": True}


class AdminUserEmailsResponse(AdminUserSlimResponse):
    """An account with every address it has, the primary first. `email_suppression` is the
    primary's."""

    emails: list[AdminUserEmailResponse]
    email_suppression: EmailSuppressionResponse | None = None


class AdminUserListResponse(AdminUserEmailsResponse):
    """The admin users table's row: account fields plus what its affiliation,
    year level and tournament filter read."""

    student_status: STUDENT_STATUS | None = None
    university: UniversityResponse | None = None
    year_level: int | None = None
    employer: str | None = None
    discord_username: str | None = None
    tournament_ids: list[int] = Field(default=[], validation_alias="memberships")
    # Set by the route; the same test as the dashboard's incomplete-profile banner.
    is_profile_complete: bool = False

    @field_validator("tournament_ids", mode="before")
    @classmethod
    def _tournament_ids(cls, memberships: list[Any]) -> list[int]:
        return [m.tournament_id for m in memberships]


class UserMeSlimResponse(AdminUserSlimResponse):
    is_profile_complete: bool = False
    is_onboarding_complete: bool = False
    needs_parent_consent: bool = False
    has_password: bool


class TermsAcceptanceRequest(BaseModel):
    parent_consent: bool = False


class TournamentMembershipAssignment(BaseModel):
    role: str
    event: str | None = None


class UserTournamentMembershipResponse(BaseModel):
    """One NEXUS tournament the user joined, with the roles and events they
    held there. Shown beside self-reported volunteer experience."""

    tournament_id: int
    tournament_name: str
    short_name: str | None = None
    year: int | None = None
    is_verified: bool
    # Judged in the tournament's timezone.
    has_ended: bool = False
    assignments: list[TournamentMembershipAssignment] = []

    @model_validator(mode="before")
    @classmethod
    def _from_membership(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return data
        tournament = data.tournament
        # One role yields a row per track it's held on, so pairs repeat.
        pairs: dict[tuple[str, str | None], None] = {}
        for assignment in sorted(data.track_assignments, key=lambda a: a.role.rank):
            event = assignment.tournament_event
            pairs[(assignment.role.label, event.display_name if event else None)] = None
        # A role held on its own and again with an event reads as one row.
        with_event = {role for role, event in pairs if event is not None}
        return {
            "tournament_id": tournament.id,
            "tournament_name": tournament.name,
            "short_name": tournament.short_name,
            "year": tournament.season_year,
            "is_verified": tournament.is_verified,
            "has_ended": tournament.has_ended,
            "assignments": [
                {"role": role, "event": event}
                for role, event in pairs
                if event is not None or role not in with_event
            ],
        }


class UserFullResponse(UserSlimResponse):
    student_status: STUDENT_STATUS | None = None
    university: UniversityResponse | None = None
    major: str | None = None
    year_level: int | None = None
    graduation_year: int | None = None

    employer: str | None = None

    has_competition_experience: bool | None = None
    has_volunteer_experience: bool | None = None

    competition_experience: list[CompetitionExperienceResponse] = []
    volunteer_experience: list[VolunteerExperienceResponse] = []
    tournament_memberships: list[UserTournamentMembershipResponse] = Field(
        default=[], validation_alias=AliasChoices("memberships", "tournament_memberships")
    )

    shirt_size: str | None = None
    dietary_restriction: str | None = None

    @field_validator("tournament_memberships", mode="before")
    @classmethod
    def _tournament_history(cls, v: Any) -> Any:
        """Only tournaments the person joined that have ended. A pending import isn't one they
        joined, and an upcoming tournament is still settling its roles; either would tell another
        tournament's staff about it. A tournament with no dates hasn't ended."""
        return [m for m in v if _joined(m) and m.tournament.has_ended]


def _joined(membership: Any) -> bool:
    return getattr(membership, "accepted_at", True) is not None


class MemberEmailRead(BaseModel):
    email: str
    label: EmailLabel | None
    is_primary: bool

    model_config = {"from_attributes": True}


class MemberUserRead(UserFullResponse):
    """A member's user as staff see them. For a guest or pending member it's built from what
    staff or an import entered (PersonAsUser): no account id, maybe no email, and experience as
    free text, which is null for an account."""

    id: int | None  # ty: ignore[incompatible-attribute-override]
    email: EmailStr | None = None  # ty: ignore[incompatible-attribute-override]
    # The account's addresses, the primary first, without unverified extras, which may not be
    # theirs. Empty for a guest or pending member, who has only the entered `email`.
    emails: list[MemberEmailRead] = []
    discord_username: str | None = None
    competition_experience_text: str | None = None
    volunteer_experience_text: str | None = None

    @field_validator("emails", mode="before")
    @classmethod
    def _usable_emails(cls, v: Any) -> Any:
        return [row for row in v if getattr(row, "verified", True) or row.is_primary]


class OwnedTournamentRef(BaseModel):
    id: int
    name: str
    short_name: str | None = None
    is_archived: bool

    model_config = {"from_attributes": True}


class AdminUserFullResponse(UserFullResponse, AdminUserEmailsResponse):
    # Read off User.tournaments. The admin delete confirmation lists these —
    # they survive the delete but are left without an owner.
    owned_tournaments: list[OwnedTournamentRef] = Field(default=[], validation_alias="tournaments")
    discord_username: str | None = None

    @field_validator("tournament_memberships", mode="before")
    @classmethod
    def _tournament_history(cls, v: Any) -> Any:
        """Upcoming tournaments too: admins see every tournament anyway."""
        return [m for m in v if _joined(m)]


class UserMeFullResponse(UserFullResponse, UserMeSlimResponse):
    date_of_birth: date | None = None
    missing_profile_fields: list[str] = []
    # From their verified emails, only while both university and student_status are blank.
    suggested_university: UniversityResponse | None = None


# ---------------------------------------------------------------------------
# /users/me/emails/
# ---------------------------------------------------------------------------


class UserEmailResponse(BaseModel):
    id: int
    email: str
    label: EmailLabel | None
    is_primary: bool
    verified: bool
    # Mail to it has bounced, so no code can reach it.
    undeliverable: bool
    # It's the connected Google account's address, so removing it disconnects Google.
    google: bool


class UserEmailAdd(BaseModel):
    email: EmailStr


class UserEmailVerify(BaseModel):
    challenge_token: str
    code: str = Field(max_length=32)
    # For a new address; left out, a school or personal one is recognized by its domain.
    label: EmailLabel | None = None


class UserEmailUpdate(BaseModel):
    label: EmailLabel | None = None
    is_primary: Literal[True] | None = None
