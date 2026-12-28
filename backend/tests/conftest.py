import asyncio
import os
import re
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Self
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from sqlalchemy import create_engine, func, text
from sqlalchemy.orm import Session

from app.core import auth
from app.core.auth import _hash_token, hash_password
from app.core.tournament import scheduler
from app.core.tournament.permissions import DEFAULT_ROLES
from app.core.user_emails import new_user
from app.db.session import Base, get_db
from app.models import models
from app.models.models import (
    Event,
    EventCategory,
    Form,
    FormResponse,
    Tournament,
    TournamentMembership,
    TournamentRole,
    TournamentTrack,
    TournamentTrackAssignment,
    User,
    UserEmail,
    UserSession,
)
from app.schemas import tournament as tournament_schemas
from app.services.discord.rest import DiscordRest
from tests.discord_fake import FakeDiscord

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://nexus:nexus@127.0.0.1:5432/nexus_test"
)

# Tournament creation rejects past dates, so a hardcoded date would break the suite once it passes.
FUTURE_YEAR = date.today().year + 1


def future_date(month: int, day: int) -> str:
    return f"{FUTURE_YEAR}-{month:02d}-{day:02d}"


TOURNAMENT_REQUIRED_FIELDS = {
    "state": "Southern California",
    "level": "invitational",
    "timezone": "America/Los_Angeles",
    "tracks": [
        {
            "name": "Main",
            "is_primary": True,
            "start_date": future_date(5, 21),
            "end_date": future_date(5, 23),
            "location": "Test Location",
            "division": ["B", "C"],
        }
    ],
}
test_engine = create_engine(TEST_DATABASE_URL, echo=False)

# Production Argon2 costs about 80 ms per hash or verify, and every sign-in does three.
# The minimum cost runs the same algorithm and code path.
auth.pwd_context = PasswordHash(
    (Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1), auth._LegacyBcryptHasher())
)


_RUN_LOCK_KEY = 0x6E657875


@pytest.fixture(scope="session")
def _schema():
    name = test_engine.url.database or ""
    # The schema setup below commits a DROP SCHEMA, so refuse anything but a test database.
    if not name.endswith("_test"):
        pytest.exit(f"TEST_DATABASE_URL must name a *_test database, not {name!r}")
    lock = test_engine.connect()
    if not lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": _RUN_LOCK_KEY}):
        lock.close()
        pytest.exit(f"Another test run is using {name}; wait for it to finish")
    lock.commit()
    try:
        # CASCADE also clears tables a killed run on another branch left behind.
        with test_engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
            Base.metadata.create_all(bind=conn)
        yield
        Base.metadata.drop_all(bind=test_engine)
    finally:
        # The pool keeps the connection open, which would keep the lock held.
        lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _RUN_LOCK_KEY})
        lock.close()


@pytest.fixture(scope="function")
def db(_schema):
    connection = test_engine.connect()
    transaction = connection.begin()
    # Sequences ignore rollback; resetting them keeps ids starting at 1 in every test.
    connection.execute(
        text(
            "SELECT setval(oid, 1, false) FROM pg_class"
            " WHERE relkind = 'S' AND relnamespace = 'public'::regnamespace"
        )
    )
    # commit() and rollback() act on a savepoint, so a caught IntegrityError undoes only its own
    # unit of work while the outer transaction still rolls back everything at teardown.
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


