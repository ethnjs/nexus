"""SQLAlchemy ORM models."""

import enum
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, NamedTuple
from zoneinfo import ZoneInfo

from nanoid import generate as generate_nanoid
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    and_,
    event,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship, selectinload, validates
from sqlalchemy.sql.selectable import ScalarSelect

from app.core.age import meets_age_requirement
from app.core.rooms import derived_floor, room_sort_key
from app.db.session import Base


def generate_public_id() -> str:
    """12-char random string (nanoid's default alphabet is already
    URL-safe), not an auto-increment int — shared by every Form-family
    primary key (Form.id, FormField.id, FormResponse.id, FormAnswer.id) so
    they're all the same recognizable shape, the way option_id already is
    (assign_option_ids's secrets.token_hex(5)). Form.id specifically is also
    referenced directly in URLs (/forms/{id}/edit), a user-facing document
    id rather than an internal implementation detail — the others don't
    appear in a URL today, but there's no reason for them to look or behave
    differently from Form.id since nothing depends on them being sequential."""
    return generate_nanoid(size=12)


def utcnow():
    """Timezone-aware UTC timestamp."""
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# UserSession — backs auth, lets sessions be listed/revoked individually.
# token_hash is SHA-256 (fast, checked every request), not bcrypt.
# last_active_at is display-only, not used in validity checks.
# ---------------------------------------------------------------------------
class UserSession(Base):
    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"))

    token_hash: Mapped[str] = mapped_column(
        String(64), unique=True, index=True
    )  # SHA-256 hex digest

    user_agent: Mapped[str | None] = mapped_column(String(255))
    ip_address: Mapped[str | None] = mapped_column(String(45))  # long enough for IPv6

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_active_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Last time this session entered a step-up code, which only the primary address is sent.
    # Signing in leaves it null.
    code_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The invitation link this sign-in came from, set only when its code went to the primary.
    invitation_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("verification_tokens.id", ondelete="SET NULL")
    )

    user: Mapped["User"] = relationship("User")


# ---------------------------------------------------------------------------
# EmailCode — a 6-digit code challenge (sign-in, sign-up, step-up, and
# admin-issued sign-in). See app/core/email_codes.py for how codes are hashed.
# A sign_up row holds the pending account (email, hashed_password) with no
# user_id; the User is created only when its code is entered.
# ---------------------------------------------------------------------------
class EmailCode(Base):
    __tablename__ = "email_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    purpose: Mapped[str] = mapped_column(
        String(16)
    )  # sign_in, sign_up, step_up, add_email, invitation, admin_sign_in
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("sessions.id", ondelete="CASCADE")
    )
    email: Mapped[str] = mapped_column(String(255), index=True)
    # A pending sign-up: the password, or the Google account and its name, applied at verify.
    hashed_password: Mapped[str | None] = mapped_column(String(255))
    google_sub: Mapped[str | None] = mapped_column(String(255))
    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    code_hash: Mapped[str] = mapped_column(String(255))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    issued_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    # sign_in and invitation: the invitation link it was started from.
    invitation_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("verification_tokens.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---------------------------------------------------------------------------
# VerificationToken — backs undoing an email change, password reset, and invitation links.
# Only the SHA-256 hash is stored (see
# app/core/auth.py _hash_token); raw token is emailed.
# ---------------------------------------------------------------------------
class VerificationToken(Base):
    __tablename__ = "verification_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"))

    token_hash: Mapped[str] = mapped_column(String(255), index=True, unique=True)
    # password_reset, email_change_revert, invitation
    purpose: Mapped[str] = mapped_column(String(32))
    # password_reset: the address the link was sent to, null on links from before it was stored.
    # email_change_revert: the primary at the time of the change, where the link was sent.
    # invitation: the invited address, on the account `user_id`.
    new_email: Mapped[str | None] = mapped_column(String(255))
    # email_change_revert: the change, and what the link restores (`Undo` in app/core/auth.py).
    undo: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # invitation: what it invites them to.
    tournament_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )

    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped["User"] = relationship("User")


# ---------------------------------------------------------------------------
# EmailSuppression — an address SES reported as a permanent bounce or a spam
# complaint. Keyed by address, not user: sign-up codes and invites go
# to addresses with no account. A bounce blocks every email to the address,
# a complaint only the ones the recipient didn't ask for (invites and
# announcements).
# ---------------------------------------------------------------------------
class EmailSuppression(Base):
    __tablename__ = "email_suppressions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    reason: Mapped[Literal["bounce", "complaint"]] = mapped_column(String(16))
    # SES's bounce subtype or complaint feedback type, for admins.
    detail: Mapped[str | None] = mapped_column(String(64))
    ses_message_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------------------
# Announcement — an email an admin sent to every active user. Kept for good,
# unlike its rows in the outbox.
# ---------------------------------------------------------------------------
class Announcement(Base):
    __tablename__ = "announcements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Made by the client for each one it composes, so sending it again does nothing.
    send_key: Mapped[str] = mapped_column(String(36), unique=True)
    subject: Mapped[str] = mapped_column(String(255))
    heading: Mapped[str] = mapped_column(String(255))
    # Markdown, as app/services/markdown.py renders it.
    body: Mapped[str] = mapped_column(Text)
    # Both or neither.
    button_label: Mapped[str | None] = mapped_column(String(64))
    button_url: Mapped[str | None] = mapped_column(String(2048))
    # How many were queued, leaving out blocked addresses.
    recipient_count: Mapped[int] = mapped_column(Integer)
    sent_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    sent_by: Mapped["User | None"] = relationship("User")


# ---------------------------------------------------------------------------
# OutboxEmail — an email waiting for, or finished by, the leader's drain
# (app/core/email_outbox.py). See docs/email-outbox.md.
# ---------------------------------------------------------------------------
class OutboxEmail(Base):
    __tablename__ = "email_outbox"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    to_email: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str] = mapped_column(Text)
    # Which email it is (email_service.EmailKind). Null on rows from before it was recorded.
    kind: Mapped[str | None] = mapped_column(String(32))
    # Hold codes and links, so they're cleared once the row finishes.
    body_text: Mapped[str | None] = mapped_column(Text)
    body_html: Mapped[str | None] = mapped_column(Text)
    # 0 for account email, 1 for invites and announcements; the drain sends the lowest first.
    priority: Mapped[int] = mapped_column(Integer)
    # A complaint blocks it, as for invites (see EmailSuppression).
    unsolicited: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[Literal["queued", "sent", "failed", "skipped"]] = mapped_column(
        String(16), default="queued"
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Database time, as are expires_at and finished_at. A claim moves it forward by the lease.
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(2000))
    ses_message_id: Mapped[str | None] = mapped_column(String(255))
    # What SES reported after sending it.
    report: Mapped[Literal["bounce", "complaint"] | None] = mapped_column(String(16))
    # The code or link the email carries; it's skipped once that's used, replaced, or expired.
    # Cleared once the row finishes.
    email_code_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("email_codes.id", ondelete="CASCADE"), index=True
    )
    verification_token_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("verification_tokens.id", ondelete="CASCADE"), index=True
    )
    announcement_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("announcements.id", ondelete="SET NULL"), index=True
    )
    # The tournament that sent it (`unsolicited`), or that NEXUS's own email is about.
    tournament_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE"), index=True
    )
    actor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    # The audit entry the drain writes once the email is sent or fails, for invites and imports:
    # {"action", "target_type", "target_id", "extra_data"}.
    audit: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    __table_args__ = (
        Index(
            "ix_email_outbox_due",
            "priority",
            "next_attempt_at",
            "id",
            postgresql_where=text("status = 'queued'"),
        ),
    )


# ---------------------------------------------------------------------------
# University — canonical lookup table so free-text names ("OSU" vs "Ohio
# State University") don't fragment. Referenced by both User and Tournament.
# ---------------------------------------------------------------------------
class University(Base):
    __tablename__ = "universities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    abbreviation: Mapped[str | None] = mapped_column(String(32))  # e.g. "USC", "UCLA", "UCI"
    location: Mapped[str | None] = mapped_column(String(255))  # e.g. "Los Angeles, CA"
    # Lowercase, e.g. "ucla.edu", which covers its subdomains too. No two universities share one.
    email_domains: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")

    # Relationships — a university hosts *tracks*, not tournaments: a
    # multi-site tournament has one track per venue (see TournamentTrack).
    tracks: Mapped[list["TournamentTrack"]] = relationship(
        "TournamentTrack", back_populates="university"
    )
    users: Mapped[list["User"]] = relationship("User", back_populates="university")
    alumni_chapter: Mapped["AlumniChapter | None"] = relationship(
        "AlumniChapter", back_populates="university", uselist=False
    )


# ---------------------------------------------------------------------------
# Event Category
# ---------------------------------------------------------------------------
class EventCategory(Base):
    __tablename__ = "event_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)

    events: Mapped[list["Event"]] = relationship(
        "Event", back_populates="category", cascade="all, delete-orphan"
    )


# ---------------------------------------------------------------------------
# Event
# ---------------------------------------------------------------------------
class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    category_id: Mapped[int] = mapped_column(Integer, ForeignKey("event_categories.id"))

    category: Mapped["EventCategory"] = relationship("EventCategory", back_populates="events")
    user_competition_experience: Mapped[list["UserCompetitionExperience"]] = relationship(
        "UserCompetitionExperience",
        back_populates="event",
        foreign_keys="UserCompetitionExperience.event_id",
        passive_deletes=True,
    )
    user_volunteer_experience: Mapped[list["UserVolunteerExperience"]] = relationship(
        "UserVolunteerExperience",
        back_populates="event",
        foreign_keys="UserVolunteerExperience.event_id",
        passive_deletes=True,
    )
    # The two halves of related_events, one per column of the stored pair.
    _related_higher: Mapped[list["Event"]] = relationship(
        "Event",
        secondary="event_relationships",
        primaryjoin="Event.id == EventRelationship.event_id",
        secondaryjoin="Event.id == EventRelationship.related_event_id",
        viewonly=True,
    )
    _related_lower: Mapped[list["Event"]] = relationship(
        "Event",
        secondary="event_relationships",
        primaryjoin="Event.id == EventRelationship.related_event_id",
        secondaryjoin="Event.id == EventRelationship.event_id",
        viewonly=True,
    )

    @property
    def related_events(self) -> list["Event"]:
        return sorted(self._related_lower + self._related_higher, key=lambda e: e.name)

    @classmethod
    def load_related_events(cls, base: Any = None) -> list:
        """Loader options for related_events, which is lazy, chained off `base` when given.
        A query that serializes many events needs them to avoid two queries per event."""
        halves = [selectinload(cls._related_lower), selectinload(cls._related_higher)]
        return halves if base is None else [base.options(*halves)]


# ---------------------------------------------------------------------------
# EventRelationship — two catalog events that cover similar topics (Heredity
# and Designer Genes, Solar System and Astronomy). Symmetric, so each pair is
# stored once with the lower id first; see Event.related_events.
# ---------------------------------------------------------------------------
class EventRelationship(Base):
    __tablename__ = "event_relationships"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_id: Mapped[int] = mapped_column(Integer, ForeignKey("events.id", ondelete="CASCADE"))
    related_event_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("event_id", "related_event_id", name="uq_event_relationship"),
        CheckConstraint("event_id < related_event_id", name="ck_event_relationship_order"),
    )


# ---------------------------------------------------------------------------
# SeasonEvent — admin-curated "this canonical event, in this division, is
# active this year" list. Drives the tournament events bulk-load default
# list (see TournamentEvent); independent of any single tournament.
#
# format/has_impound/has_self_schedule live here rather than on Event because
# the rules change between seasons. TournamentEvent copies them on creation.
# ---------------------------------------------------------------------------
SEASON_FIELDS = ("format", "has_impound", "has_self_schedule")


class SeasonEvent(Base):
    __tablename__ = "season_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_id: Mapped[int] = mapped_column(Integer, ForeignKey("events.id", ondelete="CASCADE"))
    year: Mapped[int] = mapped_column(Integer)
    division: Mapped[str] = mapped_column(String(4))
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    format: Mapped[str | None] = mapped_column(String(16))  # "test" | "hybrid" | "build"
    has_impound: Mapped[bool] = mapped_column(Boolean, default=False)
    has_self_schedule: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    event: Mapped["Event"] = relationship("Event")

    __table_args__ = (UniqueConstraint("event_id", "year", "division", name="uq_season_event"),)


