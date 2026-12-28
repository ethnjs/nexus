"""OAuth start + callback for Google (sign-in and linking) and Discord (linking only).
Browser navigations, so failures redirect instead of returning JSON. Provider access
tokens are used once and never stored."""

import asyncio
import secrets
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import urlencode

from authlib.integrations.base_client import OAuthError
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.api.routes.auth import _challenge_response
from app.core.auth import create_session, get_active_session, get_request_client, set_auth_cookie
from app.core.config import get_settings
from app.core.discord.deps import discord_is_enabled, require_discord_enabled
from app.core.discord.marks import mark_account_everywhere
from app.core.email_codes import require_recent_code, start_challenge
from app.core.email_outbox import queue_email
from app.core.oauth import (
    AccountAgeLocked,
    AccountInactive,
    IdentityLinkError,
    connect_google,
    discord_link_redirect_uri,
    email_and_sub,
    find_google_user,
    frontend_redirect,
    get_google_oauth,
    google_name,
    google_proves_inbox,
    google_redirect_uri,
    google_sign_up_target,
    is_discord_link_configured,
    is_google_configured,
    link_identity,
    refresh_google_email,
    safe_redirect_path,
    with_query,
    with_redirect,
)
from app.core.profile_status import is_onboarding_complete
from app.core.security_log import RequestClient
from app.core.tournament.invitations import adds_address, find_invitation, is_claimed
from app.core.user_emails import google_identity, users_by_email
from app.db.session import get_db
from app.models.models import OAuthProvider, User, UserSession, VerificationToken
from app.schemas.auth import AuthorizeUrlResponse, GoogleInvitationStart
from app.services.discord import oauth as discord_oauth
from app.services.email_service import (
    Email,
    discord_linked_notice,
    google_sign_up_code_email,
    sign_in_code_email,
)

router = APIRouter(tags=["auth"])


def _bounce(request: Request, path: str, *, raw_token: str | None = None) -> RedirectResponse:
    request.session.clear()
    response = RedirectResponse(frontend_redirect(path), status_code=302)
    if raw_token is not None:
        set_auth_cookie(response, raw_token)
    return response


def _error_path(
    intent: str | None, code: str, redirect: str | None = None, *, page: str = "/sign-in"
) -> str:
    if intent == "link":
        return with_query("/settings/security", error=code)
    return with_redirect(with_query(page, error=code), redirect)


# The Google routes are async, unlike the rest, because authlib's Starlette client is; their
# database work runs in threads.
@router.get("/auth/oauth/google/start/")
async def google_start(request: Request, redirect: str | None = None):
    if not is_google_configured():
        return RedirectResponse(
            frontend_redirect(
                _error_path("login", "google_unavailable", safe_redirect_path(redirect))
            ),
            status_code=302,
        )
    # Left by a Google sign-in from an invitation that never came back.
    request.session.pop("oauth_invitation_id", None)
    request.session.pop("oauth_new_account", None)
    request.session["oauth_intent"] = "login"
    request.session["oauth_redirect"] = safe_redirect_path(redirect)
    return await get_google_oauth().google.authorize_redirect(
        request,
        google_redirect_uri(),
        prompt="select_account",
    )


@router.post(
    "/auth/oauth/google/start/",
    response_model=AuthorizeUrlResponse,
    responses={
        403: {"description": "A fresh code is needed first (detail.code step_up_required)"},
        503: {"description": "Google sign-in isn't configured"},
    },
)
async def google_link_start(
    request: Request,
    session_row: UserSession = Depends(require_recent_code),
) -> dict[str, str]:
    """
    Starts linking a Google account to the signed-in user: send the browser to the returned
    Google URL. Google returns to Security settings with `?linked=google` or `?error=`.
    """
    if not is_google_configured():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Google sign-in isn't available right now."
        )
    redirect_uri = google_redirect_uri()
    google = get_google_oauth().google
    authorization = await google.create_authorization_url(redirect_uri, prompt="select_account")
    request.session.clear()
    request.session.update({"oauth_intent": "link", "oauth_link_user_id": session_row.user_id})
    await google.save_authorize_data(request, redirect_uri=redirect_uri, **authorization)
    return {"url": authorization["url"]}


def _invitation_and_hint(
    db: Session, raw_token: str, new_account: bool
) -> tuple[int, str | None] | None:
    """The invitation's id, and the Google account to suggest, if only one will do."""
    invitation = find_invitation(db, raw_token)
    if invitation is None:
        return None
    if not is_claimed(invitation):
        return invitation.id, invitation.new_email if new_account else None
    identity = google_identity(db, invitation.user)
    hint = identity.provider_account_id if identity is not None else invitation.new_email
    return invitation.id, hint


