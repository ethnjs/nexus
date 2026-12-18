"""OAuth start + callback for Google (sign-in and linking) and Discord (linking only).
Browser navigations, so failures redirect instead of returning JSON. Provider access
tokens are used once and never stored."""

import asyncio
import secrets
from urllib.parse import urlencode

from authlib.integrations.base_client import OAuthError
from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.routes.auth import _challenge_response
from app.core.auth import create_session, get_active_session, get_client_ip, set_auth_cookie
from app.core.config import get_settings
from app.core.discord.deps import discord_is_enabled, require_discord_enabled
from app.core.discord.marks import mark_account_everywhere
from app.core.email_codes import require_recent_code, start_challenge
from app.core.oauth import (
    AccountExists,
    AccountInactive,
    EmailUnverified,
    IdentityLinkError,
    discord_link_redirect_uri,
    email_and_sub,
    frontend_redirect,
    get_google_oauth,
    google_redirect_uri,
    is_discord_link_configured,
    is_google_configured,
    link_identity,
    resolve_google_login,
    safe_redirect_path,
    with_query,
    with_redirect,
)
from app.core.profile_status import is_onboarding_complete
from app.db.session import get_db
from app.models.models import OAuthIdentity, OAuthProvider, UserSession
from app.schemas.auth import AuthorizeUrlResponse
from app.services.discord import oauth as discord_oauth
from app.services.email_service import (
    send_discord_linked_notice,
    send_identity_linked_notice,
    send_in_background,
    send_sign_in_code_email,
)

router = APIRouter(tags=["auth"])


def _bounce(request: Request, path: str, *, raw_token: str | None = None) -> RedirectResponse:
    request.session.clear()
    response = RedirectResponse(frontend_redirect(path), status_code=302)
    if raw_token is not None:
        set_auth_cookie(response, raw_token)
    return response


def _error_path(intent: str | None, code: str, redirect: str | None = None) -> str:
    if intent == "link":
        return with_query("/settings/security", error=code)
    return with_redirect(with_query("/sign-in", error=code), redirect)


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
):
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


@router.get("/auth/oauth/google/callback/")
async def google_callback(
    request: Request,
    background_tasks: BackgroundTasks,
    access_token: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
):
    intent = request.session.get("oauth_intent")
    saved_redirect = request.session.get("oauth_redirect")
    link_user_id = request.session.get("oauth_link_user_id")

    provider_error = request.query_params.get("error")
    if provider_error:
        code = "google_cancelled" if provider_error == "access_denied" else "google_failed"
        return _bounce(request, _error_path(intent, code, saved_redirect))

    try:
        token = await get_google_oauth().google.authorize_access_token(request)
    except OAuthError as exc:
        code = "google_cancelled" if exc.error == "access_denied" else "google_failed"
        return _bounce(request, _error_path(intent, code, saved_redirect))

    claims = token.get("userinfo") or {}
    if intent == "link":
        path, notice = await asyncio.to_thread(_link_google, db, access_token, link_user_id, claims)
        if notice is not None:
            send_in_background(background_tasks, send_identity_linked_notice, notice[0], notice[1])
        return _bounce(request, path)

    path, raw_token, sign_in_code = await asyncio.to_thread(
        _sign_in_with_google,
        db,
        claims,
        saved_redirect,
        request.headers.get("user-agent"),
        get_client_ip(request),
    )
    if sign_in_code is not None:
        send_in_background(
            background_tasks, send_sign_in_code_email, sign_in_code[0], sign_in_code[1]
        )
    return _bounce(request, path, raw_token=raw_token)


# The Google callback's database work, run in a thread so it never blocks the event loop.


def _link_google(
    db: Session, access_token: str | None, link_user_id: int | None, claims: dict
) -> tuple[str, tuple[str, str | None] | None]:
    """The redirect path, and the (account email, Google email) to notify if it linked."""
    session_row = get_active_session(db, access_token) if access_token else None
    if session_row is None or session_row.user_id != link_user_id:
        return _error_path("link", "google_failed"), None
    try:
        email, sub = email_and_sub(claims)
        identity = link_identity(db, session_row.user, OAuthProvider.google, sub, email=email)
    except (IdentityLinkError, ValueError) as exc:
        code = exc.code if isinstance(exc, IdentityLinkError) else "google_failed"
        return _error_path("link", code), None
    notice = (session_row.user.email, identity.email_at_provider)
    return "/settings/security?linked=google", notice


def _sign_in_with_google(
    db: Session,
    claims: dict,
    saved_redirect: str | None,
    user_agent: str | None,
    ip_address: str | None,
) -> tuple[str, str | None, tuple[str, str] | None]:
    """
    The redirect path, plus either the new session's raw token (only while codes are off) or the
    (account email, code) to send. The path hands the challenge to the sign-in page's code step
    in its fragment, which never reaches a server log.
    """
    try:
        user, _created = resolve_google_login(db, claims)
    except AccountExists:
        return _error_path("login", "google_account_exists", saved_redirect), None, None
    except AccountInactive:
        return _error_path("login", "google_account_inactive", saved_redirect), None, None
    except EmailUnverified:
        return _error_path("login", "google_email_unverified", saved_redirect), None, None
    except (ValueError, IntegrityError):
        return _error_path("login", "google_failed", saved_redirect), None, None

    if not get_settings().login_codes_required:
        raw_token = create_session(db, user.id, user_agent=user_agent, ip_address=ip_address)
        if is_onboarding_complete(user, db=db):
            return saved_redirect or "/dashboard", raw_token, None
        return with_redirect("/onboarding", saved_redirect), raw_token, None

    sign_in = with_redirect("/sign-in", saved_redirect)
    try:
        challenge_token, code, row = start_challenge(db, "sign_in", user=user, email=user.email)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_429_TOO_MANY_REQUESTS:
            raise
        # A code went out under a minute ago; the page reopens it if this tab saved it.
        return f"{sign_in}#{urlencode({'email': user.email})}", None, None
    challenge = _challenge_response(challenge_token, row)
    fragment = urlencode(
        {
            "email": user.email,
            "challenge_token": challenge_token,
            "expires_in": challenge.expires_in,
            "resend_in": challenge.resend_in,
        }
    )
    return f"{sign_in}#{fragment}", None, (user.email, code)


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
    background_tasks: BackgroundTasks,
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
        link_identity(db, session_row.user, OAuthProvider.discord, account_id, username=username)
        send_in_background(
            background_tasks, send_discord_linked_notice, session_row.user.email, username
        )
    except IdentityLinkError as exc:
        own = (
            db.query(OAuthIdentity)
            .filter(
                OAuthIdentity.user_id == session_row.user_id,
                OAuthIdentity.provider == OAuthProvider.discord,
            )
            .first()
        )
        if own is None or own.provider_account_id != account_id:
            return fail(exc.code)
        own.username_at_provider = username
        db.commit()
    return _bounce(request, with_query(dest, linked="discord"))