# ---------------------------------------------------------------------------
# User — core identity for volunteers, TDs, and admins.
# role="admin" bypasses all tournament permission checks; "user" is gated by
# tournament roles.
# ---------------------------------------------------------------------------
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    phone: Mapped[str | None] = mapped_column(String(32))
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    pronouns: Mapped[str | None] = mapped_column(String(100))

    # Auth fields
    hashed_password: Mapped[str | None] = mapped_column(
        String(255)
    )  # null = no password; sign-in is still possible via a linked oauth identity
    # TERMS_VERSION (app/core/legal.py) the user last accepted; null until they first accept.
    terms_version: Mapped[str | None] = mapped_column(String(32))
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When a user under 18 confirmed that a parent or guardian agreed to the terms for them.
    parent_consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the user entered a date of birth under 13, which locks the account until an
    # admin deletes it, or reactivates it and clears the date of birth after a typo.
    age_locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    role: Mapped[str] = mapped_column(String(32), default="user")  # "admin" | "user"
    # "active" | "invited" | "deactivated" | "locked". Login allows only
    # "active", so every non-active status denies access identically — the
    # deactivated/locked split records *who* did it: deactivated is the
    # user's own choice (POST /users/me/deactivate/), locked is imposed by an
    # admin. Both are currently admin-only to clear, since there is no
    # logged-out reactivation path; the eventual intent is for deactivated to
    # become self-reversible, which is the only reason the split exists.
    # "invited" is an account made for someone, with no password; signing up
    # or resetting the password with its email claims it and makes it active.
    status: Mapped[str] = mapped_column(String(32), default="active")

    # if a student
    university_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("universities.id"))
    major: Mapped[str | None] = mapped_column(String(255))
    student_status: Mapped[str | None] = mapped_column(
        String(255)
    )  # "Undergraduate", "Graduate", "Non-Student"
    year_level: Mapped[int | None] = mapped_column(Integer)
    graduation_year: Mapped[int | None] = mapped_column(Integer)

    # if not a student
    employer: Mapped[str | None] = mapped_column(String(255))

    has_competition_experience: Mapped[bool | None] = mapped_column(Boolean)
    has_volunteer_experience: Mapped[bool | None] = mapped_column(Boolean)
    # has_stem_experience = Column(Boolean, nullable=True)        # debatable

    shirt_size: Mapped[str | None] = mapped_column(String(16))
    dietary_restriction: Mapped[str | None] = mapped_column(String(500))

    # This user's UI config for surfaces outside any tournament, keyed by
    # surface like TournamentDisplayConfig.config.
    display_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    memberships: Mapped[list["TournamentMembership"]] = relationship(
        "TournamentMembership", back_populates="user", cascade="all, delete-orphan"
    )
    tournaments: Mapped[list["Tournament"]] = relationship(
        "Tournament",
        back_populates="owner",
        foreign_keys="Tournament.owner_id",
        passive_deletes=True,
    )
    competition_experience: Mapped[list["UserCompetitionExperience"]] = relationship(
        "UserCompetitionExperience",
        back_populates="user",
        foreign_keys="UserCompetitionExperience.user_id",
        cascade="all, delete-orphan",
    )
    volunteer_experience: Mapped[list["UserVolunteerExperience"]] = relationship(
        "UserVolunteerExperience",
        back_populates="user",
        foreign_keys="UserVolunteerExperience.user_id",
        cascade="all, delete-orphan",
    )
    university: Mapped["University | None"] = relationship("University", back_populates="users")
    # passive_deletes hands deletion to the DB's ON DELETE rules. Without it
    # the ORM nulls each child's user_id first, which fails on the NOT NULL
    # ones — that's what made users with form responses undeletable.
    chapter_membership: Mapped["ChapterMembership | None"] = relationship(
        "ChapterMembership",
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    join_codes: Mapped[list["JoinCode"]] = relationship(
        "JoinCode", back_populates="creator", passive_deletes=True
    )
    created_forms: Mapped[list["Form"]] = relationship(
        "Form", back_populates="creator", passive_deletes=True
    )
    form_responses: Mapped[list["FormResponse"]] = relationship(
        "FormResponse",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    oauth_identities: Mapped[list["OAuthIdentity"]] = relationship(
        "OAuthIdentity", back_populates="user", passive_deletes=True
    )
    # Loaded with every user, since `email` reads it.
    emails: Mapped[list["UserEmail"]] = relationship(
        "UserEmail",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        order_by="(UserEmail.is_primary.desc(), UserEmail.id)",
    )

    @property
    def primary_email(self) -> "UserEmail":
        return next(row for row in self.emails if row.is_primary)

    # Read-only: change it with set_primary_email (app/core/user_emails.py). A hybrid, because on
    # a plain property `User.email == x` in a query would be False and quietly match nothing.
    @hybrid_property
    def email(self) -> str:
        return self.primary_email.email

    @email.inplace.expression
    @classmethod
    def _email_expression(cls) -> ScalarSelect[str]:
        return (
            select(UserEmail.email)
            .where(UserEmail.user_id == cls.id, UserEmail.is_primary)
            .correlate_except(UserEmail)
            .scalar_subquery()
        )

    @property
    def email_verified(self) -> bool:
        return self.primary_email.verified_at is not None

    @property
    def email_suppression(self) -> "EmailSuppression | None":
        return self.primary_email.suppression

    @property
    def discord_username(self) -> str | None:
        return next(
            (
                identity.username_at_provider
                for identity in self.oauth_identities
                if identity.provider == OAuthProvider.discord
            ),
            None,
        )

    @property
    def has_password(self) -> bool:
        return self.hashed_password is not None


EmailLabel = Literal["school", "work", "personal"]


class UserEmail(Base):
    """One of an account's addresses. Exactly one is the primary, where NEXUS sends its email. The
    index stops a second primary, but only the code (`new_user`) makes sure there's a first."""

    __tablename__ = "user_emails"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    email: Mapped[str] = mapped_column(String(255), unique=True)
    label: Mapped[EmailLabel | None] = mapped_column(String(16))
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    # Null until its owner proves the inbox, and again after a permanent bounce.
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped["User"] = relationship("User", back_populates="emails")

    @property
    def verified(self) -> bool:
        return self.verified_at is not None

    @property
    def google(self) -> bool:
        """Whether this is the connected Google account's address."""
        return any(
            identity.provider == OAuthProvider.google and identity.email_at_provider == self.email
            for identity in self.user.oauth_identities
        )

    suppression: Mapped["EmailSuppression | None"] = relationship(
        "EmailSuppression",
        primaryjoin="foreign(EmailSuppression.email) == UserEmail.email",
        viewonly=True,
        uselist=False,
    )

    __table_args__ = (
        CheckConstraint("email = lower(email)", name="ck_user_emails_lowercase"),
        Index("uq_user_emails_primary", "user_id", unique=True, postgresql_where=is_primary),
    )


class OAuthProvider(enum.StrEnum):
    google = "google"
    discord = "discord"


class OAuthIdentity(Base):
    """One linked external account per provider, keyed on the provider's stable account id
    (Google's `sub`, the Discord user id), never on email or username, which are labels.
    Google can sign in; Discord only links."""

    __tablename__ = "oauth_identities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"))
    provider: Mapped[OAuthProvider] = mapped_column(
        Enum(OAuthProvider, name="oauth_provider", values_callable=lambda e: [m.value for m in e])
    )
    provider_account_id: Mapped[str] = mapped_column(String(255))
    email_at_provider: Mapped[str | None] = mapped_column(String(255))
    username_at_provider: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped["User"] = relationship("User", back_populates="oauth_identities")

    __table_args__ = (
        UniqueConstraint(
            "provider", "provider_account_id", name="uq_oauth_identity_provider_account"
        ),
        UniqueConstraint("provider", "user_id", name="uq_oauth_identity_provider_user"),
    )


# ---------------------------------------------------------------------------
# Competition Experience
# ---------------------------------------------------------------------------
class UserCompetitionExperience(Base):
    __tablename__ = "user_competition_experience"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"))
    event_id: Mapped[int] = mapped_column(Integer, ForeignKey("events.id", ondelete="RESTRICT"))
    school: Mapped[str] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)

    user: Mapped["User"] = relationship("User", back_populates="competition_experience")
    event: Mapped["Event"] = relationship("Event", back_populates="user_competition_experience")


# ---------------------------------------------------------------------------
# UserVolunteerExperience — manual entry only for now
# ---------------------------------------------------------------------------
class UserVolunteerExperience(Base):
    __tablename__ = "user_volunteer_experience"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"))

    # manual add by the user
    tournament_name: Mapped[str] = mapped_column(String(255))
    year: Mapped[int] = mapped_column(Integer)
    event_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("events.id", ondelete="RESTRICT")
    )
    role: Mapped[str] = mapped_column(String(63))

    notes: Mapped[dict[str, Any] | None] = mapped_column(
        JSON
    )  # {"event": custom name, "other": free notes}

    user: Mapped["User"] = relationship("User", back_populates="volunteer_experience")
    event: Mapped["Event | None"] = relationship(
        "Event", back_populates="user_volunteer_experience"
    )


# ---------------------------------------------------------------------------
# AlumniChapter — a regional hub (e.g. "Bay Area") for alumni coordination.
# ---------------------------------------------------------------------------
class AlumniChapter(Base):
    __tablename__ = "alumni_chapters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    university_id: Mapped[int] = mapped_column(Integer, ForeignKey("universities.id"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # Relationships
    university: Mapped["University"] = relationship("University", back_populates="alumni_chapter")
    chapter_memberships: Mapped[list["ChapterMembership"]] = relationship(
        "ChapterMembership", back_populates="alumni_chapter", cascade="all, delete-orphan"
    )
    join_codes: Mapped[list["JoinCode"]] = relationship(
        "JoinCode", back_populates="alumni_chapter", cascade="all, delete-orphan"
    )
    tournament_chapters: Mapped[list["TournamentChapter"]] = relationship(
        "TournamentChapter", back_populates="chapter"
    )
    forms: Mapped[list["Form"]] = relationship(
        "Form", back_populates="chapter", cascade="all, delete-orphan"
    )


# ---------------------------------------------------------------------------
# ChapterMembership — join table, User <-> AlumniChapter.
# ---------------------------------------------------------------------------
class ChapterMembership(Base):
    __tablename__ = "chapter_memberships"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chapter_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("alumni_chapters.id", ondelete="CASCADE")
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )  # one chapter per user
    role: Mapped[str] = mapped_column(String(32), default="member")  # "lead" | "officer" | "member"
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # Relationships
    alumni_chapter: Mapped["AlumniChapter"] = relationship(
        "AlumniChapter", back_populates="chapter_memberships"
    )
    user: Mapped["User"] = relationship("User", back_populates="chapter_membership")