@router.post(
    "/auth/oauth/google/invitation/",
    response_model=AuthorizeUrlResponse,
    responses={
        404: {"description": "Not a link we sent, or the invitation is gone"},
        503: {"description": "Google sign-in isn't configured"},
    },
)
async def google_invitation_start(
    body: GoogleInvitationStart, request: Request, db: Session = Depends(get_db)
) -> dict[str, str]:
    """
    Starts Google sign-in from an invitation email's link: send the browser to the returned Google
    URL. When the invited address already has an account, only that account's Google works. With
    `new_account`, only a Google account with the invited address does. Google returns to
    /invitation once signed in, or to /sign-in or /sign-up with `?error=`.
    """
    if not is_google_configured():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Google sign-in isn't available right now."
        )
    found = await asyncio.to_thread(_invitation_and_hint, db, body.token, body.new_account)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This invitation link no longer works.")
    invitation_id, hint = found
    redirect_uri = google_redirect_uri()
    google = get_google_oauth().google
    authorization = await google.create_authorization_url(
        redirect_uri,
        prompt="select_account",
        **({"login_hint": hint} if hint else {}),
    )
    request.session.clear()
    request.session.update(
        {
            "oauth_intent": "login",
            "oauth_redirect": "/invitation",
            "oauth_invitation_id": invitation_id,
            "oauth_new_account": body.new_account,
        }
    )
    await google.save_authorize_data(request, redirect_uri=redirect_uri, **authorization)
    return {"url": authorization["url"]}


@router.get("/auth/oauth/google/callback/")
async def google_callback(
    request: Request,
    access_token: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
):
    intent = request.session.get("oauth_intent")
    saved_redirect = request.session.get("oauth_redirect")
    link_user_id = request.session.get("oauth_link_user_id")
    invitation_id = request.session.get("oauth_invitation_id")
    new_account = bool(request.session.get("oauth_new_account"))
    page = "/sign-up" if new_account else "/sign-in"

    provider_error = request.query_params.get("error")
    if provider_error:
        code = "google_cancelled" if provider_error == "access_denied" else "google_failed"
        return _bounce(request, _error_path(intent, code, saved_redirect, page=page))

    try:
        token = await get_google_oauth().google.authorize_access_token(request)
    except OAuthError as exc:
        code = "google_cancelled" if exc.error == "access_denied" else "google_failed"
        return _bounce(request, _error_path(intent, code, saved_redirect, page=page))

    claims = token.get("userinfo") or {}
    if intent == "link":
        path = await asyncio.to_thread(
            _link_google, db, access_token, link_user_id, claims, get_request_client(request)
        )
        return _bounce(request, path)

    path, raw_token = await asyncio.to_thread(
        _sign_in_with_google,
        db,
        claims,
        saved_redirect,
        get_request_client(request),
        invitation_id,
        new_account,
    )
    return _bounce(request, path, raw_token=raw_token)


# The Google callback's database work, run in a thread so it never blocks the event loop.


def _link_google(
    db: Session,
    access_token: str | None,
    link_user_id: int | None,
    claims: dict,
    client: RequestClient,
) -> str:
    """Connects Google to the signed-in account and returns the redirect path."""
    session_row = get_active_session(db, access_token) if access_token else None
    if session_row is None or session_row.user_id != link_user_id:
        return _error_path("link", "google_failed")
    try:
        email, sub = email_and_sub(claims)
        connect_google(
            db, session_row, sub, email, client, proven=google_proves_inbox(email, claims)
        )
    except (IdentityLinkError, ValueError) as exc:
        code = exc.code if isinstance(exc, IdentityLinkError) else "google_failed"
        return _error_path("link", code)
    return "/settings/security?linked=google"


def _wrong_google_account(
    db: Session, invitation: VerificationToken, email: str, user: User | None, new_account: bool
) -> str | None:
    """The error code when an invitation's link doesn't allow this Google account, which is signed
    in to `user`, if anyone."""
    if is_claimed(invitation):
        account = user or users_by_email(db, email).first()
        if account is None or account.id != invitation.user_id:
            return "google_invited_account"
    elif new_account and email != invitation.new_email:
        return "google_invited_email"
    return None


def _sign_in_with_google(
    db: Session,
    claims: dict,
    saved_redirect: str | None,
    client: RequestClient,
    invitation_id: int | None,
    new_account: bool,
) -> tuple[str, str | None]:
    """
    The redirect path, and the new session's raw token when a linked Google account signs in
    while codes are off. Otherwise the path hands a code challenge to the sign-in page's code
    step: sign-in for a linked Google account, and sign-up for any other, which creates, claims,
    or links an account only once the code is entered.
    """
    page = "/sign-up" if new_account else "/sign-in"
    invitation = db.get(VerificationToken, invitation_id) if invitation_id is not None else None
    try:
        email, sub = email_and_sub(claims)
        user = find_google_user(db, sub)
        if invitation is not None:
            wrong = _wrong_google_account(db, invitation, email, user, new_account)
            if wrong is not None:
                return _error_path("login", wrong, saved_redirect, page=page), None
        target = google_sign_up_target(db, email) if user is None else None
        if user is not None:
            refresh_google_email(db, user, email, client, proven=google_proves_inbox(email, claims))
    except AccountAgeLocked:
        return "/account-unavailable?reason=locked", None
    except AccountInactive:
        return _error_path("login", "google_account_inactive", saved_redirect, page=page), None
    except IdentityLinkError as exc:
        return _error_path("login", exc.code, saved_redirect, page=page), None
    except ValueError:
        return _error_path("login", "google_failed", saved_redirect, page=page), None

    if user is None:
        path = _code_step(
            db,
            saved_redirect,
            email,
            "sign_up",
            google_sign_up_code_email,
            google="link" if target is not None and target.has_password else "sign_up",
            google_sub=sub,
            first_name=google_name(claims.get("given_name")),
            last_name=google_name(claims.get("family_name")),
        )
        return path, None

    if not get_settings().login_codes_required:
        raw_token = create_session(db, user.id, client, email=email)
        if is_onboarding_complete(user, db=db):
            return saved_redirect or "/dashboard", raw_token
        return with_redirect("/onboarding", saved_redirect), raw_token
    path = _code_step(
        db,
        saved_redirect,
        email,
        "sign_in",
        sign_in_code_email,
        user=user,
        invitation_id=invitation.id if invitation and adds_address(invitation) else None,
    )
    return path, None


