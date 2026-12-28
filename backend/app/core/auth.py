"""
Core auth utilities.

- Password hashing via Argon2 (pwdlib), still verifying legacy bcrypt hashes
- Sessions (opaque DB-backed tokens)
- Verification tokens (the emailed links)
- FastAPI dependencies: get_current_session, get_current_user, require_admin

Tournament-level permission checking lives in app/core/tournament/permissions.py.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal, TypedDict

from fastapi import Cookie, Depends, HTTPException, Request, Response, status
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from pwdlib.hashers.bcrypt import BcryptHasher
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security_log import SESSION_CREATED, RequestClient, log_security_action
from app.db.session import get_db
from app.models.models import OAuthProvider, User, UserSession, VerificationToken

# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------


class _LegacyBcryptHasher(BcryptHasher):
    """Verifies the $2b$ hashes written by the old passlib setup.

    passlib silently truncated passwords to bcrypt's 72-byte limit; bcrypt 5
    raises ValueError instead. Truncating here keeps passwords set under
    passlib verifiable, and keeps an over-long login attempt a 401, not a 500.
    """

    def verify(self, password: str | bytes, hash: str | bytes) -> bool:
        if isinstance(password, str):
            password = password.encode("utf-8")
        return super().verify(password[:72], hash)


# New hashes use Argon2 (the first hasher). The bcrypt hasher only verifies
# legacy hashes; login upgrades them to Argon2 via verify_and_update_password.
pwd_context = PasswordHash((Argon2Hasher(), _LegacyBcryptHasher()))

# Login verifies against this when no account matches, so an unknown email
# takes as long as a wrong password.
DUMMY_PASSWORD_HASH = pwd_context.hash(secrets.token_urlsafe(16))


def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def verify_and_update_password(plain: str, hashed: str) -> tuple[bool, str | None]:
    """Verify, and return a replacement hash when `hashed` uses an outdated
    scheme or parameters (e.g. a legacy bcrypt hash). The caller persists it."""
    return pwd_context.verify_and_update(plain, hashed)


# ---------------------------------------------------------------------------
# Sessions
# The access_token cookie holds a random opaque token, checked against the
# database on every request so a session can be revoked immediately. Only its
# SHA-256 hash is stored (see _hash_token).
# ---------------------------------------------------------------------------

SESSION_EXPIRE_DAYS = 7  # fixed from creation — no sliding renewal
SESSION_ACTIVITY_THROTTLE = timedelta(minutes=15)  # last_active_at update granularity


def _hash_token(raw_token: str) -> str:
    """SHA-256 hex digest of a raw session or verification token.

    Both are secrets.token_urlsafe(32): 256 random bits, unguessable at any
    hashing speed. Slow salted hashes (Argon2, bcrypt) only protect guessable
    secrets like passwords, and their salt rules out lookup by hash. SHA-256
    is deterministic, so the token_hash unique index finds the row directly.
    """
    return hashlib.sha256(raw_token.encode()).hexdigest()


def get_client_ip(request: Request) -> str | None:
    """
    Prefers X-Forwarded-For (Railway's proxy sits in front of the app), falls back
    to the direct connection IP. Takes the first entry — the original
    client — since X-Forwarded-For can be a comma-separated chain of proxies.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def get_request_client(request: Request) -> RequestClient:
    return RequestClient(get_client_ip(request), request.headers.get("user-agent"))


def create_session(
    db: Session,
    user_id: int,
    client: RequestClient | None = None,
    invitation_id: int | None = None,
    *,
    email: str | None = None,
    admin_code: bool = False,
) -> str:
    """
    Creates a new session, logs the sign-in, and commits. Returns the raw token — this is the only
    time it exists in plaintext; only its SHA-256 hash is persisted. `email` is the address signed
    in with, and `admin_code` whether an admin's one-time code was used.
    """
    client = client or RequestClient()
    now = datetime.now(UTC)
    raw_token = secrets.token_urlsafe(32)

    session_row = UserSession(
        user_id=user_id,
        token_hash=_hash_token(raw_token),
        user_agent=client.user_agent,
        ip_address=client.ip_address,
        invitation_id=invitation_id,
        expires_at=now + timedelta(days=SESSION_EXPIRE_DAYS),
    )
    db.add(session_row)
    db.flush()
    user = db.get(User, user_id)
    assert user is not None
    extra = {"email": email, **({"admin_code": True} if admin_code else {})}
    log_security_action(
        db, user, SESSION_CREATED, client=client, session=session_row, extra_data=extra
    )
    db.commit()

    return raw_token


def get_active_session(db: Session, raw_token: str) -> UserSession | None:
    """
    Looks up a session by its raw token. Returns the row if valid (not
    revoked, not expired), else None.

    Updates last_active_at, but only if it's stale by
    SESSION_ACTIVITY_THROTTLE or more — this field is display-only (the
    settings device list's "active Xh ago"), not part of any validity
    check, so it doesn't need writing on every request.
    """
    now = datetime.now(UTC)
    token_hash = _hash_token(raw_token)

    session_row = (
        db.query(UserSession)
        .filter(
            UserSession.token_hash == token_hash,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
        .first()
    )

    if session_row is None:
        return None

    if (
        session_row.last_active_at is None
        or (now - session_row.last_active_at) >= SESSION_ACTIVITY_THROTTLE
    ):
        session_row.last_active_at = now
        db.commit()

    return session_row


def revoke_session(db: Session, session_row: UserSession) -> None:
    """Revokes a single session — e.g. explicit logout of just this device."""
    session_row.revoked_at = datetime.now(UTC)
    db.commit()


def revoke_all_other_sessions(db: Session, user_id: int, keep_session_id: int) -> None:
    """'Log out everywhere' — revokes every session for the user except the current one."""
    now = datetime.now(UTC)
    db.query(UserSession).filter(
        UserSession.user_id == user_id,
        UserSession.id != keep_session_id,
        UserSession.revoked_at.is_(None),
    ).update({"revoked_at": now}, synchronize_session=False)
    db.commit()


def revoke_all_sessions(db: Session, user_id: int) -> None:
    """Revokes every session for the user, including the one making the request."""
    now = datetime.now(UTC)
    db.query(UserSession).filter(
        UserSession.user_id == user_id,
        UserSession.revoked_at.is_(None),
    ).update({"revoked_at": now}, synchronize_session=False)
    db.commit()


# ---------------------------------------------------------------------------
# Auth cookie
# ---------------------------------------------------------------------------

COOKIE_NAME = "access_token"
COOKIE_MAX_AGE = 7 * 24 * 60 * 60  # 7 days in seconds


def set_auth_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    is_prod = settings.app_env == "production"
    is_preview = settings.app_env == "preview"
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        secure=is_prod or is_preview,
        samesite="lax",
        max_age=COOKIE_MAX_AGE,
        path="/",
        domain=".socalscioly.org" if is_prod else None,
    )


def clear_auth_cookie(response: Response) -> None:
    settings = get_settings()
    is_prod = settings.app_env == "production"
    is_preview = settings.app_env == "preview"
    response.delete_cookie(
        key=COOKIE_NAME,
        path="/",
        domain=".socalscioly.org" if is_prod else None,
        samesite="lax",
        secure=is_prod or is_preview,
    )


# ---------------------------------------------------------------------------
# Verification tokens
# Backs undoing an email change, password reset, and invitation links. Raw token is emailed to the user; only its SHA-256 hash
# is ever persisted (VerificationToken.token_hash, via _hash_token).
# ---------------------------------------------------------------------------

Purpose = Literal["password_reset", "email_change_revert", "invitation"]

TOKEN_TTL: dict[Purpose, timedelta] = {
    "password_reset": timedelta(hours=1),
    "email_change_revert": timedelta(days=7),
    "invitation": timedelta(days=7),
}

RATE_LIMIT_WINDOW = timedelta(seconds=60)


def create_verification_token(
    db: Session,
    user_id: int,
    purpose: Purpose,
    new_email: str | None = None,
) -> str:
    """
    Commits a new token for (user_id, purpose) and returns it raw, the only
    time it exists in plaintext. Invalidates that pair's older unused tokens,
    so only the newest link works. Raises 429 if one was issued within
    RATE_LIMIT_WINDOW.
    """
    now = datetime.now(UTC)

    existing = (
        db.query(VerificationToken)
        .filter(
            VerificationToken.user_id == user_id,
            VerificationToken.purpose == purpose,
            VerificationToken.used_at.is_(None),
            VerificationToken.expires_at > now,
        )
        .all()
    )

    for row in existing:
        if row.created_at is not None and (now - row.created_at) < RATE_LIMIT_WINDOW:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"A {purpose} request was already made recently. Please wait before retrying.",
            )

    for row in existing:
        row.used_at = now

    raw_token = secrets.token_urlsafe(32)

    token_row = VerificationToken(
        user_id=user_id,
        token_hash=_hash_token(raw_token),
        purpose=purpose,
        new_email=new_email,
        expires_at=now + TOKEN_TTL[purpose],
    )
    db.add(token_row)
    db.commit()

    return raw_token