# ---------------------------------------------------------------------------
# Tournament
# ---------------------------------------------------------------------------
class Tournament(Base):
    __tablename__ = "tournaments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(
        String(255)
    )  # excludes year, e.g. "Science Olympiad Invitational"
    short_name: Mapped[str | None] = mapped_column(
        String(64)
    )  # includes abbreviation, e.g. "SoCal", "OC", "LA"

    # When/where/what-division a tournament runs is *not* stored here — it
    # lives on its primary tracks (see TournamentTrack.is_primary) and is
    # derived back onto the tournament by the properties below. A regional
    # can run Day 1 at UCI in division C and Day 2 at Northwood in division B;
    # one location and one date range per tournament could never say that.
    state: Mapped[str] = mapped_column(String(32))
    level: Mapped[str] = mapped_column(
        String(32)
    )  # "regionals" | "state" | "nationals" | "invitational"

    # IANA name (e.g. "America/Los_Angeles"), picked at creation. No update
    # path: shifts are stored as instants, so changing it would move them.
    timezone: Mapped[str] = mapped_column(String(64))

    # Null once the owner's account is deleted — the tournament outlives them
    # as history, and an admin can transfer it to a new owner.
    owner_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )

    # Set only by site admins.
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)

    # Emails per 24 hours, set by site admins. Null means the default; read it through
    # daily_email_limit() in core/tournament/email_quota.py.
    daily_email_limit: Mapped[int | None] = mapped_column(Integer)

    # Read-only history — blocks writes. Owner can unarchive; admin-only once has_ended.
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)

    # Set on a past-due unarchive so the hourly job (tournament/scheduler.py)
    # won't re-archive it. Cleared on re-archive.
    archive_override_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # TD opt-in to collecting each age threshold. Off by default — a member
    # never has to disclose either flag unless the TD turns this on, and even
    # then only after the member explicitly consents (see
    # TournamentMembership.age_consented_at). Independent of each other: a TD
    # can collect just one.
    collect_is_over_18: Mapped[bool] = mapped_column(Boolean, default=False)
    collect_is_over_21: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    owner: Mapped["User | None"] = relationship(
        "User", back_populates="tournaments", foreign_keys=[owner_id]
    )
    events: Mapped[list["TournamentEvent"]] = relationship(
        "TournamentEvent", back_populates="tournament", cascade="all, delete-orphan"
    )
    memberships: Mapped[list["TournamentMembership"]] = relationship(
        "TournamentMembership", back_populates="tournament", cascade="all, delete-orphan"
    )
    tournament_chapters: Mapped[list["TournamentChapter"]] = relationship(
        "TournamentChapter", back_populates="tournament"
    )
    roles: Mapped[list["TournamentRole"]] = relationship(
        "TournamentRole", back_populates="tournament", cascade="all, delete-orphan"
    )
    export_presets: Mapped[list["TournamentExportPreset"]] = relationship(
        "TournamentExportPreset", back_populates="tournament", cascade="all, delete-orphan"
    )
    join_codes: Mapped[list["JoinCode"]] = relationship(
        "JoinCode", back_populates="tournament", cascade="all, delete-orphan"
    )
    audit_log: Mapped[list["AuditLogEntry"]] = relationship(
        "AuditLogEntry", back_populates="tournament", cascade="all, delete-orphan"
    )
    event_shifts: Mapped[list["TournamentShift"]] = relationship(
        "TournamentShift", back_populates="tournament", cascade="all, delete-orphan"
    )
    tracks: Mapped[list["TournamentTrack"]] = relationship(
        "TournamentTrack", back_populates="tournament", cascade="all, delete-orphan"
    )
    buildings: Mapped[list["TournamentBuilding"]] = relationship(
        "TournamentBuilding", back_populates="tournament", cascade="all, delete-orphan"
    )
    forms: Mapped[list["Form"]] = relationship(
        "Form", back_populates="tournament", cascade="all, delete-orphan"
    )
    tournament_forms: Mapped[list["TournamentForm"]] = relationship(
        "TournamentForm", back_populates="tournament", cascade="all, delete-orphan"
    )
    requests: Mapped[list["TournamentRequest"]] = relationship(
        "TournamentRequest", back_populates="tournament", cascade="all, delete-orphan"
    )

    # -----------------------------------------------------------------------
    # Schedule derived from primary tracks.
    #
    # `primary_tracks` is the source of truth for every property below. A
    # tournament is required to have at least one live primary track (enforced
    # by the tracks routes), so in practice none of these return None — the
    # guards are for the flush window where a tournament exists and its first
    # track doesn't yet.
    #
    # Note the split: dates and divisions *aggregate*, while location and
    # university only resolve when there's exactly one primary track. Two
    # venues have no single answer, and inventing one would be a lie —
    # callers with more than one primary track render per-track instead.
    # -----------------------------------------------------------------------
    @property
    def live_tracks(self) -> list["TournamentTrack"]:
        """Every track except ones pending delete. `tracks` (the raw
        relationship) is only for the settings listing, which has to show
        pending-delete tracks so a TD can restore them."""
        return [t for t in self.tracks if not t.is_archived]

    @property
    def primary_tracks(self) -> list["TournamentTrack"]:
        return [t for t in self.live_tracks if t.is_primary]

    @property
    def dates(self) -> list[date]:
        """Every day this tournament actually runs, as a sorted list.

        A *list*, not a range, and this is the whole point: Day 1 on Feb 13
        and Day 2 on Feb 20 means the tournament runs on those two days, not
        for the eight days between them. A range would claim Feb 16 is a
        tournament day, and everything downstream — schedules, shift bounds,
        "when is this" on a card — would inherit the lie. Each track
        contributes its own (usually one-day) range expanded out, so a track
        spanning a weekend still contributes both of its days.
        """
        days: set[date] = set()
        for track in self.primary_tracks:
            if not track.start_date or not track.end_date:
                continue
            day = track.start_date
            while day <= track.end_date:
                days.add(day)
                day += timedelta(days=1)
        return sorted(days)

    # first_day/last_day are bounds, not a schedule — they exist for age
    # derivation ("how old were they when this started"), the auto-archive
    # job ("has the last day passed") and sorting. They are deliberately not
    # serialized: a caller handed both would render them as a range, which is
    # exactly what `dates` exists to prevent.
    @property
    def first_day(self) -> date | None:
        days = self.dates
        return days[0] if days else None

    @property
    def last_day(self) -> date | None:
        days = self.dates
        return days[-1] if days else None

    @property
    def local_today(self) -> date:
        return datetime.now(ZoneInfo(self.timezone)).date()

    @property
    def has_ended(self) -> bool:
        """Its last day is over in its own timezone."""
        return self.last_day is not None and self.last_day < self.local_today

    @property
    def season_year(self) -> int | None:
        """The Science Olympiad season this tournament runs in, named for the
        spring it ends in: a tournament from August 2026 on is in 2027, the
        same number SeasonEvent.year holds."""
        day = self.first_day
        if day is None:
            return None
        return day.year + 1 if day.month >= 8 else day.year

    @property
    def division(self) -> list[str]:
        return sorted({d for t in self.primary_tracks for d in (t.division or [])})

    @property
    def _sole_primary_track(self) -> "TournamentTrack | None":
        tracks = self.primary_tracks
        return tracks[0] if len(tracks) == 1 else None

    @property
    def location(self) -> str | None:
        track = self._sole_primary_track
        return track.location if track else None

    @property
    def university(self) -> "University | None":
        track = self._sole_primary_track
        return track.university if track else None

    @property
    def university_id(self) -> int | None:
        track = self._sole_primary_track
        return track.university_id if track else None


# ---------------------------------------------------------------------------
# TournamentRequest — a TD asking site admins to verify the tournament or raise
# its daily email limit. Reviewed ones are kept as history.
# ---------------------------------------------------------------------------
class TournamentRequest(Base):
    __tablename__ = "tournament_requests"
    __table_args__ = (
        Index(
            "uq_tournament_requests_pending",
            "tournament_id",
            "kind",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[Literal["verification", "email_limit"]] = mapped_column(String(32))
    status: Mapped[Literal["pending", "approved", "declined"]] = mapped_column(
        String(16), default="pending"
    )
    note: Mapped[str] = mapped_column(Text)
    # Only for email_limit. The admin can approve a different number.
    requested_limit: Mapped[int | None] = mapped_column(Integer)
    approved_limit: Mapped[int | None] = mapped_column(Integer)
    decline_reason: Mapped[str | None] = mapped_column(Text)
    requested_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="requests")
    requested_by: Mapped["User | None"] = relationship("User", foreign_keys=[requested_by_id])
    reviewed_by: Mapped["User | None"] = relationship("User", foreign_keys=[reviewed_by_id])


# ---------------------------------------------------------------------------
# TournamentMembership — links a User to a Tournament (their volunteer
# record). Roles/permissions come from TournamentMembershipRole, not a
# column here.
# ---------------------------------------------------------------------------
class PersonAsUser(NamedTuple):
    """A MembershipPerson in User's shape, for the staff responses that read a member's user.
    No account means no id, no experience rows and no other tournaments."""

    first_name: str | None
    last_name: str | None
    email: str | None
    phone: str | None
    pronouns: str | None
    student_status: str | None
    university: "University | None"
    employer: str | None
    year_level: int | None
    major: str | None
    graduation_year: int | None
    shirt_size: str | None
    dietary_restriction: str | None
    competition_experience_text: str | None
    volunteer_experience_text: str | None
    created_at: datetime
    updated_at: datetime
    id: None = None
    competition_experience: tuple = ()
    volunteer_experience: tuple = ()
    memberships: tuple = ()
    emails: tuple = ()
    discord_username: None = None


class HeldRole(NamedTuple):
    """A role as one member holds it: the role row, plus where.

    A plain tuple rather than a mapped class because nothing is stored — it is
    assembled from track_assignments on read. `track_ids` is empty when the
    role is tournament-wide, which already means "every track".
    """

    role: "TournamentRole"
    is_tournament_wide: bool
    track_ids: list[int]


class TournamentMembership(Base):
    __tablename__ = "tournament_memberships"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # Null only for a guest. A pending member's account is linked, but staff see their `person`
    # until they accept.
    user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"))
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )
    source: Mapped[str] = mapped_column(String(32))  # "join_code" | "public" | "manual" | "import"
    # Added by staff on purpose and never asked to make an account, unlike a pending member, or
    # declined an invitation.
    is_guest: Mapped[bool] = mapped_column(Boolean, default=False)
    # When a guest declined their last invitation; cleared when they're invited again.
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Join code redeemed, if source=="join_code". SET NULL on code delete so
    # history survives.
    join_code_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("join_codes.id", ondelete="SET NULL")
    )

    # When the member finished their onboarding path (core/tournament/onboarding.py).
    # A snapshot nothing gates on: sequence changes recompute it, role changes
    # only catch up at the next progress call.
    onboarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Null while an invited member hasn't accepted (staff see their `person` until then), and
    # always for a guest. See backend/docs/guests-and-pending-members.md.
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow)

    # Consent covers both is_over_18 and is_over_21. Null is unanswered: refusing consent deletes
    # the membership. Separate from accepted_at because a TD can start collecting age after members
    # have accepted, and they're asked then.
    age_consented_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    notes: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    # Relationships
    user: Mapped["User | None"] = relationship("User", back_populates="memberships")
    person: Mapped["MembershipPerson | None"] = relationship(
        "MembershipPerson", back_populates="membership", cascade="all, delete-orphan"
    )
    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="memberships")
    track_assignments: Mapped[list["TournamentTrackAssignment"]] = relationship(
        "TournamentTrackAssignment",
        back_populates="membership",
        cascade="all, delete-orphan",
    )

    @property
    def is_invited(self) -> bool:
        """The member's account waits for its owner to sign up and claim it."""
        return self.user is not None and self.user.status == "invited"

    @property
    def is_pending(self) -> bool:
        return self.accepted_at is None and not self.is_guest

    @property
    def is_declined(self) -> bool:
        return self.declined_at is not None

    @property
    def member_user(self) -> "User | PersonAsUser | None":
        """Who staff see: what was entered for a guest or pending member, else the account."""
        if self.person is not None:
            return self.person.as_user()
        return self.user

    @property
    def age_disclosure(self) -> str | None:
        """The API's name for age_consented_at: "consented", or null when unanswered."""
        return "consented" if self.age_consented_at is not None else None

    @property
    def held_roles(self) -> list["TournamentRole"]:
        """Every distinct role this member holds, anywhere in the tournament.

        Distinct because one role produces several rows — a grant on each
        track, plus a row per event or zone they cover — and every reader
        wants the role once. Ordered by rank then label so a roles cell
        renders the same way twice running, highest authority first.

        Track-blind on purpose: permissions and rank are tournament-wide
        (#83), so the callers that matter — get_user_permissions,
        get_highest_rank — must not care which day a role was granted on.
        """
        seen: dict[int, TournamentRole] = {}
        for assignment in self.track_assignments:
            if assignment.role_id not in seen:
                seen[assignment.role_id] = assignment.role
        return sorted(seen.values(), key=lambda role: (role.rank, role.label))

    # Read-only alias. Several response schemas map `roles` straight off the
    # ORM object via from_attributes, and without this they silently serialize
    # an empty list rather than failing — which is how a missing attribute
    # turns into "this member has no roles" instead of an error.
    roles = held_roles

    @property
    def held_role_details(self) -> list["HeldRole"]:
        """held_roles, plus where each role is held — what the roster's roles
        cell needs to hang track pills off a role (#83).

        A role is wide if *any* of its rows is: one tournament-wide grant
        already makes it apply everywhere, so listing that role's incidental
        per-track rows beside it would read as a narrower claim than the truth.
        """
        wide: set[int] = set()
        tracks: dict[int, set[int]] = {}
        for assignment in self.track_assignments:
            if assignment.is_tournament_wide:
                wide.add(assignment.role_id)
            elif assignment.tournament_track_id is not None:
                tracks.setdefault(assignment.role_id, set()).add(assignment.tournament_track_id)
        return [
            HeldRole(
                role=role,
                is_tournament_wide=role.id in wide,
                track_ids=[] if role.id in wide else sorted(tracks.get(role.id, ())),
            )
            for role in self.held_roles
        ]

    def roles_on_track(self, track_id: int) -> list["TournamentRole"]:
        """The distinct roles this member holds on one track.

        A tournament-wide role counts on every track — it is held across the
        whole tournament by definition, so a per-track column omitting it
        would be claiming the member lacks it that day.
        """
        seen: dict[int, TournamentRole] = {}
        for assignment in self.track_assignments:
            if assignment.is_tournament_wide or assignment.tournament_track_id == track_id:
                seen.setdefault(assignment.role_id, assignment.role)
        return sorted(seen.values(), key=lambda role: (role.rank, role.label))

    # No `roles` relationship any more. A member's roles are not stored — they
    # are the distinct roles across their track assignments, which is what makes
    # being staffed and holding a role one fact rather than two (#83). Read them
    # through `held_roles` below, or query track_assignments for the rows.
    join_code: Mapped["JoinCode | None"] = relationship("JoinCode")
    availability_shifts: Mapped[list["TournamentMembershipAvailability"]] = relationship(
        "TournamentMembershipAvailability",
        back_populates="membership",
        cascade="all, delete-orphan",
    )
    lunch_selections: Mapped[list["TournamentMembershipLunch"]] = relationship(
        "TournamentMembershipLunch", back_populates="membership", cascade="all, delete-orphan"
    )
    track_statuses: Mapped[list["TournamentMembershipTrackStatus"]] = relationship(
        "TournamentMembershipTrackStatus", back_populates="membership", cascade="all, delete-orphan"
    )
    event_preferences: Mapped[list["TournamentMembershipEventPreference"]] = relationship(
        "TournamentMembershipEventPreference",
        back_populates="membership",
        cascade="all, delete-orphan",
    )
    form_responses: Mapped[list["FormResponse"]] = relationship(
        "FormResponse",
        back_populates="membership",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    # Staffing rows only — a member panel asks "what are they on", not "what
    # roles do they hold", which is held_roles. Read-only: every write goes
    # through track_assignments, which owns the cascade; a second writable path
    # to one table lets each silently undo the other.
    assignments: Mapped[list["TournamentTrackAssignment"]] = relationship(
        "TournamentTrackAssignment",
        primaryjoin=(
            "and_(TournamentTrackAssignment.membership_id == TournamentMembership.id, "
            "TournamentTrackAssignment.tournament_event_id.isnot(None))"
        ),
        foreign_keys="TournamentTrackAssignment.membership_id",
        viewonly=True,
    )

    # Age is measured against the tournament's first day, which is derived
    # from its primary tracks rather than stored. `first_day`, not the `dates`
    # list: someone's age on the day the tournament opens is what a minimum-age
    # rule means. A TBD tournament falls back to today in its own timezone.
    @property
    def _age_reference_day(self) -> date:
        first_day = self.tournament.first_day
        if first_day is not None:
            return first_day
        return self.tournament.local_today

    @hybrid_property
    def is_over_18(self) -> bool | None:
        if self.user is None or self.user.date_of_birth is None:
            return None

        return meets_age_requirement(self.user.date_of_birth, self._age_reference_day, 18)

    @hybrid_property
    def is_over_21(self) -> bool | None:
        if self.user is None or self.user.date_of_birth is None:
            return None

        return meets_age_requirement(self.user.date_of_birth, self._age_reference_day, 21)

    # No .expression variants, so no server-side age filtering — and now
    # doubly so: first_day is a Python-side aggregate over tracks, not a
    # column SQL could compare against.

    __table_args__ = (
        UniqueConstraint("user_id", "tournament_id", name="uq_user_tournament"),
        CheckConstraint(
            "NOT is_guest OR (user_id IS NULL AND accepted_at IS NULL)",
            name="ck_membership_guest_unlinked",
        ),
        CheckConstraint("is_guest OR user_id IS NOT NULL", name="ck_membership_linked"),
        CheckConstraint("is_guest OR declined_at IS NULL", name="ck_membership_declined_guest"),
    )


# ---------------------------------------------------------------------------
# MembershipPerson — who a guest or pending member is, as staff or an import entered them.
# Mirrors User's contact and profile columns. Deleted once the member accepts, when their
# account takes over.
# ---------------------------------------------------------------------------
class MembershipPerson(Base):
    __tablename__ = "membership_people"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    membership_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_memberships.id", ondelete="CASCADE"), unique=True
    )
    # Repeats the membership's, so an email can be unique per tournament.
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )
    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(32))
    pronouns: Mapped[str | None] = mapped_column(String(100))
    student_status: Mapped[str | None] = mapped_column(String(255))
    university_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("universities.id", ondelete="SET NULL")
    )
    employer: Mapped[str | None] = mapped_column(String(255))
    year_level: Mapped[int | None] = mapped_column(Integer)
    major: Mapped[str | None] = mapped_column(String(255))
    graduation_year: Mapped[int | None] = mapped_column(Integer)
    shirt_size: Mapped[str | None] = mapped_column(String(16))
    dietary_restriction: Mapped[str | None] = mapped_column(String(500))
    # Free text, unlike an account's per-event experience rows.
    competition_experience: Mapped[str | None] = mapped_column(Text)
    volunteer_experience: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    membership: Mapped["TournamentMembership"] = relationship(
        "TournamentMembership", back_populates="person"
    )
    university: Mapped["University | None"] = relationship("University")

    def as_user(self) -> PersonAsUser:
        return PersonAsUser(
            first_name=self.first_name,
            last_name=self.last_name,
            email=self.email,
            phone=self.phone,
            pronouns=self.pronouns,
            student_status=self.student_status,
            university=self.university,
            employer=self.employer,
            year_level=self.year_level,
            major=self.major,
            graduation_year=self.graduation_year,
            shirt_size=self.shirt_size,
            dietary_restriction=self.dietary_restriction,
            competition_experience_text=self.competition_experience,
            volunteer_experience_text=self.volunteer_experience,
            created_at=self.created_at,
            updated_at=self.updated_at,
        )

    __table_args__ = (
        Index(
            "uq_membership_person_email",
            "tournament_id",
            func.lower(email),
            unique=True,
            postgresql_where=email.is_not(None),
        ),
    )


