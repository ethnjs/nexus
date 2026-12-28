"""Google OIDC sign-in, and linking Google or Discord to a signed-in account.

`request.session` (SessionMiddleware) holds only the in-flight handshake —
state, PKCE, nonce, intent. It is not the login session. Login is still the
`access_token` cookie backed by a `UserSession` row.

A Google account with an identity row signs in to its user. Any other Google account creates,
claims, or links an account only once the emailed code proves the inbox (`finish_google_sign_up`):
Google's email claim alone is never proof.
"""

from urllib.parse import urlencode

from authlib.integrations.starlette_client import OAuth
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import create_undo_token
from app.core.config import get_settings
from app.core.email_outbox import queue_email
from app.core.email_suppression import blocking_suppression
from app.core.security_log import (
    ACCOUNT_CREATED,
    DISCORD_CONNECTED,
    EMAIL_ADDED,
    EMAIL_REPLACED,
    EMAIL_VERIFIED,
    GOOGLE_CONNECTED,
    RequestClient,
    log_security_action,
)
from app.core.tournament.guests import absorb_invited_account
from app.core.user_emails import (
    MAX_EMAILS,
    can_sign_in_with,
    clear_label,
    close_codes_and_links,
    google_identity,
    is_unclaimed,
    lock_emails,
    new_user,
    users_by_email,
)
from app.models.models import (
    EmailCode,
    OAuthIdentity,
    OAuthProvider,
    User,
    UserEmail,
    UserSession,
    utcnow,
)
from app.services.email_service import (
    email_added_notice,
    google_address_changed_notice,
    identity_linked_notice,
)

_oauth = None


class AccountInactive(Exception):
    """The matched account can't sign in: deactivated, locked, or the like."""


class AccountAgeLocked(AccountInactive):
    """The account is locked for an under-13 date of birth."""


class IdentityLinkError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def is_google_configured() -> bool:
    settings = get_settings()
    return bool(settings.google_oauth_client_id and settings.google_oauth_client_secret)


def is_discord_link_configured() -> bool:
    settings = get_settings()
    return bool(settings.discord_application_id and settings.discord_client_secret)


def get_google_oauth() -> OAuth:
    """Lazily registered so tests (and a missing client) don't build it at import."""
    global _oauth
    if _oauth is None:
        settings = get_settings()
        _oauth = OAuth()
        _oauth.register(
            name="google",
            client_id=settings.google_oauth_client_id,
            client_secret=settings.google_oauth_client_secret,
            server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
            client_kwargs={
                "scope": "openid email profile",
                "code_challenge_method": "S256",
            },
        )
    return _oauth


def safe_redirect_path(path: str | None) -> str | None:
    """Same rule as frontend `safeRedirectPath`: a single-slash relative path."""
    if not path:
        return None
    if not path.startswith("/") or path.startswith("//") or "://" in path:
        return None
    # Browsers read a backslash as "/" and drop tabs and newlines, so either can turn "/" into "//".
    if "\\" in path or any(char < " " for char in path):
        return None
    return path


def frontend_redirect(path: str) -> str:
    base = get_settings().frontend_url.rstrip("/")
    return base + path


# OAuth redirects go through the frontend proxy, so the session cookie stays first-party.
# They must match the provider's registered URIs exactly, with no trailing slash.
def google_redirect_uri() -> str:
    return frontend_redirect("/api/proxy/auth/oauth/google/callback")


def discord_link_redirect_uri() -> str:
    return frontend_redirect("/api/proxy/auth/oauth/discord/callback")


def discord_install_redirect_uri() -> str:
    return frontend_redirect("/api/proxy/discord/install/callback")


def google_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()[:100]
    return value or None


def email_and_sub(claims: dict) -> tuple[str, str]:
    email = claims.get("email")
    sub = claims.get("sub")
    if not isinstance(email, str) or "@" not in email or len(email) > 255:
        raise ValueError("Google account has no usable email")
    if not isinstance(sub, str) or not sub or len(sub) > 255:
        raise ValueError("Google account has no usable id")
    return email.lower(), sub


def google_proves_inbox(email: str, claims: dict) -> bool:
    """Whether Google's word is enough to call `email` verified. It is for the addresses whose mail
    Google runs, Gmail and Workspace (`hd`). Any other was only checked when the Google account
    was made, and may have changed hands."""
    if claims.get("email_verified") is not True:
        return False
    return email.endswith(("@gmail.com", "@googlemail.com")) or bool(claims.get("hd"))


def _find_identity(db: Session, provider: OAuthProvider, account_id: str) -> OAuthIdentity | None:
    return (
        db.query(OAuthIdentity)
        .filter(
            OAuthIdentity.provider == provider,
            OAuthIdentity.provider_account_id == account_id,
        )
        .first()
    )