UndoChange = Literal["added", "primary", "removed", "google_connected", "google_disconnected"]


class UndoEmail(TypedDict):
    email: str
    label: str | None
    created_at: str
    verified_at: str | None


class UndoGoogle(TypedDict):
    sub: str
    email: str | None
    created_at: str


class Undo(TypedDict):
    """The change an undo link was sent for, and the addresses and Google account it restores: the
    ones from just before the change, without those recent enough to be the same attacker's."""

    change: UndoChange
    email: str
    emails: list[UndoEmail]
    google: UndoGoogle | None


def create_undo_token(db: Session, user: User, change: UndoChange, email: str) -> str:
    """
    Adds a token that restores the user's emails and Google connection to how they are now, in
    the caller's transaction, and returns it raw. Call it before making the change to `email`.
    Older undo links stay open, or whoever took over an account could cancel them by making
    another change.
    """
    now = datetime.now(UTC)
    recent = now - TOKEN_TTL["email_change_revert"]
    google = next((i for i in user.oauth_identities if i.provider == OAuthProvider.google), None)
    # What the change takes off goes back however recent it is.
    taking_off = change in ("removed", "google_disconnected")
    if google is not None:
        goes_back = taking_off and (google.email_at_provider or "") == email
        # A Google sign-up connects it before calling this.
        if change == "google_connected" or (google.created_at > recent and not goes_back):
            google = None
    undo = Undo(
        change=change,
        email=email,
        emails=[
            UndoEmail(
                email=row.email,
                label=row.label,
                created_at=row.created_at.isoformat(),
                verified_at=row.verified_at.isoformat() if row.verified_at else None,
            )
            for row in user.emails
            if row.is_primary
            or (taking_off and row.email == email)
            or max(row.created_at, row.verified_at or row.created_at) <= recent
        ],
        google=UndoGoogle(
            sub=google.provider_account_id,
            email=google.email_at_provider,
            created_at=google.created_at.isoformat(),
        )
        if google is not None
        else None,
    )
    raw_token = secrets.token_urlsafe(32)
    db.add(
        VerificationToken(
            user_id=user.id,
            token_hash=_hash_token(raw_token),
            purpose="email_change_revert",
            new_email=user.email,
            undo=dict(undo),
            expires_at=now + TOKEN_TTL["email_change_revert"],
        )
    )
    db.flush()
    return raw_token