# ---------------------------------------------------------------------------
# TournamentRole — one row per TD-definable role (e.g. "Test Writer"),
# carrying permission strings and a rank that bounds staff-management actions.
# ---------------------------------------------------------------------------
class TournamentRole(Base):
    __tablename__ = "tournament_roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )
    label: Mapped[str] = mapped_column(String(255))  # human-readable name

    # Strings from ALL_PERMISSIONS (core/permissions.py). JSON, not a junction
    # table — permissions are a small fixed enum, no relational benefit.
    permissions: Mapped[list[str]] = mapped_column(JSON, default=list)

    # Lower = higher authority; ties allowed. Bounds what MANAGE_ROLES can
    # touch. Owner isn't a role — sits above rank 1 structurally.
    rank: Mapped[int] = mapped_column(Integer)

    # What this role is in each external system the exports feed (#108).
    # Strings, not enums — see TORUS_ROLES / DUOSMIUM_ROLES in core/tournament/roles.py.
    torus_role: Mapped[str | None] = mapped_column(String(32))
    duosmium_role: Mapped[str | None] = mapped_column(String(32))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="roles")
    # Read-only: every row carrying this role lives in
    # tournament_track_assignments now, and deleting the role still clears
    # them through that table's own CASCADE.
    memberships: Mapped[list["TournamentTrackAssignment"]] = relationship(
        "TournamentTrackAssignment",
        primaryjoin="TournamentTrackAssignment.role_id == TournamentRole.id",
        foreign_keys="TournamentTrackAssignment.role_id",
        viewonly=True,
    )

    # Not a column: with_member_counts() fills it in for RoleRead.
    member_count = 0

    __table_args__ = (UniqueConstraint("tournament_id", "label", name="uq_tournament_role_label"),)


# ---------------------------------------------------------------------------
# TournamentExportPreset — a saved custom export (#110), shared by every
# staff member of the tournament. The built-in presets (TORUS, Duosmium,
# email list) live in frontend code, never here.
#
# Rows are built client-side from the roster, so this only stores the recipe:
# the export's shape and who it covers (its own filters, never the page's).
# Validated on write and read leniently: a deleted track or form field leaves
# an inert column behind, never a 500.
# ---------------------------------------------------------------------------
EMPTY_FILTER: dict[str, Any] = {"op": "and", "conditions": []}
_EMPTY_FILTER_SQL = text("""'{"op": "and", "conditions": []}'::json""")


class TournamentExportPreset(Base):
    __tablename__ = "tournament_export_presets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tournament_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tournaments.id", ondelete="CASCADE"),
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255))
    # What one row is: "member" | "event" (an event and its members).
    row_type: Mapped[str] = mapped_column(String(16))
    # Ordered [{"key": "email"}, {"key": "track_shifts:3", "mode": "times"}].
    # Objects, not strings, so a column can carry its own options.
    columns: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # FilterGroups in the roster's and the events table's vocabularies, the
    # same shape display_config stores under `filter`.
    member_filter: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=lambda: dict(EMPTY_FILTER), server_default=_EMPTY_FILTER_SQL
    )
    event_filter: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=lambda: dict(EMPTY_FILTER), server_default=_EMPTY_FILTER_SQL
    )
    # [{"field": <column key>, "direction": "asc" | "desc"}], in precedence order.
    sorts: Mapped[list[Any]] = mapped_column(JSON, default=list)
    include_header: Mapped[bool] = mapped_column(Boolean, default=True)
    # Where the one-click export sends it: "copy" | "csv" | "txt".
    output_type: Mapped[str] = mapped_column(String(8), default="copy", server_default="copy")
    # Null once the creator's account is deleted; the preset stays.
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="export_presets")

    __table_args__ = (
        UniqueConstraint("tournament_id", "name", name="uq_tournament_export_preset_name"),
    )


# ---------------------------------------------------------------------------
# TournamentDisplayConfig — one viewer's UI config for a tournament's surfaces,
# keyed by surface: {"members_table": {"columns": [...], "filter": {...}}}.
# Kept off TournamentMembership because site admins use a tournament without
# joining it. Unknown surfaces and namespaces are ignored on read: a deleted
# track leaves a dangling "track:3" behind.
# ---------------------------------------------------------------------------
class TournamentDisplayConfig(Base):
    __tablename__ = "tournament_display_configs"

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


# ---------------------------------------------------------------------------
# SavedFilter — a named filter one viewer saved on one table. Tournament
# tables scope it to the tournament (its values are that tournament's ids);
# site-wide tables like the admin users table leave tournament_id null.
# ---------------------------------------------------------------------------
class SavedFilter(Base):
    __tablename__ = "saved_filters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    tournament_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE"), index=True
    )
    # The table's surface key without a tab suffix, so every tab shares them.
    surface: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(100))
    # A FilterGroup, the same shape display_config stores under `filter`.
    filter: Mapped[dict[str, Any]] = mapped_column(JSON)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "tournament_id",
            "surface",
            "name",
            name="uq_saved_filter_name",
            postgresql_nulls_not_distinct=True,
        ),
    )


# ---------------------------------------------------------------------------
# JoinCode — shared invite-link mechanism for tournaments and chapters.
# Exactly one of tournament_id/chapter_id is set (ck_join_code_one_target),
# so a single /join lookup resolves the right onboarding flow.
# ---------------------------------------------------------------------------
class JoinCode(Base):
    __tablename__ = "join_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tournament_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )
    chapter_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("alumni_chapters.id", ondelete="CASCADE")
    )
    # Null once the creator's account is deleted; the code keeps working.
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    code: Mapped[str] = mapped_column(String(8), unique=True)
    label: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    use_count: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (
        CheckConstraint(
            "(tournament_id IS NOT NULL) != (chapter_id IS NOT NULL)",
            name="ck_join_code_one_target",
        ),
    )

    tournament: Mapped["Tournament | None"] = relationship(
        "Tournament", back_populates="join_codes"
    )
    alumni_chapter: Mapped["AlumniChapter | None"] = relationship(
        "AlumniChapter", back_populates="join_codes"
    )
    creator: Mapped["User | None"] = relationship("User", back_populates="join_codes")
    # Granted tournament-wide on redeem. Only roles with no permissions can be
    # attached, and one that gains permissions later is skipped at redeem.
    roles: Mapped[list["TournamentRole"]] = relationship(
        "TournamentRole", secondary="join_code_roles", order_by="TournamentRole.rank"
    )


# ---------------------------------------------------------------------------
# JoinCodeRole — bridge table: JoinCode <-> TournamentRole.
# ---------------------------------------------------------------------------
class JoinCodeRole(Base):
    __tablename__ = "join_code_roles"

    join_code_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("join_codes.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_roles.id", ondelete="CASCADE"), primary_key=True
    )


# ---------------------------------------------------------------------------
# Audit Log Entry
# Per-tournament audit trail
# actor_id includes the Owner with no special case (Owner isn't a role, but
# still shows up as the actor on rows they trigger).
# ---------------------------------------------------------------------------
class AuditLogEntry(Base):
    __tablename__ = "audit_log_entries"
    __table_args__ = (Index("ix_audit_log_entries_tournament_id_id", "tournament_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )
    # Null once the actor's account is deleted — the entry stays as history —
    # and for an auto-archive of a tournament whose owner was deleted.
    actor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    # Copied when the entry is written, so the log still names the actor after
    # their account is deleted. The privacy policy promises this.
    actor_name: Mapped[str | None] = mapped_column(String(255))
    actor_email: Mapped[str | None] = mapped_column(String(255))
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str | None] = mapped_column(
        String(64)
    )  # e.g. "membership", "role", "join_code"
    target_id: Mapped[int | None] = mapped_column(Integer)
    extra_data: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="audit_log")