def find_google_user(db: Session, sub: str) -> User | None:
    """The user this Google account signs in to, or None. Raises AccountAgeLocked or
    AccountInactive."""
    identity = _find_identity(db, OAuthProvider.google, sub)
    if identity is None:
        return None
    # Like a correct password, a linked Google account proves who's asking, so it may learn this.
    if identity.user.status == "locked" and identity.user.age_locked_at is not None:
        raise AccountAgeLocked()
    if identity.user.status != "active":
        raise AccountInactive()
    return identity.user


def _google_email_row(db: Session, user: User, email: str, *, proven: bool) -> UserEmail | None:
    """The user's row for `email`, or None if it's free to add, absorbing an unclaimed invited
    account that has it when the address is proven. Raises IdentityLinkError when another account
    has it, even unverified."""
    row = db.query(UserEmail).filter(UserEmail.email == email).first()
    if row is None or row.user_id == user.id:
        return row
    if not is_unclaimed(row):
        raise IdentityLinkError("google_email_taken")
    if not proven:
        raise IdentityLinkError("google_email_invited")
    absorb_invited_account(db, user, email)
    return None


def connect_google(
    db: Session,
    session: UserSession,
    sub: str,
    email: str,
    client: RequestClient,
    *,
    proven: bool,
) -> None:
    """
    Connects Google to a signed-in user, puts its address on the account, emails the owner a link
    that undoes both, and commits. `proven` is `google_proves_inbox`. Connecting the same Google
    account again only refreshes its address. Raises IdentityLinkError, having changed nothing.
    """
    user = session.user
    lock_emails(db, user)
    current = google_identity(db, user)
    if current is not None and current.provider_account_id == sub:
        refresh_google_email(db, user, email, client, proven=proven, session=session)
        return
    proven = proven and blocking_suppression(db, email) is None
    try:
        # Before the address, which the account it's connected to usually has too.
        if _find_identity(db, OAuthProvider.google, sub) is not None:
            raise IdentityLinkError("google_already_linked")
        row = _google_email_row(db, user, email, proven=proven)
        added = row is None
        if row is None and len(user.emails) >= MAX_EMAILS:
            raise IdentityLinkError("google_email_limit")
        token = create_undo_token(db, user, "google_connected", email)
        queue_email(db, user.email, identity_linked_notice(email, token), link_token=token)
        if row is None:
            row = UserEmail(email=email, label=clear_label(email))
            user.emails.append(row)
            # Here, so a conflict isn't taken for one on the Google account.
            db.flush()
        if proven and row.verified_at is None:
            row.verified_at = utcnow()
        if added:
            log_security_action(
                db,
                user,
                EMAIL_ADDED,
                client=client,
                session=session,
                extra_data={"email": email},
            )
        link_identity(db, session, OAuthProvider.google, sub, client, email=email)
    except IntegrityError:
        # Another account took the address since the check.
        db.rollback()
        raise IdentityLinkError("google_email_taken") from None
    except IdentityLinkError:
        db.rollback()
        raise


def refresh_google_email(
    db: Session,
    user: User,
    email: str,
    client: RequestClient,
    *,
    proven: bool,
    session: UserSession | None = None,
) -> None:
    """
    Records the address a connected Google account now reports, and commits. A changed one replaces
    the old one on the account, even the primary, with a notice to the old address. One Google
    can't vouch for never replaces the primary: it's added unverified instead.
    """
    lock_emails(db, user)
    identity = google_identity(db, user)
    assert identity is not None
    old, identity.email_at_provider = identity.email_at_provider, email
    proven = proven and blocking_suppression(db, email) is None
    held = db.query(UserEmail).filter(UserEmail.email == email).first()
    row = next((row for row in user.emails if row.email == old), None)

    def log(action: str, **extra: str) -> None:
        log_security_action(db, user, action, client=client, session=session, extra_data=extra)

    # Logging flushes, so a conflict can come before the commit.
    try:
        if held is not None:
            if proven and held.user_id == user.id and held.verified_at is None:
                held.verified_at = utcnow()
                log(EMAIL_VERIFIED, email=email)
        elif row is not None and row.is_primary and not proven:
            if len(user.emails) < MAX_EMAILS:
                token = create_undo_token(db, user, "added", email)
                queue_email(db, user.email, email_added_notice(email, token), link_token=token)
                user.emails.append(UserEmail(email=email, label=clear_label(email)))
                log(EMAIL_ADDED, email=email)
        elif row is not None:
            close_codes_and_links(db, user, email=row.email)
            queue_email(db, row.email, google_address_changed_notice(row.email, email))
            replaced = row.email
            row.email = email
            row.label = clear_label(email) or row.label
            row.verified_at = utcnow() if proven else None
            log(EMAIL_REPLACED, old=replaced, new=email)
        db.commit()
    except IntegrityError:
        # Another account took the address since the check, so the rows stay as they were.
        db.rollback()
        identity.email_at_provider = email
        db.commit()