def _code_step(
    db: Session,
    saved_redirect: str | None,
    email: str,
    purpose: Literal["sign_in", "sign_up"],
    code_email: Callable[[str], Email],
    *,
    google: str | None = None,
    **challenge: Any,
) -> str:
    """Starts a challenge, emails its code, and returns the sign-in page path that hands it over
    in the fragment, which never reaches a server log. `google` tells the page what the code
    finishes."""
    sign_in = with_redirect("/sign-in", saved_redirect)
    hint = {"google": google} if google else {}
    try:
        challenge_token, code, row = start_challenge(db, purpose, email=email, **challenge)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_429_TOO_MANY_REQUESTS:
            raise
        # A code went out under a minute ago; the page reopens it if this tab saved it.
        return f"{sign_in}#{urlencode({'email': email, **hint})}"
    sent = queue_email(db, email, code_email(code), email_code=row)
    db.commit()
    response = _challenge_response(challenge_token, row, sent)
    fragment = urlencode(
        {
            "email": email,
            "challenge_token": challenge_token,
            "expires_in": response.expires_in,
            "resend_in": response.resend_in,
            **({"email_undeliverable": "1"} if response.email_undeliverable else {}),
            **hint,
        }
    )
    return f"{sign_in}#{fragment}"


@router.post(
    "/auth/oauth/discord/start/",
    response_model=AuthorizeUrlResponse,
    responses={
        403: {"description": "A fresh code is needed first (detail.code step_up_required)"},
        503: {"description": "Discord linking is off"},
    },
)
def discord_start(
    request: Request,
    redirect: str | None = None,
    session_row: UserSession = Depends(require_recent_code),
    enabled: bool = Depends(discord_is_enabled),
):
    """
    Starts linking a Discord account to the signed-in user: send the browser to the returned
    Discord URL. Discord returns to `redirect` (a NEXUS path) with `?linked=discord` or `?error=`.
    """
    if not enabled or not is_discord_link_configured():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Discord linking isn't available right now."
        )
    dest = safe_redirect_path(redirect) or "/connect/discord"
    state = secrets.token_urlsafe(32)
    request.session.clear()
    request.session.update(
        {"discord_state": state, "oauth_link_user_id": session_row.user_id, "oauth_redirect": dest}
    )
    url = discord_oauth.authorize_url(
        redirect_uri=discord_link_redirect_uri(), state=state, scopes=["identify"]
    )
    return {"url": url}


@router.get("/auth/oauth/discord/callback/", dependencies=[Depends(require_discord_enabled)])
def discord_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    access_token: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
):
    expected_state = request.session.get("discord_state")
    link_user_id = request.session.get("oauth_link_user_id")
    dest = request.session.get("oauth_redirect") or "/connect/discord"

    def fail(reason: str) -> RedirectResponse:
        return _bounce(request, with_query(dest, error=reason))

    if error:
        return fail("discord_cancelled" if error == "access_denied" else "discord_failed")
    if not (code and state and expected_state and secrets.compare_digest(state, expected_state)):
        return fail("discord_failed")
    session_row = get_active_session(db, access_token) if access_token else None
    if session_row is None or session_row.user_id != link_user_id:
        return fail("discord_failed")

    try:
        token = discord_oauth.exchange_code(code, discord_link_redirect_uri())
        profile = discord_oauth.fetch_current_user(token["access_token"])
        account_id = str(profile["id"])
    except (discord_oauth.DiscordOAuthError, KeyError):
        return fail("discord_failed")
    username = profile.get("username")

    try:
        # Before link_identity, so its commit carries the marks with the link.
        mark_account_everywhere(db, session_row.user_id, int(account_id))
        _identity, created = link_identity(
            db,
            session_row,
            OAuthProvider.discord,
            account_id,
            get_request_client(request),
            username=username,
        )
    except IdentityLinkError as exc:
        return fail(exc.code)
    if created:
        queue_email(db, session_row.user.email, discord_linked_notice(username))
        db.commit()
    return _bounce(request, with_query(dest, linked="discord"))