class UserAuditEntry(Base):
    """One security log entry. Kept after its user is deleted, so the names and emails are copied
    when it's written; only an under-13 account's entries are erased with it."""

    __tablename__ = "user_audit_entries"
    __table_args__ = (Index("ix_user_audit_entries_user_id_id", "user_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Whose account it's about.
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    user_name: Mapped[str | None] = mapped_column(String(255))
    user_email: Mapped[str] = mapped_column(String(255))
    # The same user, unless by_admin.
    actor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    actor_name: Mapped[str | None] = mapped_column(String(255))
    actor_email: Mapped[str] = mapped_column(String(255))
    by_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    action: Mapped[str] = mapped_column(String(64))
    extra_data: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Whoever acted. Users see only their own, and admins only those of an admin's action: the
    # privacy policy promises that staff don't see a user's.
    session_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("sessions.id", ondelete="SET NULL")
    )
    ip_address: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------------------
# Tournament Event
# ---------------------------------------------------------------------------
class TournamentEvent(Base):
    __tablename__ = "tournament_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )

    # A custom (event_id-less) event's name, or a catalog-linked one's
    # tournament-level override of the catalog name (null = use the catalog's).
    name: Mapped[str | None] = mapped_column(String(255))
    division: Mapped[str | None] = mapped_column(String(4))  # "A" | "B" | "C"
    event_type: Mapped[str] = mapped_column(String(32), default="standard")  # "standard" | "trial"
    # Copied from the matching SeasonEvent on creation, then the TD's to edit.
    format: Mapped[str | None] = mapped_column(String(16))  # "test" | "hybrid" | "build"
    has_impound: Mapped[bool] = mapped_column(Boolean, default=False)
    has_self_schedule: Mapped[bool] = mapped_column(Boolean, default=False)

    # Canonical event table link — SET NULL on delete so custom (event_id-less)
    # events are just the default, not a broken reference.
    event_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("events.id", ondelete="SET NULL")
    )

    # No building/room/floor and no volunteers_needed. Where an event happens
    # and how many people it wants are both per *track*: one event runs in
    # Rowland 210 on Day 1 and Steinhaus 105 on Day 2, and wants a different
    # mix of roles on each. Both now live on the event<->track link and its
    # staffing needs — see TournamentEventTrack. A single column here could
    # only ever hold one day's answer, and silently claimed it was every
    # day's.

    # No start_time/end_time: an event's schedule is the union of the shifts
    # attached to it (see `days`). Its own times were a second, unreliable
    # answer to the same question — nullable through planning, and free to
    # disagree with the shifts people actually sign up for.

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="events")
    event: Mapped["Event | None"] = relationship("Event")
    # Chronological, not attach order. The assignments board lays these out
    # left to right as a timeline and indexes its bars by position, so the
    # order they arrive in *is* the schedule as far as any reader is
    # concerned — attaching Impound (7-8am) after Morning put it last and
    # printed the day as 8am, 12pm, 4pm, 8am. `start` is a full datetime, so
    # this orders a multi-day event's shifts correctly too.
    shifts: Mapped[list["TournamentShift"]] = relationship(
        "TournamentShift",
        secondary="tournament_event_shifts",
        back_populates="tournament_events",
        order_by="(TournamentShift.start, TournamentShift.id)",
    )
    # Which tracks this event runs on. Explicit rather than derived through
    # shifts: a cosmetic track (Test Writing) has no shifts by construction,
    # so a shift-derived link could never reach it — and Circuits genuinely
    # belongs to both Test Writing and Day 1.
    # Ordered by date so EventRead renders an event's tracks in schedule
    # order; cosmetic tracks (no start_date) sort last.
    # Read-only. The link row carries data of its own (see
    # TournamentEventTrack), so every write goes through `track_details`
    # below; leaving this writable too would give SQLAlchemy two paths to the
    # same rows and let one silently undo the other. Still the shape almost
    # every reader wants — the track objects, in schedule order.
    tracks: Mapped[list["TournamentTrack"]] = relationship(
        "TournamentTrack",
        secondary="tournament_event_tracks",
        viewonly=True,
        order_by="(TournamentTrack.start_date, TournamentTrack.id)",
    )
    # The link rows themselves, and the only writable side of the pairing.
    # Unordered on purpose: ordering by the track's date needs a join this
    # relationship can't express, and the readers that care sort on the way
    # out.
    track_details: Mapped[list["TournamentEventTrack"]] = relationship(
        "TournamentEventTrack",
        back_populates="tournament_event",
        cascade="all, delete-orphan",
    )
    # Read-only, like every view onto track assignments. Deleting an event
    # still removes these: its link rows cascade, and the assignment's
    # composite FK cascades from those.
    assignments: Mapped[list["TournamentTrackAssignment"]] = relationship(
        "TournamentTrackAssignment",
        primaryjoin="TournamentTrackAssignment.tournament_event_id == TournamentEvent.id",
        foreign_keys="TournamentTrackAssignment.tournament_event_id",
        viewonly=True,
    )

    @property
    def display_name(self) -> str | None:
        """The name to show for this event. `name` is the only name a custom
        (event_id-less) event has, and on a catalog-linked one an optional
        tournament-level override of the catalog's — null there means "use
        the catalog's", so reading `.name` directly renders it nameless."""
        return self.name or (self.event.name if self.event else None)

    __table_args__ = (
        Index(
            "uq_tournament_event_catalog_division",
            "tournament_id",
            "event_id",
            "division",
            unique=True,
            postgresql_where=(event_id.isnot(None)),
        ),
    )


# ---------------------------------------------------------------------------
# TournamentShift — a tournament-scoped time window (e.g. "Shift 1, 8am-12pm")
# that can be attached to one or more TournamentEvents via the
# tournament_event_shifts bridge table.
# ---------------------------------------------------------------------------
class TournamentShift(Base):
    __tablename__ = "tournament_shifts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )
    # Which day of the tournament this shift belongs to. Required, and always
    # a *primary* track: a shift is a time range, and only a primary track has
    # dates for it to fall inside. A cosmetic track (Test Writing) has no
    # schedule and therefore no shifts — which is exactly why events reach it
    # through tournament_event_tracks rather than through shifts.
    track_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tournament_tracks.id", ondelete="CASCADE"),
        index=True,
    )
    label: Mapped[str] = mapped_column(String(255))
    start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="event_shifts")
    track: Mapped["TournamentTrack"] = relationship("TournamentTrack", back_populates="shifts")
    tournament_events: Mapped[list["TournamentEvent"]] = relationship(
        "TournamentEvent", secondary="tournament_event_shifts", back_populates="shifts"
    )
    membership_availabilities: Mapped[list["TournamentMembershipAvailability"]] = relationship(
        "TournamentMembershipAvailability",
        back_populates="tournament_shift",
        cascade="all, delete-orphan",
    )
    assignments: Mapped[list["TournamentTrackAssignment"]] = relationship(
        "TournamentTrackAssignment",
        primaryjoin="TournamentTrackAssignment.tournament_shift_id == TournamentShift.id",
        foreign_keys="TournamentTrackAssignment.tournament_shift_id",
        viewonly=True,
    )

    # Read by TournamentShiftRead — how many events this shift is attached
    # to, for the delete-confirm warning. Callers that list many shifts
    # should eager-load tournament_events (see list_shifts) to avoid N+1.
    @property
    def event_count(self) -> int:
        return len(self.tournament_events)

    __table_args__ = (
        # Redundant on its own (id is already the PK), and here only so an
        # assignment can carry a composite FK against it — that is what makes
        # the database, rather than every write path, the thing that stops a
        # row naming a shift on one track and a track on another.
        UniqueConstraint("id", "track_id", name="uq_tournament_shift_id_track"),
        # Labels only need to disambiguate within a track — "Morning" on Day 1
        # and "Morning" on Day 2 aren't the same shift, so the constraint is
        # scoped to track_id rather than tournament_id.
        UniqueConstraint("track_id", "label", name="uq_tournament_shift_track_label"),
    )


# ---------------------------------------------------------------------------
# TournamentTrack — a TD-managed volunteer track such as Test Writing or
# Day 1. Form fields reference the track's stable database ID in their key and
# config, so `name` can change without invalidating historical answers or
# statuses.
#
# A track is the scope key for everything schedule-shaped: shifts hang off it,
# and every reserved form field (availability/lunch/event preference) names
# one. Two kinds:
#
#   primary    an actual competition day at a venue. Must carry start_date,
#              end_date, exactly one of university_id/location, and at least
#              one division — the tournament derives its own when/where/what
#              from these (see Tournament.primary_tracks). Only these may
#              have shifts.
#   cosmetic   an undated workstream like Test Writing or Review. No dates,
#              no venue, no division, and therefore no shifts or availability
#              — but it can still carry status, lunch and event preferences.
# ---------------------------------------------------------------------------
class TournamentTrack(Base):
    __tablename__ = "tournament_tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(255))

    # See the class docstring. Nullable at the DB level because a cosmetic
    # track legitimately has none of the four, and because a primary track
    # uses their absence to say TBD; the primary-track invariant is enforced
    # in the schema layer and the tracks routes.
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    university_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("universities.id"))
    location: Mapped[str | None] = mapped_column(String(255))
    division: Mapped[list[str] | None] = mapped_column(JSON)  # list of "A" | "B" | "C"

    # Pending delete, not a TD-facing archive. Set only by DELETE /tracks/
    # when TD-authored references (shifts, form fields) still point here; the
    # track disappears from every member- and roster-facing response and is
    # hard-deleted automatically once the last such reference is repointed.
    # A TD can restore it from tournament settings until that happens.
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    # The role the assignments board grants when a member is placed on this
    # track with no role picked yet — Test Writing's default is Test Writer,
    # a competition day's is more often a general volunteer role. SET NULL
    # rather than a blocking FK: deleting a role a track defaults to should
    # not be blocked by that default, just clear it.
    default_role_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tournament_roles.id", ondelete="SET NULL")
    )
    # The role a zone assignment grants when none is named. Separate from
    # default_role_id, which is for placing someone on the track itself.
    zone_default_role_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tournament_roles.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="tracks")
    university: Mapped["University | None"] = relationship("University", back_populates="tracks")
    default_role: Mapped["TournamentRole | None"] = relationship(
        "TournamentRole", foreign_keys=[default_role_id]
    )
    zone_default_role: Mapped["TournamentRole | None"] = relationship(
        "TournamentRole", foreign_keys=[zone_default_role_id]
    )
    shifts: Mapped[list["TournamentShift"]] = relationship(
        "TournamentShift", back_populates="track", cascade="all, delete-orphan"
    )
    # Read-only for the same reason TournamentEvent.tracks is — this is the
    # other half of the same secondary, and writes belong to the link rows.
    events: Mapped[list["TournamentEvent"]] = relationship(
        "TournamentEvent",
        secondary="tournament_event_tracks",
        viewonly=True,
    )
    buildings: Mapped[list["TournamentBuilding"]] = relationship(
        "TournamentBuilding", secondary="tournament_building_tracks", back_populates="tracks"
    )
    member_statuses: Mapped[list["TournamentMembershipTrackStatus"]] = relationship(
        "TournamentMembershipTrackStatus", back_populates="track", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("tournament_id", "name", name="uq_tournament_track_name"),
        # Redundant on its own (id is the PK), and here only so a zone can
        # carry a composite FK against it — that is what stops a zone naming
        # a track from another tournament. Same device as
        # uq_tournament_shift_id_track.
        UniqueConstraint("id", "tournament_id", name="uq_tournament_track_id_tournament"),
    )


# At most one of university_id/location, and only on a primary track — a
# cosmetic track has neither, and a primary track with neither is TBD.
# Checked at flush rather than per-attribute so swapping one for the other
# doesn't trip on a false-invalid intermediate state. Moved here from
# Tournament when venues became per-track.
@event.listens_for(TournamentTrack, "before_insert")
@event.listens_for(TournamentTrack, "before_update")
def _validate_track_source(mapper, connection, target: "TournamentTrack"):
    univ = bool(target.university_id)
    loc = bool(target.location)
    if univ and loc:
        raise ValueError("A track must have only one of university_id or location, not both.")
    # A primary track with neither is not an error — that's how it says TBD.
    if not target.is_primary and (univ or loc):
        raise ValueError("Only a primary track can have a university_id or location.")


# ---------------------------------------------------------------------------
# TournamentBuilding — a physical building an event can be held in.
#
# Tournament-scoped and *tagged* with the tracks it is available on, rather
# than owned by one track. A regional running both days at one venue enters
# its buildings once; one running Day 1 at UCI and Day 2 at Northwood tags
# each building with the day it belongs to, and nothing can put a Day 1 event
# in a Northwood-only building.
# ---------------------------------------------------------------------------
class TournamentBuilding(Base):
    __tablename__ = "tournament_buildings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tournament_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tournaments.id", ondelete="CASCADE"),
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255))
    # What event locations show when set ("RH 210"); the name otherwise.
    short_name: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="buildings")
    # Ordered by date so a building lists its tracks in schedule order, the
    # same way TournamentEvent.tracks does; cosmetic tracks sort last.
    tracks: Mapped[list["TournamentTrack"]] = relationship(
        "TournamentTrack",
        secondary="tournament_building_tracks",
        back_populates="buildings",
        order_by="(TournamentTrack.start_date, TournamentTrack.id)",
    )
    # Unordered here: SQL can't sort "9" before "10". Readers sort with
    # room_sort_key.
    rooms: Mapped[list["TournamentRoom"]] = relationship(
        "TournamentRoom",
        back_populates="building",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        UniqueConstraint("tournament_id", "name", name="uq_tournament_building_name"),
    )