def google_sign_up_target(db: Session, email: str) -> User | None:
    """The account a Google sign-up for `email` would claim or link, or None to create one.
    Raises AccountInactive, or IdentityLinkError when it has a different Google account, or when
    the address is another account's unverified extra."""
    user = users_by_email(db, email).first()
    if user is None:
        if db.query(UserEmail).filter(UserEmail.email == email).first() is not None:
            raise IdentityLinkError("google_email_taken")
        return None
    if user.status not in ("active", "invited"):
        raise AccountInactive()
    if google_identity(db, user) is not None:
        raise IdentityLinkError("google_link_exists")
    return user


def finish_google_sign_up(db: Session, row: EmailCode, client: RequestClient) -> tuple[User, bool]:
    """
    For a Google sign-up whose code was just entered: creates the account, claims one with no
    password (activating an invite), or links one with a password. Flushes without committing,
    and returns (user, whether it took over an account already in use, which the caller treats
    like Forgot password: tell the owner and sign out its sessions). Raises AccountInactive, or
    IdentityLinkError, after rolling back, when the account or Google account changed meanwhile.
    """
    assert row.google_sub is not None
    # Linked since the callback, say from Settings in another tab: the code still proves the
    # inbox, so sign in to that account, but never with an email that isn't its own.
    linked = find_google_user(db, row.google_sub)
    if linked is not None:
        if not can_sign_in_with(linked, row.email):
            raise IdentityLinkError("google_changed")
        return linked, False
    user = google_sign_up_target(db, row.email)
    took_over = user is not None and user.status == "active"
    if user is None:
        user = new_user(email=row.email, role="user", status="active")
        db.add(user)
    user.status = "active"
    user.first_name = user.first_name or row.first_name
    user.last_name = user.last_name or row.last_name
    try:
        db.flush()
        db.add(
            OAuthIdentity(
                user_id=user.id,
                provider=OAuthProvider.google,
                provider_account_id=row.google_sub,
                email_at_provider=row.email,
            )
        )
        db.flush()
    except IntegrityError:
        db.rollback()
        raise IdentityLinkError("google_changed") from None
    if not took_over:
        log_security_action(db, user, ACCOUNT_CREATED, client=client)
    log_security_action(db, user, GOOGLE_CONNECTED, client=client, extra_data={"email": row.email})
    return user, took_over


def link_identity(
    db: Session,
    session: UserSession,
    provider: OAuthProvider,
    account_id: str,
    client: RequestClient,
    *,
    email: str | None = None,
    username: str | None = None,
) -> tuple[OAuthIdentity, bool]:
    """Attach a provider account to an already-signed-in user, and commit. No email match.
    Returns the identity and whether it's new: relinking the same account only refreshes its
    username.

    Raises IdentityLinkError with `<provider>_link_exists` when the user already has a different
    account for this provider, or `<provider>_already_linked` when another user has this one.
    """
    user = session.user
    existing = _find_identity(db, provider, account_id)
    if existing is not None:
        if existing.user_id != user.id:
            raise IdentityLinkError(f"{provider}_already_linked")
        if username is not None:
            existing.username_at_provider = username
        db.commit()
        return existing, False

    owned = (
        db.query(OAuthIdentity)
        .filter(OAuthIdentity.user_id == user.id, OAuthIdentity.provider == provider)
        .first()
    )
    if owned is not None:
        raise IdentityLinkError(f"{provider}_link_exists")

    row = OAuthIdentity(
        user_id=user.id,
        provider=provider,
        provider_account_id=account_id,
        email_at_provider=email,
        username_at_provider=username,
    )
    db.add(row)
    is_google = provider == OAuthProvider.google
    try:
        log_security_action(
            db,
            user,
            GOOGLE_CONNECTED if is_google else DISCORD_CONNECTED,
            client=client,
            session=session,
            extra_data={"email": email} if is_google else {"username": username},
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise IdentityLinkError(f"{provider}_already_linked") from None
    db.refresh(row)
    return row, True


def with_query(path: str, **params: str) -> str:
    return path + ("&" if "?" in path else "?") + urlencode(params)


def with_redirect(path: str, redirect: str | None) -> str:
    if not redirect:
        return path
    return with_query(path, redirect=redirect)