# ---------------------------------------------------------------------------
# Auth fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def admin_user(db):
    user = new_user(
        email="admin@test.com",
        hashed_password=hash_password("adminpass"),
        first_name="Admin",
        last_name="User",
        role="admin",
        status="active",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def td_user(db):
    user = new_user(
        email="td@test.com",
        hashed_password=hash_password("tdpass"),
        first_name="TD",
        last_name="User",
        role="user",
        status="active",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def other_user(db):
    user = new_user(
        email="other@test.com",
        hashed_password=hash_password("otherpass"),
        first_name="Other",
        last_name="User",
        role="user",
        status="active",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# Tournament + membership fixtures
# ---------------------------------------------------------------------------


def _make_tournament_with_td(db: Session, owner: User, name: str) -> Tournament:
    """Seeds DEFAULT_ROLES, which tournament creation doesn't, and gives `owner` the
    Tournament Director role tournament-wide."""
    tournament = Tournament(
        name=name,
        owner_id=owner.id,
        state="Southern California",
        level="invitational",
        timezone="America/Los_Angeles",
    )
    db.add(tournament)
    db.flush()

    db.add(
        TournamentTrack(
            tournament_id=tournament.id,
            name="Main",
            is_primary=True,
            location="Test Location",
            start_date=date.today(),
            end_date=date.today() + timedelta(days=1),
            division=["B", "C"],
        )
    )
    db.flush()

    role_rows = [TournamentRole(tournament_id=tournament.id, **r) for r in DEFAULT_ROLES]
    db.add_all(role_rows)
    db.flush()
    td_role = next(r for r in role_rows if r.label == "Tournament Director")

    membership = TournamentMembership(
        user_id=owner.id,
        tournament_id=tournament.id,
        source="manual",
    )
    db.add(membership)
    db.flush()
    db.add(
        TournamentTrackAssignment(
            membership_id=membership.id,
            role_id=td_role.id,
            is_tournament_wide=True,
        )
    )

    db.commit()
    db.refresh(tournament)
    return tournament


def end_tournament(db: Session, tournament: Tournament) -> None:
    """Moves the primary tracks' dates into the past, past the rule that refuses them on PATCH."""
    for track in tournament.primary_tracks:
        track.start_date = date.today() - timedelta(days=10)
        track.end_date = date.today() - timedelta(days=9)
    db.commit()


def primary_track_id(db: Session, tournament_id: int) -> int:
    """The tournament's primary track, the only kind a shift may belong to."""
    return (
        db.query(TournamentTrack.id)
        .filter(
            TournamentTrack.tournament_id == tournament_id,
            TournamentTrack.is_primary.is_(True),
            TournamentTrack.is_archived.is_(False),
        )
        .order_by(TournamentTrack.start_date, TournamentTrack.id)
        .limit(1)
        .scalar()
    )


def set_display_config(db, tournament, user, config: dict) -> None:
    """Display config is per viewer, stored on that user's membership."""
    membership = (
        db.query(TournamentMembership).filter_by(tournament_id=tournament.id, user_id=user.id).one()
    )
    membership.display_config = config
    db.commit()


def form_response(db: Session, form: Form, user_id: int) -> FormResponse:
    """An unsaved response to a tournament form from `user_id`'s membership in its tournament."""
    membership = (
        db.query(TournamentMembership)
        .filter_by(tournament_id=form.tournament_id, user_id=user_id)
        .one()
    )
    return FormResponse(form_id=form.id, membership_id=membership.id)


def grant_role(
    db: Session,
    tournament: Tournament,
    user: User,
    role_label: str,
    track_id: int | None = None,
) -> TournamentMembership:
    """Gives `user` the existing role `role_label`, tournament-wide unless `track_id` is
    given, reusing their membership if they have one."""
    membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == user.id,
            TournamentMembership.tournament_id == tournament.id,
        )
        .first()
    )
    if not membership:
        membership = TournamentMembership(
            user_id=user.id, tournament_id=tournament.id, source="manual"
        )
        db.add(membership)
        db.flush()

    role = (
        db.query(TournamentRole)
        .filter(TournamentRole.tournament_id == tournament.id, TournamentRole.label == role_label)
        .first()
    )
    if role is None:
        raise ValueError(
            f"No TournamentRole with label={role_label!r} on tournament {tournament.id}"
        )

    db.add(
        TournamentTrackAssignment(
            membership_id=membership.id,
            role_id=role.id,
            is_tournament_wide=track_id is None,
            tournament_track_id=track_id,
        )
    )
    db.commit()
    db.refresh(membership)
    return membership


@pytest.fixture
def td_tournament(db, td_user):
    return _make_tournament_with_td(db, td_user, "TD Test Tournament")


@pytest.fixture
def other_tournament(db, other_user):
    return _make_tournament_with_td(db, other_user, "Other Test Tournament")


# ---------------------------------------------------------------------------
# Event / EventCategory fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def event_category_factory(db):
    def _make(name="Chemistry"):
        category = EventCategory(name=name)
        db.add(category)
        db.commit()
        db.refresh(category)
        return category

    return _make


@pytest.fixture
def event_category(event_category_factory):
    return event_category_factory()


@pytest.fixture
def event_factory(db):
    def _make(category, name="Boomilever"):
        event = Event(name=name, category_id=category.id)
        db.add(event)
        db.commit()
        db.refresh(event)
        return event

    return _make


@pytest.fixture
def event(event_factory, event_category):
    return event_factory(event_category)


# ---------------------------------------------------------------------------
# Test client
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def mock_send_email(monkeypatch):
    """Patches `_send`, the outbox drain's only way to SES, so tests never send real email. The
    `client` fixture runs the drain after every request, so a route's emails have reached this
    mock by the time the response does."""
    mock = AsyncMock(return_value=None)
    monkeypatch.setattr("app.services.email_service._send", mock)
    return mock


# Whether `client` delivers queued emails after each request; `hold_emails` turns it off.
_DELIVER = {"on": True}


def deliver_emails(db: Session) -> None:
    """Sends every due email in the outbox through the drain, as the leader would, unpaced."""
    from app.core.email_outbox import EmailDrain

    asyncio.run(EmailDrain(interval=0, session_scope=lambda: nullcontext(db)).send_due())


def _email_due(db: Session) -> bool:
    """Whether the drain's claim_next would find a row: queued and due by database time."""
    from app.models.models import OutboxEmail

    return (
        db.query(OutboxEmail.id)
        .filter(
            OutboxEmail.status == "queued", OutboxEmail.next_attempt_at <= func.clock_timestamp()
        )
        .first()
        is not None
    )


@pytest.fixture
def hold_emails(monkeypatch):
    """Call it to leave emails in the outbox after each later request, for tests of the queue
    itself. Sign in first, since signing in needs its code delivered."""
    return lambda: monkeypatch.setitem(_DELIVER, "on", False)


async def _refuse_real_discord(self, route, **kwargs):
    raise AssertionError(f"a test reached Discord's real API: {route.method} {route.path}")


# Set once for the whole session rather than per test, so monkeypatch.undo() can't lift it.
DiscordRest._request = _refuse_real_discord


@pytest.fixture(autouse=True)
def mock_discord_rest(monkeypatch) -> FakeDiscord:
    """Replaces the bot's REST client with an in-memory server; add guilds to it per test."""
    fake = FakeDiscord()
    monkeypatch.setattr("app.services.discord.rest.get_rest", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def mock_discord_http(monkeypatch):
    """Stubs every Discord OAuth call at `_request`. Set `side_effect` to answer by path;
    an unstubbed call fails the test."""
    mock = MagicMock(side_effect=AssertionError("unstubbed Discord OAuth call"))
    monkeypatch.setattr("app.services.discord.oauth._request", mock)
    return mock


@pytest.fixture(scope="function")
def client(db):
    from app.main import app

    def override_get_db():
        try:
            yield db
        finally:
            # Production gives each request a fresh session; expiring stands in
            # for that, so one request's loaded state can't leak into the next.
            db.expire_all()

    app.dependency_overrides[get_db] = override_get_db

    def deliver(_response) -> None:
        if not _DELIVER["on"]:
            return
        if _email_due(db):
            deliver_emails(db)
        else:
            # What the drain's claim_next does when nothing is due, without starting an event loop.
            db.rollback()

    with TestClient(app, raise_server_exceptions=True) as c:
        c.event_hooks["response"].append(deliver)
        yield c

    app.dependency_overrides.clear()


# Signs test interactions; `discord_on` installs its public key as DISCORD_PUBLIC_KEY.
DISCORD_TEST_KEY = Ed25519PrivateKey.generate()


@pytest.fixture
def discord_on(client, db, monkeypatch):
    """Turns the Discord feature switch on, with dev-shaped settings. Background builds use the
    test session instead of opening their own."""
    from app.core.config import get_settings
    from app.core.discord.deps import discord_is_enabled, require_discord_enabled
    from app.main import app

    settings = get_settings()
    values = {
        "discord_application_id": "1000",
        "discord_public_key": DISCORD_TEST_KEY.public_key().public_bytes_raw().hex(),
        "discord_bot_token": "bot-token",
        "discord_client_secret": "client-secret",
        "frontend_url": "http://localhost:3000/",
    }
    for name, value in values.items():
        monkeypatch.setattr(settings, name, value)
    app.dependency_overrides[require_discord_enabled] = lambda: None
    app.dependency_overrides[discord_is_enabled] = lambda: True
    monkeypatch.setattr("app.core.discord.build.default_session_scope", lambda: nullcontext(db))


# ---------------------------------------------------------------------------
# Auth helper
# ---------------------------------------------------------------------------


def add_email(db: Session, user: User, email: str, *, verified: bool = True) -> None:
    """Gives `user` another address besides their primary."""
    verified_at = datetime.now(UTC) if verified else None
    db.add(UserEmail(user_id=user.id, email=email, verified_at=verified_at))
    db.commit()


def age_emails(db: Session) -> None:
    """Makes every address old enough for an undo link to restore."""
    long_ago = datetime.now(UTC) - timedelta(days=30)
    db.query(UserEmail).update({"created_at": long_ago})
    verified = db.query(UserEmail).filter(UserEmail.verified_at.is_not(None))
    verified.update({"verified_at": long_ago})
    db.commit()


def sent_emails(mock_send_email: AsyncMock) -> list[tuple[str, str]]:
    """(recipient, subject) for each email the autouse email mock sent."""
    return [(call.args[0], call.args[1]) for call in mock_send_email.call_args_list]


def emailed_code() -> str:
    """The code in the last email sent through the autouse email mock."""
    from app.services import email_service

    body = email_service._send.call_args.args[2]  # ty: ignore[missing-attribute]
    match = re.search(r"Your code: (\d{6})", body)
    assert match is not None, body
    return match.group(1)


def pin_utc_hour(monkeypatch: pytest.MonkeyPatch, hour: int) -> datetime:
    """Pin "now" to `hour` UTC today, an hour chosen so the tested zone's date
    differs from UTC's; at other hours a test couldn't tell the zones apart."""
    pinned = datetime.now(UTC).replace(hour=hour, minute=0, second=0, microsecond=0)

    class PinnedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            value = pinned.astimezone(tz) if tz else pinned.replace(tzinfo=None)
            return cls.fromisoformat(value.isoformat())

    for module in (models, scheduler, tournament_schemas):
        monkeypatch.setattr(module, "datetime", PinnedDatetime)
    return pinned


def end_on_local_day(
    db: Session, tournament: Tournament, timezone: str, days_ago: int, now: datetime | None = None
) -> None:
    """Put the tournament in `timezone` with its last day `days_ago` days before today there."""
    tournament.timezone = timezone
    local_now = (now or datetime.now(UTC)).astimezone(ZoneInfo(timezone))
    last = local_now.date() - timedelta(days=days_ago)
    for track in tournament.primary_tracks:
        track.start_date = last
        track.end_date = last
    db.commit()


def step_up(db: Session, raw_token: str) -> None:
    """Lets the session make sensitive requests, as entering a step-up code would."""
    db.query(UserSession).filter(UserSession.token_hash == _hash_token(raw_token)).update(
        {"code_verified_at": datetime.now(UTC)}
    )
    db.commit()


def login(client: TestClient, email: str, password: str, *, stepped_up: bool = True):
    """
    Signs in through the password and code steps, storing the cookie on the client, and steps up
    unless told not to. Returns the code verify response, or the login response when it didn't
    ask for a code (such as a 401).
    """
    from app.main import app
    from app.services import email_service

    res = client.post("/auth/login/", json={"email": email, "password": password})
    if res.status_code != 200 or not res.json()["code_required"]:
        return res
    verify = client.post(
        "/auth/code/verify/",
        json={
            "challenge_token": res.json()["challenge"]["challenge_token"],
            "code": emailed_code(),
        },
    )
    # So tests that count sends see only their own.
    email_service._send.reset_mock()  # ty: ignore[missing-attribute]
    if stepped_up and verify.status_code == 200:
        step_up(next(app.dependency_overrides[get_db]()), verify.cookies["access_token"])
    return verify