# ---------------------------------------------------------------------------
# TournamentRoom — a room inside a building.
#
# Belongs to the building, not to a track: a room is available on every track
# its building is tagged with.
# ---------------------------------------------------------------------------
class TournamentRoom(Base):
    __tablename__ = "tournament_rooms"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    building_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_buildings.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(64))
    # Null means derive it from the name; set for a room whose number doesn't
    # start with its floor.
    floor: Mapped[str | None] = mapped_column(String(64))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    building: Mapped["TournamentBuilding"] = relationship(
        "TournamentBuilding", back_populates="rooms"
    )

    @property
    def effective_floor(self) -> str | None:
        return self.floor or derived_floor(self.name)

    # Case-insensitive, so "Lab" and "lab" can't both exist; imports match
    # rooms by name regardless of case.
    __table_args__ = (
        Index("uq_tournament_room_name", "building_id", func.lower(name), unique=True),
    )


# ---------------------------------------------------------------------------
# TournamentBuildingTrack — bridge table: TournamentBuilding <-> TournamentTrack.
#
# Which days a building is in use on. An event can only be placed in its
# rooms on these tracks; the event write route checks that.
# ---------------------------------------------------------------------------
class TournamentBuildingTrack(Base):
    __tablename__ = "tournament_building_tracks"

    building_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_buildings.id", ondelete="CASCADE"), primary_key=True
    )
    track_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_tracks.id", ondelete="CASCADE"), primary_key=True
    )


# ---------------------------------------------------------------------------
# TournamentEventShift — bridge table: TournamentEvent <-> TournamentShift.
# ---------------------------------------------------------------------------
class TournamentEventShift(Base):
    __tablename__ = "tournament_event_shifts"

    tournament_event_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_events.id", ondelete="CASCADE"), primary_key=True
    )
    tournament_shift_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_shifts.id", ondelete="CASCADE"), primary_key=True
    )


# ---------------------------------------------------------------------------
# TournamentEventTracks — bridge table: TournamentEvent <-> TournamentTrack.
#
# Which tracks an event runs on. Not derivable from shifts: a cosmetic track
# has no shifts, so Test Writing could never hold an event under a derived
# rule. Writing an event's shift set auto-adds those shifts' tracks here;
# clearing a shift never removes one, since a TD reshuffling a schedule
# shouldn't silently lose track membership.
#
# An association object rather than a plain secondary table: the link is
# about to carry where the event physically happens on that track, which is
# per-pair data with nowhere else to live. Both `TournamentEvent.tracks` and
# `TournamentTrack.events` are therefore viewonly, and this is the one
# writable path to these rows.
# ---------------------------------------------------------------------------
class TournamentEventTrack(Base):
    __tablename__ = "tournament_event_tracks"

    tournament_event_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_events.id", ondelete="CASCADE"), primary_key=True
    )
    track_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_tracks.id", ondelete="CASCADE"), primary_key=True
    )

    # Where the event happens on this track: its rooms, which name the
    # building. The event write route keeps them in one building that is on
    # this track. No rooms means not placed yet.
    rooms: Mapped[list["TournamentRoom"]] = relationship(
        "TournamentRoom", secondary="tournament_event_track_rooms"
    )
    # An override: null means "derive it from the rooms" (see effective_floor).
    floor: Mapped[str | None] = mapped_column(String(64))

    @property
    def building(self) -> "TournamentBuilding | None":
        return self.rooms[0].building if self.rooms else None

    @property
    def effective_floor(self) -> str | None:
        """The TD's override if set, otherwise the floor of the first room in
        natural order."""
        if self.floor:
            return self.floor
        rooms = sorted(self.rooms, key=lambda room: room_sort_key(room.name))
        return rooms[0].effective_floor if rooms else None

    tournament_event: Mapped["TournamentEvent"] = relationship(
        "TournamentEvent", back_populates="track_details"
    )
    # lazy="joined" like TournamentTrackAssignment.role: every
    # reader of a link row renders the track's name alongside it.
    track: Mapped["TournamentTrack"] = relationship("TournamentTrack", lazy="joined")
    # How many of each role this event wants on this track. Ordered by role
    # so a needs list renders the same way twice running.
    needs: Mapped[list["TournamentEventStaffingNeed"]] = relationship(
        "TournamentEventStaffingNeed",
        back_populates="track_detail",
        cascade="all, delete-orphan",
        order_by="TournamentEventStaffingNeed.role_id",
    )
    # How many assigned people, in any role, must be at least 18 / 21 on this
    # track. Null means no requirement. Someone 21+ counts toward both.
    over_18_needed: Mapped[int | None] = mapped_column(Integer)
    over_21_needed: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint(
            "over_18_needed IS NULL OR over_18_needed >= 1", name="ck_event_track_over_18_positive"
        ),
        CheckConstraint(
            "over_21_needed IS NULL OR over_21_needed >= 1", name="ck_event_track_over_21_positive"
        ),
    )


# ---------------------------------------------------------------------------
# TournamentEventTrackRoom — bridge table: TournamentEventTrack <-> TournamentRoom.
# ---------------------------------------------------------------------------
class TournamentEventTrackRoom(Base):
    __tablename__ = "tournament_event_track_rooms"

    tournament_event_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    room_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_rooms.id", ondelete="CASCADE"), primary_key=True, index=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["tournament_event_id", "track_id"],
            ["tournament_event_tracks.tournament_event_id", "tournament_event_tracks.track_id"],
            name="fk_event_track_room_link",
            ondelete="CASCADE",
        ),
    )


# ---------------------------------------------------------------------------
# TournamentEventStaffingNeed — how many people in one role an event wants on
# one track.
#
# Replaces TournamentEvent.volunteers_needed, which could say neither *which*
# day nor *which* role. "6 volunteers and 2 lead ESes on Day 1, 8 and 2 on
# Day 2, 3 test writers for Test Writing" is four rows here and was
# inexpressible before.
#
# role_id is required. A need with no role is a number nobody can act on —
# the board could tell you an event was two people short but not what to look
# for — so "any volunteer" is a role a TD makes, not a hole in the model.
# That is also why the old numbers weren't migrated: they name no role, and
# there is nothing to file them under.
# ---------------------------------------------------------------------------
class TournamentEventStaffingNeed(Base):
    __tablename__ = "tournament_event_staffing_needs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # No inline ForeignKeys on these two: the composite constraint below is
    # their FK, and it points at the event<->track link rather than at either
    # table separately. A need therefore cannot name a track the event does
    # not run on, and deleting the link takes its needs with it.
    tournament_event_id: Mapped[int] = mapped_column(Integer, index=True)
    track_id: Mapped[int] = mapped_column(Integer, index=True)

    role_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tournament_roles.id", ondelete="CASCADE"),
        index=True,
    )
    count: Mapped[int] = mapped_column(Integer)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    track_detail: Mapped["TournamentEventTrack"] = relationship(
        "TournamentEventTrack", back_populates="needs"
    )
    # lazy="joined": every reader of a need renders the role's label.
    role: Mapped["TournamentRole"] = relationship("TournamentRole", lazy="joined")

    __table_args__ = (
        ForeignKeyConstraint(
            ["tournament_event_id", "track_id"],
            ["tournament_event_tracks.tournament_event_id", "tournament_event_tracks.track_id"],
            name="fk_staffing_need_event_track",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tournament_event_id",
            "track_id",
            "role_id",
            name="uq_staffing_need_event_track_role",
        ),
        CheckConstraint("count >= 1", name="ck_staffing_need_count_positive"),
    )


# ---------------------------------------------------------------------------
# TournamentZone — a named area of one track that members can be staffed to.
#
# Built for runners, who cover a wing of a venue rather than an event. Scoped
# to one competition-day track: "the north wing" on Day 1 and on Day 2 are
# staffed separately. A zone assignment with no role named takes the track's
# zone_default_role_id.
#
# A zone carries no shifts and no staffing targets: a zone assignment covers
# the track's whole day, and how many runners an area wants is a judgement
# the TD makes while looking at the map, not a number to hit.
# ---------------------------------------------------------------------------
class TournamentZone(Base):
    __tablename__ = "tournament_zones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # Denormalized from the track, and kept honest by the composite FK below.
    # Present because every zone lookup is tournament-scoped
    # (get_scoped_or_404 reads this attribute by name).
    #
    # Neither column carries an inline ForeignKey: the composite constraint in
    # __table_args__ is the foreign key for both, and declaring an inline one
    # as well would give SQLAlchemy two paths to tournament_tracks and leave
    # the `track` relationship ambiguous.
    tournament_id: Mapped[int] = mapped_column(Integer, index=True)
    track_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(255))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    track: Mapped["TournamentTrack"] = relationship("TournamentTrack")
    members: Mapped[list["TournamentZoneMember"]] = relationship(
        "TournamentZoneMember",
        back_populates="zone",
        cascade="all, delete-orphan",
    )
    # Read-only: zone coverage lives in tournament_track_assignments now, and
    # deleting a zone still clears it through that table's composite FK.
    assignments: Mapped[list["TournamentTrackAssignment"]] = relationship(
        "TournamentTrackAssignment",
        primaryjoin="TournamentTrackAssignment.zone_id == TournamentZone.id",
        foreign_keys="TournamentTrackAssignment.zone_id",
        viewonly=True,
    )

    __table_args__ = (
        UniqueConstraint("track_id", "name", name="uq_tournament_zone_name"),
        # The zone's own (id, track_id) is a foreign-key target: a member row
        # copies track_id so its partial unique indexes can exist, and points
        # back here as a pair so the copy cannot drift.
        UniqueConstraint("id", "track_id", name="uq_tournament_zone_id_track"),
        ForeignKeyConstraint(
            ["track_id", "tournament_id"],
            ["tournament_tracks.id", "tournament_tracks.tournament_id"],
            name="fk_zone_track_tournament",
            ondelete="CASCADE",
        ),
    )


# ---------------------------------------------------------------------------
# TournamentZoneMember — one rule saying what a zone contains.
#
# A zone stores rules, not events; its event list is resolved on read (see
# core/tournament/zones.py), so an event that moves rooms moves zones with no
# edit to either zone.
#
#   building   every room of a building
#   floor      one (building, floor) pair
#   room       one room; building_id is copied from it
#   event      one event, wherever it is
#
# Precedence is event > room > floor > building, which is why there is no
# "exclude" kind: an event inside a rule'd building cannot be made zone-less.
# ---------------------------------------------------------------------------
class TournamentZoneMember(Base):
    __tablename__ = "tournament_zone_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    zone_id: Mapped[int] = mapped_column(Integer, index=True)
    # Copied from the zone so the partial unique indexes below can exist.
    track_id: Mapped[int] = mapped_column(Integer, index=True)

    kind: Mapped[str] = mapped_column(String(16))  # building | floor | room | event

    # Set on a room rule too, so untagging the building from the track
    # cascades the rule away through fk_zone_member_building.
    building_id: Mapped[int | None] = mapped_column(Integer, index=True)
    floor: Mapped[str | None] = mapped_column(String(64))
    room_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tournament_rooms.id", ondelete="CASCADE"), index=True
    )
    tournament_event_id: Mapped[int | None] = mapped_column(Integer, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    zone: Mapped["TournamentZone"] = relationship("TournamentZone", back_populates="members")
    building: Mapped["TournamentBuilding | None"] = relationship(
        "TournamentBuilding",
        primaryjoin="TournamentZoneMember.building_id == TournamentBuilding.id",
        foreign_keys="TournamentZoneMember.building_id",
        viewonly=True,
    )
    room: Mapped["TournamentRoom | None"] = relationship("TournamentRoom", viewonly=True)
    tournament_event: Mapped["TournamentEvent | None"] = relationship(
        "TournamentEvent",
        primaryjoin="TournamentZoneMember.tournament_event_id == TournamentEvent.id",
        foreign_keys="TournamentZoneMember.tournament_event_id",
        viewonly=True,
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["zone_id", "track_id"],
            ["tournament_zones.id", "tournament_zones.track_id"],
            name="fk_zone_member_zone",
            ondelete="CASCADE",
        ),
        # Untagging the building or taking the event off the track removes
        # the rules that named it.
        ForeignKeyConstraint(
            ["building_id", "track_id"],
            ["tournament_building_tracks.building_id", "tournament_building_tracks.track_id"],
            name="fk_zone_member_building",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tournament_event_id", "track_id"],
            ["tournament_event_tracks.tournament_event_id", "tournament_event_tracks.track_id"],
            name="fk_zone_member_event",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "(kind = 'building' AND building_id IS NOT NULL AND floor IS NULL "
            "  AND room_id IS NULL AND tournament_event_id IS NULL) OR "
            "(kind = 'floor' AND building_id IS NOT NULL AND floor IS NOT NULL "
            "  AND room_id IS NULL AND tournament_event_id IS NULL) OR "
            "(kind = 'room' AND building_id IS NOT NULL AND room_id IS NOT NULL "
            "  AND floor IS NULL AND tournament_event_id IS NULL) OR "
            "(kind = 'event' AND tournament_event_id IS NOT NULL AND building_id IS NULL "
            "  AND floor IS NULL AND room_id IS NULL)",
            name="ck_zone_member_shape",
        ),
        # One zone per thing per track; partial because each kind keys on
        # different columns.
        Index(
            "uq_zone_member_building",
            "track_id",
            "building_id",
            unique=True,
            postgresql_where=text("kind = 'building'"),
        ),
        Index(
            "uq_zone_member_floor",
            "track_id",
            "building_id",
            "floor",
            unique=True,
            postgresql_where=text("kind = 'floor'"),
        ),
        Index(
            "uq_zone_member_room",
            "track_id",
            "room_id",
            unique=True,
            postgresql_where=text("kind = 'room'"),
        ),
        Index(
            "uq_zone_member_event",
            "track_id",
            "tournament_event_id",
            unique=True,
            postgresql_where=text("kind = 'event'"),
        ),
    )