def find_undo_token(db: Session, raw_token: str) -> VerificationToken | None:
    """An undo link's row while it still works, without using it up."""
    return (
        db.query(VerificationToken)
        .filter(
            VerificationToken.token_hash == _hash_token(raw_token),
            VerificationToken.purpose == "email_change_revert",
            VerificationToken.used_at.is_(None),
            VerificationToken.expires_at > datetime.now(UTC),
        )
        .first()
    )


def consume_verification_token(
    db: Session,
    raw_token: str,
    expected_purpose: Purpose,
) -> VerificationToken | None:
    """
    Validates and consumes a raw token for the given purpose.

    Returns the VerificationToken row (with .user_id / .new_email available)
    on success, or None if no matching, unexpired, unconsumed token is found.
    Marks the row used_at on success — tokens are single-use.

    Lookup and consume are one UPDATE ... RETURNING, so of two concurrent
    requests with the same token only one gets the row back; the other's
    WHERE no longer matches once used_at is set.
    """
    now = datetime.now(UTC)

    row = db.scalars(
        update(VerificationToken)
        .where(
            VerificationToken.token_hash == _hash_token(raw_token),
            VerificationToken.purpose == expected_purpose,
            VerificationToken.used_at.is_(None),
            VerificationToken.expires_at > now,
        )
        .values(used_at=now)
        .returning(VerificationToken)
    ).one_or_none()
    db.commit()

    return row


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------


def get_current_session(
    access_token: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> UserSession:
    """
    Reads the opaque session token from the httpOnly 'access_token' cookie
    and resolves it to an active UserSession row.
    Raises 401 if missing, invalid, expired, or revoked.

    Split out from get_current_user so routes that need the session itself
    (e.g. "log out everywhere" needs to exclude the current session, the
    settings device list needs to mark which one is current) can depend on
    this directly instead of re-deriving it from the user.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
    )
    if not access_token:
        raise credentials_exception

    session_row = get_active_session(db, access_token)
    if session_row is None:
        raise credentials_exception

    return session_row


def get_current_user(
    session_row: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> User:
    """
    Resolves the current session to its User.
    Raises 401 if the user no longer exists or isn't active.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
    )

    user = (
        db.query(User)
        .filter(
            User.id == session_row.user_id,
            User.status == "active",
        )
        .first()
    )
    if user is None:
        raise credentials_exception

    return user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    """
    Dependency — restricts a route to site admins (e.g. GET /admin/users/).

    For tournament-level permission checks use require_permission() from
    app.core.tournament.permissions instead.
    """
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )
    return current_user