# ---------------------------------------------------------------------------
# TournamentTrackAssignment — one member, in one role, somewhere.
#
# Replaces three tables (see issue #83): tournament_membership_roles,
# tournament_event_assignments and tournament_zone_assignments. Holding a role
# and being staffed in it were two records of the same fact, and once roles
# gained a track they could disagree about which day.
#
# A row is always (membership, role) plus exactly one scope:
#
#   tournament-wide   is_tournament_wide, everything else null. For a role
#                     that isn't about a particular day — Tournament Director.
#   a track           they hold the role on that day, staffed or not.
#   + an event        they are staffing it, optionally pinned to a shift.
#   + a zone          they are covering it.
#
# A member's roles are therefore *derived* — the distinct roles across their
# rows — rather than stored anywhere else. That is what makes "you can't be
# assigned in a role you don't hold" stop being a rule needing enforcement:
# being staffed is holding it. The cost, accepted in #83: removing someone's
# last row for a role on a track removes that role there, so a TD who wants it
# kept leaves a row with no event on it.
#
# Permissions are unaffected by the track. They stay the union of every role a
# member holds anywhere in the tournament — a track-scoped role still grants
# its permissions tournament-wide (see get_user_permissions).
#
# Nothing here validates that the member is available, confirmed on the track,
# or free at that time. Those stay warnings the board renders, never refusals
# (issue #70).
# ---------------------------------------------------------------------------
class TournamentTrackAssignment(Base):
    __tablename__ = "tournament_track_assignments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    membership_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tournament_memberships.id", ondelete="CASCADE"),
        index=True,
    )
    role_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tournament_roles.id", ondelete="CASCADE"),
        index=True,
    )

    # A role that isn't about a particular day. Legal only with no track,
    # event, shift or zone — see ck_track_assignment_scope.
    is_tournament_wide: Mapped[bool] = mapped_column(Boolean, default=False)

    # Carries its own plain ForeignKey as well as appearing in the three
    # composite constraints below. Unlike the usual rule in this file, that is
    # not a duplicate: MATCH SIMPLE means a composite FK is not enforced at all
    # when any of its columns is null, so a plain grant row — track set, event
    # and zone null — would otherwise have nothing checking its track exists.
    tournament_track_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("tournament_tracks.id", ondelete="CASCADE"),
        index=True,
    )

    # No inline ForeignKeys on these three. Each is paired with the track in
    # __table_args__, which is what stops a row naming a Day 2 event, shift or
    # zone while claiming to be about Day 1.
    tournament_event_id: Mapped[int | None] = mapped_column(Integer, index=True)
    tournament_shift_id: Mapped[int | None] = mapped_column(Integer, index=True)
    zone_id: Mapped[int | None] = mapped_column(Integer, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    membership: Mapped["TournamentMembership"] = relationship(
        "TournamentMembership", back_populates="track_assignments"
    )
    # lazy="joined": every reader of one of these renders the role's label.
    role: Mapped["TournamentRole"] = relationship("TournamentRole", lazy="joined")

    # All four spelled out: track_id takes part in several foreign keys, so
    # nothing here can be inferred.
    track: Mapped["TournamentTrack | None"] = relationship(
        "TournamentTrack",
        primaryjoin="TournamentTrackAssignment.tournament_track_id == TournamentTrack.id",
        foreign_keys="TournamentTrackAssignment.tournament_track_id",
        viewonly=True,
    )
    tournament_event: Mapped["TournamentEvent | None"] = relationship(
        "TournamentEvent",
        primaryjoin="TournamentTrackAssignment.tournament_event_id == TournamentEvent.id",
        foreign_keys="TournamentTrackAssignment.tournament_event_id",
        viewonly=True,
    )
    tournament_shift: Mapped["TournamentShift | None"] = relationship(
        "TournamentShift",
        primaryjoin="TournamentTrackAssignment.tournament_shift_id == TournamentShift.id",
        foreign_keys="TournamentTrackAssignment.tournament_shift_id",
        viewonly=True,
    )
    zone: Mapped["TournamentZone | None"] = relationship(
        "TournamentZone",
        primaryjoin="TournamentTrackAssignment.zone_id == TournamentZone.id",
        foreign_keys="TournamentTrackAssignment.zone_id",
        viewonly=True,
    )

    __table_args__ = (
        # Each scope column must agree with the row's track.
        ForeignKeyConstraint(
            ["tournament_event_id", "tournament_track_id"],
            ["tournament_event_tracks.tournament_event_id", "tournament_event_tracks.track_id"],
            name="fk_track_assignment_event",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tournament_shift_id", "tournament_track_id"],
            ["tournament_shifts.id", "tournament_shifts.track_id"],
            name="fk_track_assignment_shift",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["zone_id", "tournament_track_id"],
            ["tournament_zones.id", "tournament_zones.track_id"],
            name="fk_track_assignment_zone",
            ondelete="CASCADE",
        ),
        # A tournament-wide row is about no day in particular, so it carries
        # nothing that names one; every other row must name a track.
        CheckConstraint(
            "(is_tournament_wide AND tournament_track_id IS NULL "
            "  AND tournament_event_id IS NULL AND tournament_shift_id IS NULL "
            "  AND zone_id IS NULL) "
            "OR (NOT is_tournament_wide AND tournament_track_id IS NOT NULL)",
            name="ck_track_assignment_scope",
        ),
        # An event and a zone are alternatives, not a pair.
        CheckConstraint(
            "tournament_event_id IS NULL OR zone_id IS NULL",
            name="ck_track_assignment_one_target",
        ),
        # A shift only means anything inside an event.
        CheckConstraint(
            "tournament_shift_id IS NULL OR tournament_event_id IS NOT NULL",
            name="ck_track_assignment_shift_needs_event",
        ),
        # One row per shape. Partial, because each shape is keyed by different
        # columns and nulls in a plain unique index would let duplicates past.
        Index(
            "uq_track_assignment_wide",
            "membership_id",
            "role_id",
            unique=True,
            postgresql_where=text("is_tournament_wide"),
        ),
        Index(
            "uq_track_assignment_grant",
            "membership_id",
            "role_id",
            "tournament_track_id",
            unique=True,
            postgresql_where=text(
                "NOT is_tournament_wide AND tournament_event_id IS NULL AND zone_id IS NULL"
            ),
        ),
        # The track belongs in this key. One person can staff one event in one
        # role on two different workstreams — Circuits on both Test Writing and
        # Test Reviewing — and without the track those are one row, not two.
        # The shift key below needs no track: a shift already names one.
        Index(
            "uq_track_assignment_event",
            "membership_id",
            "role_id",
            "tournament_event_id",
            "tournament_track_id",
            unique=True,
            postgresql_where=text(
                "tournament_event_id IS NOT NULL AND tournament_shift_id IS NULL"
            ),
        ),
        Index(
            "uq_track_assignment_event_shift",
            "membership_id",
            "role_id",
            "tournament_event_id",
            "tournament_shift_id",
            unique=True,
            postgresql_where=text("tournament_shift_id IS NOT NULL"),
        ),
        Index(
            "uq_track_assignment_zone",
            "membership_id",
            "role_id",
            "zone_id",
            unique=True,
            postgresql_where=text("zone_id IS NOT NULL"),
        ),
    )


# ---------------------------------------------------------------------------
# TournamentChapter — junction table, AlumniChapter <-> Tournament (many-to-many).
# ---------------------------------------------------------------------------
class TournamentChapter(Base):
    __tablename__ = "tournament_chapters"

    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id"), primary_key=True
    )
    chapter_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("alumni_chapters.id"), primary_key=True
    )

    # Relationships
    tournament: Mapped["Tournament"] = relationship(
        "Tournament", back_populates="tournament_chapters"
    )
    chapter: Mapped["AlumniChapter"] = relationship(
        "AlumniChapter", back_populates="tournament_chapters"
    )


# ---------------------------------------------------------------------------
# Form — a first-party form. Owned by exactly one tournament OR one chapter (owner_type +
# CHECK constraint) — multi-tournament "group forms" are a later phase.
# ---------------------------------------------------------------------------
class Form(Base):
    __tablename__ = "forms"

    # index=True is redundant beside the primary key, but 7db31ae17e3c created
    # ix_forms_id and prod has it — declared here so the model matches the
    # migrations rather than silently drifting from them.
    id: Mapped[str] = mapped_column(
        String(12), primary_key=True, default=generate_public_id, index=True
    )
    owner_type: Mapped[Literal["tournament", "chapter"]] = mapped_column(String(16))
    tournament_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )
    chapter_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("alumni_chapters.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(255))
    # Respondent-facing title, shown on the actual form — distinct from
    # `name` (the TD-facing dashboard/list label). Independently editable;
    # callers default it to `name` at creation time if not given, but
    # nothing here enforces them staying in sync afterward.
    title: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[Literal["draft", "published", "archived"]] = mapped_column(
        String(16), default="draft"
    )
    # An import form is filled only by imports, never submitted, so it is
    # never published. Its TournamentForm row lets members read their response.
    kind: Mapped[Literal["standard", "import"]] = mapped_column(
        String(16), default="standard", server_default="standard"
    )
    # Where an import form's rows come from: the Google Form, spreadsheet and
    # tab, or the uploaded file's type. Null on a standard form.
    import_source: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    # Null once the creator's account is deleted.
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )

    # Lets a respondent revise any answer after submitting, not only the ones
    # a TD flagged. Off by default — see patch_form_response.
    allow_response_edits: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    tournament: Mapped["Tournament | None"] = relationship("Tournament", back_populates="forms")
    chapter: Mapped["AlumniChapter | None"] = relationship("AlumniChapter", back_populates="forms")
    creator: Mapped["User | None"] = relationship("User", back_populates="created_forms")
    fields: Mapped[list["FormField"]] = relationship(
        "FormField", back_populates="form", cascade="all, delete-orphan", order_by="FormField.order"
    )
    responses: Mapped[list["FormResponse"]] = relationship(
        "FormResponse", back_populates="form", cascade="all, delete-orphan"
    )
    tournament_form: Mapped["TournamentForm | None"] = relationship(
        "TournamentForm", back_populates="form", uselist=False, cascade="all, delete-orphan"
    )

    @property
    def tournament_is_archived(self) -> bool | None:
        """Lets the builder lock itself. None for a chapter form — no tournament."""
        return self.tournament.is_archived if self.tournament else None

    @property
    def tournament_timezone(self) -> str | None:
        return self.tournament.timezone if self.tournament else None

    __table_args__ = (
        CheckConstraint(
            "(owner_type = 'tournament' AND tournament_id IS NOT NULL AND chapter_id IS NULL) OR "
            "(owner_type = 'chapter' AND chapter_id IS NOT NULL AND tournament_id IS NULL)",
            name="ck_form_owner_exclusive",
        ),
        CheckConstraint(
            "kind = 'standard' OR owner_type = 'tournament'", name="ck_form_import_tournament"
        ),
    )

    # Read by the forms list page to preemptively disable Delete (which
    # 409s server-side if any responses exist) rather than let a TD hit a
    # dead-end click.
    @property
    def response_count(self) -> int:
        return len(self.responses)

    @property
    def prerequisites(self) -> dict | None:
        """TournamentForm configuration exposed on generic form responses."""
        return self.tournament_form.prerequisites if self.tournament_form else None

    @property
    def onboarding_order(self) -> int | None:
        """This form's step number in the onboarding sequence; None if it isn't one."""
        tf = self.tournament_form
        return tf.order if tf is not None and tf.is_onboarding else None

    @classmethod
    def answers_show_on_members(cls):
        """A filter for forms whose answers count on members' records: published ones, and
        import forms in use, which are never published."""
        return or_(cls.status == "published", and_(cls.kind == "import", cls.status == "draft"))

    @classmethod
    def answers_on_record(cls):
        """Like answers_show_on_members, plus archived forms: what a member answered stays on
        their record after the form closes."""
        return or_(cls.answers_show_on_members(), cls.status == "archived")


# ---------------------------------------------------------------------------
# TournamentForm — 1:1 companion row every tournament-scoped Form gets at
# creation time (see create_tournament_form in api/routes/forms.py). Never
# deleted while the Form exists; is_onboarding just toggles what the row
# means rather than the row itself coming and going.
#
# is_onboarding + order together define the onboarding step sequence for the
# tournament (order is only meaningful — and set — for is_onboarding=True
# rows). Standard, non-onboarding tournament forms leave order null.
#
# A form with is_onboarding=True can't be deleted until it's removed from
# onboarding (see _reject_if_onboarding in api/routes/forms.py). An import
# form's row is never an onboarding step and has no prerequisites.
#
# form_id is this row's own primary key, not a separate surrogate id — the
# relationship is strictly 1:1, so there's no "which TournamentForm" beyond
# "which Form." Deleting a Form (already blocked while responses exist, see
# Form's own delete route) cascades away its TournamentForm row for free;
# there's no independent "delete a TournamentForm" action.
# ---------------------------------------------------------------------------
class TournamentForm(Base):
    __tablename__ = "tournament_forms"

    form_id: Mapped[str] = mapped_column(
        String(12), ForeignKey("forms.id", ondelete="CASCADE"), primary_key=True
    )
    tournament_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournaments.id", ondelete="CASCADE")
    )
    is_onboarding: Mapped[bool] = mapped_column(Boolean, default=False)
    order: Mapped[int | None] = mapped_column(Integer)
    # Role conditions a member must pass to see the form; shape and evaluation
    # are in core/tournament/form_prerequisites.py.
    prerequisites: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    tournament: Mapped["Tournament"] = relationship("Tournament", back_populates="tournament_forms")
    form: Mapped["Form"] = relationship("Form", back_populates="tournament_form")


# ---------------------------------------------------------------------------
# FormField — a single question on a Form. question_type drives how config
# is shaped (see comments inline below). Removing a field with existing
# answers archives it instead of deleting (see app/core/form).
# ---------------------------------------------------------------------------
class FormField(Base):
    __tablename__ = "form_fields"

    id: Mapped[str] = mapped_column(
        String(12), primary_key=True, default=generate_public_id, index=True
    )
    form_id: Mapped[str] = mapped_column(String(12), ForeignKey("forms.id", ondelete="CASCADE"))
    order: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)

    question_type: Mapped[str] = mapped_column(String(32))
    # See QUESTION_TYPE_CONFIG_SCHEMAS for the types and their config.

    # Dashboard lookup key, slugified from the label at create time and stable
    # afterward. Unique among a form's live fields; other forms may reuse it,
    # and a member's latest answer to a key is the one shown.
    field_key: Mapped[str] = mapped_column(String(64))

    # Shapes are in backend/docs/form-question-types-reference.md.
    config: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    # On an import form: which source columns fill this field and how their
    # cells parse into answers. Null on a standard form.
    import_mapping: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    @property
    def saves_to_account(self) -> bool:
        """An import question whose cells land in the account or response (email, a profile
        column, the submitted time). Its answers stay on the response but stay off members'
        records and exports, which show that data from the account already."""
        return bool(self.import_mapping and self.import_mapping.get("lands_in"))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    form: Mapped["Form"] = relationship("Form", back_populates="fields")
    answer: Mapped[list["FormAnswer"]] = relationship("FormAnswer", back_populates="field")

    __table_args__ = (
        # Live fields only, so an archived question and the one replacing it
        # can share a key.
        Index(
            "uq_form_field_key",
            "form_id",
            "field_key",
            unique=True,
            postgresql_where=text("is_archived = false"),
        ),
    )

    @validates("field_key")
    def validate_field_key(self, key, value):
        if not value or not value.replace("_", "").isalnum():
            raise ValueError("field_key must be snake_case alphanumeric")
        return value


# ---------------------------------------------------------------------------
# FormResponse — one row per (form, membership) on a tournament form, or per
# (form, user) on a chapter form. Resubmitting overwrites the existing
# response's answers in place; no submission history is kept.
# ---------------------------------------------------------------------------
class FormResponse(Base):
    __tablename__ = "form_responses"

    id: Mapped[str] = mapped_column(
        String(12), primary_key=True, default=generate_public_id, index=True
    )
    form_id: Mapped[str] = mapped_column(String(12), ForeignKey("forms.id", ondelete="CASCADE"))
    # Set on tournament-form responses, so leaving or being removed deletes them.
    membership_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tournament_memberships.id", ondelete="CASCADE")
    )
    # Set on chapter-form responses only.
    user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"))

    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    form: Mapped["Form"] = relationship("Form", back_populates="responses")
    membership: Mapped["TournamentMembership | None"] = relationship(
        "TournamentMembership", back_populates="form_responses"
    )
    user: Mapped["User | None"] = relationship("User", back_populates="form_responses")
    answers: Mapped[list["FormAnswer"]] = relationship(
        "FormAnswer", back_populates="response", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("form_id", "membership_id", name="uq_form_response_per_membership"),
        UniqueConstraint("form_id", "user_id", name="uq_form_response_per_user"),
        CheckConstraint(
            "(membership_id IS NULL) <> (user_id IS NULL)",
            name="ck_form_response_owner_exclusive",
        ),
    )


# ---------------------------------------------------------------------------
# FormAnswer — one row per (response, field). Generic value storage; shape
# of `value` depends on the field's question_type.
# ---------------------------------------------------------------------------
class FormAnswer(Base):
    __tablename__ = "form_answers"

    id: Mapped[str] = mapped_column(
        String(12), primary_key=True, default=generate_public_id, index=True
    )
    response_id: Mapped[str] = mapped_column(
        String(12), ForeignKey("form_responses.id", ondelete="CASCADE")
    )
    field_id: Mapped[str] = mapped_column(String(12), ForeignKey("form_fields.id"))
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    # The semantics this answer was given under. `value`'s shape is a function
    # of (question_type, field_key) — a preset key stores entity ids where a
    # standard key stores text — so recording both here keeps a stored answer
    # readable after the field is edited, instead of reinterpreting history
    # through whatever the field looks like today. Nullable only for rows
    # predating this column; always written on new answers.
    question_type: Mapped[str | None] = mapped_column(String(32))
    field_key: Mapped[str | None] = mapped_column(String(64))
    # Decides which answer wins when forms share a key. The response's
    # updated_at can't: editing one answer bumps it for all of them.
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    response: Mapped["FormResponse"] = relationship("FormResponse", back_populates="answers")
    field: Mapped["FormField"] = relationship("FormField", back_populates="answer")

    __table_args__ = (UniqueConstraint("response_id", "field_id", name="uq_answer_per_field"),)


# ---------------------------------------------------------------------------
# TournamentMembershipAvailability — write-through target for a form's
# "availability_{date}" field_key answers. Reuses TournamentShift directly,
# no separate catalog.
# ---------------------------------------------------------------------------
class TournamentMembershipAvailability(Base):
    __tablename__ = "tournament_membership_availability"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    membership_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_memberships.id", ondelete="CASCADE")
    )
    tournament_shift_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_shifts.id", ondelete="CASCADE")
    )

    membership: Mapped["TournamentMembership"] = relationship(
        "TournamentMembership", back_populates="availability_shifts"
    )
    tournament_shift: Mapped["TournamentShift"] = relationship(
        "TournamentShift", back_populates="membership_availabilities"
    )

    __table_args__ = (
        UniqueConstraint("membership_id", "tournament_shift_id", name="uq_membership_availability"),
    )


# ---------------------------------------------------------------------------
# TournamentMembershipLunch — write-through target for a form's
# "lunch_{date}_{category}" field_key answers. Stores whatever was actually
# selected, keyed by category string — no dedicated menu/catalog table.
# ---------------------------------------------------------------------------
class TournamentMembershipLunch(Base):
    __tablename__ = "tournament_membership_lunch"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    membership_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_memberships.id", ondelete="CASCADE")
    )
    # Scoped by track, not by date. A track can span more than one day, so a
    # date was never the unit a lunch question is actually asked about — and
    # a two-site tournament feeds its sites separately even when they run on
    # the same day.
    track_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tournament_tracks.id", ondelete="CASCADE"),
        index=True,
    )
    category: Mapped[str] = mapped_column(String(64))
    # Text, not String: a lunch_{track}_{category} field can be short_text/
    # long_text, whose whole answer lands here as value/label.
    value: Mapped[str] = mapped_column(Text)
    label: Mapped[str] = mapped_column(Text)

    membership: Mapped["TournamentMembership"] = relationship(
        "TournamentMembership", back_populates="lunch_selections"
    )
    track: Mapped["TournamentTrack"] = relationship("TournamentTrack", lazy="joined")

    @property
    def track_name(self) -> str:
        """Flattened for MembershipLunchRead, which is validated straight off
        these rows in some callers. `track` is lazy="joined", so this costs
        nothing extra."""
        return self.track.name

    __table_args__ = (
        UniqueConstraint(
            "membership_id", "track_id", "category", "value", name="uq_membership_lunch_selection"
        ),
    )


# ---------------------------------------------------------------------------
# TournamentMembershipTrackStatus — write-through target for a form's
# "track_status_{suffix}" answers, and for "availability_{track}" answers on a
# field that opted in via config.track_status_enabled.
#
# One row per (membership, track): a track's status is a single current fact,
# not a history. Several questions across several forms feed the same row, so
# no field owns it and none can withdraw its contribution — write-through only
# ever upserts here, never deletes (see backend/docs/form-edit-lifecycle.md).
#
# Writes are guarded by a transition rule rather than by submission ordering:
# a confirmed track never falls back to `interested`, so an edit to an older
# form's answer can't demote a track a newer form confirmed. See
# can_set_track_status in app/core/form/write_through.py.
# ---------------------------------------------------------------------------
class TournamentMembershipTrackStatus(Base):
    __tablename__ = "tournament_membership_track_statuses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    membership_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_memberships.id", ondelete="CASCADE")
    )
    # CASCADE, unlike a form field's reference to a track: a TD who hard-deletes
    # a track is removing it for good, and delete_track already refuses while
    # any form field still references it.
    track_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_tracks.id", ondelete="CASCADE")
    )

    # "interested" | "confirmed" | "declined"
    status: Mapped[str] = mapped_column(String(32))

    # Where this status came from, recorded for debugging and TD-facing
    # provenance only — the transition rule, not this, is what keeps writes
    # ordered. Both SET NULL: invalidating the question that set a status must
    # not take the status with it. NULL also means "not set by a form", which
    # is what a future member self-edit path will write.
    source_response_id: Mapped[str | None] = mapped_column(
        String(12), ForeignKey("form_responses.id", ondelete="SET NULL")
    )
    source_field_id: Mapped[str | None] = mapped_column(
        String(12), ForeignKey("form_fields.id", ondelete="SET NULL")
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    membership: Mapped["TournamentMembership"] = relationship(
        "TournamentMembership", back_populates="track_statuses"
    )
    # lazy="joined": every read of a status row wants the track's name to
    # render it, so the hop is worth folding into the same query rather than
    # N+1-ing per row through the shared get_scoped_or_404 path.
    track: Mapped["TournamentTrack"] = relationship(
        "TournamentTrack", back_populates="member_statuses", lazy="joined"
    )

    __table_args__ = (
        UniqueConstraint("membership_id", "track_id", name="uq_membership_track_status"),
    )


# ---------------------------------------------------------------------------
# TournamentMembershipEventPreference — write-through target for a form's
# "event_preference_{suffix}" answers. One row per (membership, key, event):
# an event may only appear in one option per field (see
# validate_event_preference_options), and a ranked_choice answer never gives
# an option two ranks, so an event can never
# legitimately need two rows under the same key — rank is stored per row but
# isn't part of the uniqueness, unlike a naive (membership, key, event, rank)
# scheme would need.
# ---------------------------------------------------------------------------
class TournamentMembershipEventPreference(Base):
    __tablename__ = "tournament_membership_event_preferences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    membership_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_memberships.id", ondelete="CASCADE")
    )
    tournament_event_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tournament_events.id", ondelete="CASCADE")
    )
    # The track is the whole scope — exactly one event_preference question per
    # track, so there is no suffix and no `key` column. A member ranking events
    # for Day 1 and for Test Writing has two independent sets.
    track_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tournament_tracks.id", ondelete="CASCADE"),
        index=True,
    )

    # ranked_choice: the submitted rank; single_select: 1; checkbox: null.
    rank: Mapped[int | None] = mapped_column(Integer)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    membership: Mapped["TournamentMembership"] = relationship(
        "TournamentMembership", back_populates="event_preferences"
    )
    # lazy="joined": every read of a preference row wants the event's name/
    # division to render it, same reasoning as TrackStatus.track.
    tournament_event: Mapped["TournamentEvent"] = relationship("TournamentEvent", lazy="joined")
    track: Mapped["TournamentTrack"] = relationship("TournamentTrack", lazy="joined")

    @property
    def track_name(self) -> str:
        return self.track.name

    __table_args__ = (
        UniqueConstraint(
            "membership_id",
            "track_id",
            "tournament_event_id",
            name="uq_membership_event_preference",
        ),
    )
