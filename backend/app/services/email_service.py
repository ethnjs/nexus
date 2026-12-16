import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from typing import Concatenate, Literal
from urllib.parse import urlencode

import boto3
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.email_suppression import blocks_email

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Content and rendering
#
# Each sender describes its email as an _Email, and both the HTML and the
# plain-text version are built from it, with every value escaped. Colors and
# fonts mirror frontend/app/globals.css. Styling stays inline because email
# clients strip <style> blocks unpredictably; only @font-face lives there.
# ---------------------------------------------------------------------------


class _Bold(str):
    """Template text rendered in bold. Markup is a type, not syntax inside the
    string, so a value such as a tournament name can never trigger it."""


# A paragraph is one string, or segments joined with spaces.
type _Paragraph = str | tuple[str, ...]


@dataclass
class _Email:
    subject: str
    heading: str
    paragraphs: list[_Paragraph]
    footnote: str
    cta_label: str | None = None
    cta_url: str | None = None
    code: str | None = None


_COLOR_BG = "#F7F7F5"
_COLOR_SURFACE = "#FFFFFF"
_COLOR_BORDER = "#E2E2DE"
_COLOR_TEXT_PRIMARY = "#0A0A0A"
_COLOR_TEXT_SECONDARY = "#6B6B65"
_COLOR_TEXT_TERTIARY = "#9B9B93"
_COLOR_TEXT_INVERSE = "#FFFFFF"
_COLOR_ACCENT = "#0A0A0A"

_FONT_SERIF = "Georgia, serif"
_FONT_SANS = "'Geist', system-ui, sans-serif"

_FONT_FACES = """\
  <style>
    @font-face {
      font-family: 'Geist';
      src: url('https://cdn.jsdelivr.net/npm/geist@1.3.1/dist/fonts/geist-sans/Geist-Regular.woff2') format('woff2');
      font-weight: 400;
    }
    @font-face {
      font-family: 'Geist';
      src: url('https://cdn.jsdelivr.net/npm/geist@1.3.1/dist/fonts/geist-sans/Geist-SemiBold.woff2') format('woff2');
      font-weight: 600;
    }
  </style>
"""


_SUPPORT_EMAIL = "support@nexus.socalscioly.org"
_ORG_LINE = "Southern California Science Olympiad, a California 501(c)(3) non-profit"
_CONTACT_SUPPORT = f"contact support by emailing {_SUPPORT_EMAIL}"


def _segments(paragraph: _Paragraph) -> tuple[str, ...]:
    return paragraph if isinstance(paragraph, tuple) else (paragraph,)


def _paragraph_html(paragraph: _Paragraph) -> str:
    return " ".join(
        f"<b>{escape(segment)}</b>" if isinstance(segment, _Bold) else escape(segment)
        for segment in _segments(paragraph)
    )


def _with_support_link(text: str) -> str:
    """Escapes footer text and links the support address. Only for template text."""
    link = f'<a href="mailto:{_SUPPORT_EMAIL}" style="color:{_COLOR_TEXT_SECONDARY};">{_SUPPORT_EMAIL}</a>'
    return escape(text).replace(_SUPPORT_EMAIL, link)


def _render_text(email: _Email) -> str:
    return "\n\n".join(
        [
            email.heading,
            *(" ".join(_segments(paragraph)) for paragraph in email.paragraphs),
            *([f"Your code: {email.code}"] if email.code else []),
            *([f"{email.cta_label}: {email.cta_url}"] if email.cta_url else []),
            email.footnote,
            _ORG_LINE,
        ]
    )


def _action_html(email: _Email) -> str:
    """The code block for code emails, else the button and its fallback link."""
    if email.code:
        return f"""<p style="margin:24px 0 8px 0;padding:16px 0 16px 0.3em;font-size:32px;font-weight:600;letter-spacing:0.3em;color:{_COLOR_TEXT_PRIMARY};background-color:{_COLOR_BG};border:1px solid {_COLOR_BORDER};border-radius:6px;font-family:{_FONT_SANS};text-align:center;">{escape(email.code)}</p>"""
    assert email.cta_label is not None and email.cta_url is not None
    url = escape(email.cta_url)
    return f"""<table role="presentation" cellpadding="0" cellspacing="0" style="margin:24px auto 8px auto;">
                  <tr>
                    <td style="border-radius:6px;background-color:{_COLOR_ACCENT};border:1px solid {_COLOR_ACCENT};">
                      <a href="{url}" style="display:inline-block;padding:16px 20px;font-size:15px;font-weight:600;letter-spacing:0.01em;color:{_COLOR_TEXT_INVERSE};text-decoration:none;border-radius:6px;font-family:{_FONT_SANS};">{escape(email.cta_label)}</a>
                    </td>
                  </tr>
                </table>
                <p style="margin:24px 0 0 0;font-size:12px;line-height:1.5;color:{_COLOR_TEXT_TERTIARY};word-break:break-all;font-family:{_FONT_SANS};text-align:left;">
                  If the button doesn't work, copy and paste this link:<br />
                  <a href="{url}" style="color:{_COLOR_TEXT_SECONDARY};">{url}</a>
                </p>"""


def _render_html(email: _Email) -> str:
    paragraphs = "".join(
        f'<p style="margin:0 0 16px 0;font-size:15px;line-height:1.6;color:{_COLOR_TEXT_SECONDARY};font-family:{_FONT_SANS};text-align:center;">{_paragraph_html(paragraph)}</p>'
        for paragraph in email.paragraphs
    )
    return f"""\
<!DOCTYPE html>
<html>
  <head>
    <meta charset="utf-8" />
{_FONT_FACES}  </head>
  <body style="margin:0;padding:0;background-color:{_COLOR_BG};">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:{_COLOR_BG};padding:40px 20px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:480px;background-color:{_COLOR_SURFACE};border:1px solid {_COLOR_BORDER};border-radius:10px;overflow:hidden;">
            <tr>
              <td style="padding:32px 40px 0 40px;text-align:center;">
                <p style="margin:0;font-size:28px;color:{_COLOR_TEXT_PRIMARY};font-family:{_FONT_SERIF};letter-spacing:-0.02em;">NEXUS</p>
              </td>
            </tr>
            <tr>
              <td style="padding:16px 40px 24px 40px;text-align:center;">
                <h1 style="margin:0 0 20px 0;font-size:22px;line-height:1.3;color:{_COLOR_TEXT_PRIMARY};font-weight:700;font-family:{_FONT_SANS};">{escape(email.heading)}</h1>
                {paragraphs}
                {_action_html(email)}
              </td>
            </tr>
            <tr>
              <td style="padding:20px 40px 32px 40px;border-top:1px solid {_COLOR_BORDER};text-align:left;">
                <p style="margin:0;font-size:12px;line-height:1.5;color:{_COLOR_TEXT_TERTIARY};font-family:{_FONT_SANS};">{_with_support_link(email.footnote)}</p>
                <p style="margin:8px 0 0 0;font-size:12px;line-height:1.5;color:{_COLOR_TEXT_TERTIARY};font-family:{_FONT_SANS};">{escape(_ORG_LINE)}</p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""


def _cta_url(path: str, token: str | None = None) -> str:
    settings = get_settings()
    base = f"{settings.frontend_url.rstrip('/')}{path}"
    return f"{base}?token={token}" if token else base


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

# to, subject, text, html
type _Message = tuple[str, str, str, str]


@lru_cache
def _get_ses_client(
    access_key_id: str, secret_access_key: str, region: str, max_attempts: int
) -> BaseClient:
    # A dedicated Session because the default one isn't thread-safe; the client is,
    # and it's shared across asyncio.to_thread workers.
    session = boto3.session.Session(
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        region_name=region,
    )
    return session.client(
        "sesv2",
        config=Config(
            # boto3's default "legacy" mode doesn't retry SES v2's TooManyRequestsException.
            retries={"mode": "standard", "total_max_attempts": max_attempts},
            # botocore's defaults are 60 s each, per attempt.
            connect_timeout=5,
            read_timeout=10,
        ),
    )


def _ses_client() -> BaseClient:
    settings = get_settings()
    return _get_ses_client(
        settings.aws_access_key_id,
        settings.aws_secret_access_key,
        settings.aws_region,
        settings.ses_max_attempts,
    )


class _SendRateLimiter:
    """Spaces sends `interval` seconds apart to stay under SES's per-second quota.

    Pacing is per process: with N uvicorn workers or replicas, set SES_MAX_SEND_RATE to quota / N.
    """

    def __init__(self) -> None:
        self._next_slot = 0.0

    async def wait(self, interval: float) -> None:
        # No lock needed: nothing is awaited between reading and advancing _next_slot.
        now = time.monotonic()
        slot = max(now, self._next_slot)
        self._next_slot = slot + interval
        if slot > now:
            await asyncio.sleep(slot - now)


_rate_limiter = _SendRateLimiter()


def _log_email(reason: str, to: str, subject: str, text: str) -> None:
    logger.warning(
        "\n%s\nTo:      %s\nSubject: %s\n\n%s\n%s",
        f"-- Email not sent: {reason} ".ljust(72, "-"),
        to,
        subject,
        text,
        "-" * 72,
    )


def _logged_instead(to: str, subject: str, text: str) -> bool:
    """Logs the email instead of sending it, and returns True, for @nexus.dev outside production
    or when SES isn't configured (never the case in production, which Settings refuses to start)."""
    settings = get_settings()

    # Seeded and scripted accounts use @nexus.dev, a real domain someone else owns.
    if settings.app_env != "production" and to.lower().endswith("@nexus.dev"):
        _log_email("@nexus.dev outside production", to, subject, text)
        return True

    if not (settings.aws_access_key_id and settings.aws_secret_access_key):
        if settings.app_env == "development":
            _log_email("SES not configured", to, subject, text)
        else:
            # Preview logs are shared, so the body (with its tokens) stays out of them.
            logger.warning("SES not configured, skipping email to %s: %s", to, subject)
        return True
    return False


async def _send(to: str, subject: str, text: str, html: str) -> None:
    """Sends through SES, which retries throttled attempts, unless `_logged_instead`."""
    if _logged_instead(to, subject, text):
        return
    settings = get_settings()
    # Bounce and complaint events reach /webhooks/ses/ only through the configuration set.
    configuration_set = (
        {"ConfigurationSetName": settings.ses_configuration_set}
        if settings.ses_configuration_set
        else {}
    )
    await _rate_limiter.wait(1 / settings.ses_max_send_rate)
    # The lambda builds the cached client in the thread too: creating one reads its model from disk.
    await asyncio.to_thread(
        lambda **kwargs: _ses_client().send_email(**kwargs),
        **configuration_set,
        FromEmailAddress=settings.email_from_address,
        Destination={"ToAddresses": [to]},
        Content={
            "Simple": {
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {
                    "Text": {"Data": text, "Charset": "UTF-8"},
                    "Html": {"Data": html, "Charset": "UTF-8"},
                },
            },
        },
    )


async def _send_batch(messages: list[_Message]) -> list[bool]:
    """Sends each message through `_send`, one at a time under the rate limit, since SES has no
    batch endpoint for distinct messages. Returns whether each one went out, and logs each failure."""
    sent = []
    for message in messages:
        try:
            await _send(*message)
            sent.append(True)
        except Exception:
            logger.exception("Email failed to %s", message[0])
            sent.append(False)
    return sent


async def _send_email(to: str, email: _Email) -> None:
    await _send(to, email.subject, _render_text(email), _render_html(email))


async def _send_emails(emails: list[tuple[str, _Email]]) -> list[bool]:
    return await _send_batch(
        [(to, e.subject, _render_text(e), _render_html(e)) for to, e in emails]
    )


def remove_from_ses_suppression_list(email: str) -> None:
    """Deletes `email` from the SES account suppression list, if it's there. Blocks on AWS."""
    settings = get_settings()
    if not (settings.aws_access_key_id and settings.aws_secret_access_key):
        return
    try:
        _ses_client().delete_suppressed_destination(EmailAddress=email)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "NotFoundException":
            raise


def send_in_background[**P](
    db: Session,
    background_tasks: BackgroundTasks,
    send: Callable[Concatenate[str, P], Awaitable[None]],
    to: str,
    *args: P.args,
    **kwargs: P.kwargs,
) -> bool:
    """Runs `send(to, ...)` after the response goes out, logging any failure, since no caller is
    left to see it. Returns False without sending when the address hard-bounced."""
    if blocks_email(db, to):
        logger.warning("Not emailing %s: the address bounced", to)
        return False

    async def send_and_log() -> None:
        try:
            await send(to, *args, **kwargs)
        except Exception:
            name = getattr(send, "__name__", send)
            logger.exception("Background email failed: %s to %s", name, to)

    background_tasks.add_task(send_and_log)
    return True


# ---------------------------------------------------------------------------
# Account emails
# ---------------------------------------------------------------------------


async def send_sign_in_code_email(to: str, code: str) -> None:
    await _send_email(
        to,
        _Email(
            subject="Your NEXUS sign-in code",
            heading="Your sign-in code",
            paragraphs=["Enter this code to finish signing in to NEXUS."],
            code=code,
            footnote=f"This code expires in 10 minutes. If you didn't try to sign in, someone may know your password. Secure your account by changing your password, and {_CONTACT_SUPPORT} if you have any questions.",
        ),
    )


async def send_sign_up_code_email(to: str, code: str) -> None:
    await _send_email(
        to,
        _Email(
            subject="Verify your email on NEXUS",
            heading="Verify your email",
            paragraphs=[
                "Thanks for signing up for NEXUS. Enter this code to confirm your email address and create your account.",
            ],
            code=code,
            footnote=f"This code expires in 10 minutes. If you didn't sign up for NEXUS, don't share this code, and {_CONTACT_SUPPORT}.",
        ),
    )


async def send_step_up_code_email(to: str, code: str) -> None:
    await _send_email(
        to,
        _Email(
            subject="Confirm it's you on NEXUS",
            heading="Confirm it's you",
            paragraphs=["Enter this code in NEXUS to continue with the change you're making."],
            code=code,
            footnote=f"This code expires in 10 minutes. If you didn't request it, someone may be signed in to your account. Change your password and {_CONTACT_SUPPORT}.",
        ),
    )


async def send_email_change_email(to_new_email: str, token: str) -> None:
    await _send_email(
        to_new_email,
        _Email(
            subject="Confirm your new email on NEXUS",
            heading="Confirm your new email",
            paragraphs=[
                "You requested to change the email address on your NEXUS account to this address.",
                "Confirm the change below. Your current email stays active until you do.",
            ],
            cta_label="Confirm new email",
            cta_url=_cta_url("/confirm-email-change", token),
            footnote=f"This link expires in 24 hours. If you didn't request this change, {_CONTACT_SUPPORT}.",
        ),
    )


async def send_email_change_requested_notice(
    old_email: str, new_email: str, revert_token: str
) -> None:
    await _send_email(
        old_email,
        _Email(
            subject="Your NEXUS account email is being changed",
            heading="Your email address is being changed",
            paragraphs=[
                f"A request was made to change the email on your NEXUS account to {new_email}.",
                _Bold("If you made this request, no action is needed."),
                "If this wasn't you, please secure your account below.",
            ],
            cta_label="Secure your account",
            cta_url=_cta_url("/revert-email-change", revert_token),
            footnote=f"This link expires in 24 hours. If you need help, {_CONTACT_SUPPORT}.",
        ),
    )


async def send_password_reset_email(to: str, token: str) -> None:
    await _send_email(
        to,
        _Email(
            subject="Reset your password on NEXUS",
            heading="Reset your password",
            paragraphs=[
                "We received a request to reset the password on your NEXUS account.",
                "Choose a new password to regain access.",
            ],
            cta_label="Reset password",
            cta_url=_cta_url("/reset-password", token),
            footnote=f"This link expires in 1 hour. If you didn't request this, {_CONTACT_SUPPORT}.",
        ),
    )


async def send_identity_linked_notice(to: str, provider_email: str | None) -> None:
    await _send_email(
        to,
        _Email(
            subject="Google was connected to your NEXUS account",
            heading="Google was connected to your account",
            paragraphs=[
                f"{provider_email or 'A Google account'} can now be used to sign in to your NEXUS account.",
                "If you didn't do this, secure your account.",
            ],
            cta_label="Review security settings",
            cta_url=_cta_url("/settings/security"),
            footnote=_CONTACT_SUPPORT,
        ),
    )


async def send_discord_linked_notice(to: str, username: str | None) -> None:
    account = f"The Discord account {username}" if username else "A Discord account"
    await _send_email(
        to,
        _Email(
            subject="Discord was connected to your NEXUS account",
            heading="Discord was connected to your account",
            paragraphs=[
                f"{account} is now linked to your NEXUS account, and gets your roles and channels in your tournaments' Discord servers.",
                "If you didn't do this, secure your account and disconnect Discord.",
            ],
            cta_label="Review security settings",
            cta_url=_cta_url("/settings/security"),
            footnote=_CONTACT_SUPPORT,
        ),
    )


async def send_discord_unlinked_notice(to: str, username: str | None) -> None:
    account = f"The Discord account {username}" if username else "Your Discord account"
    await _send_email(
        to,
        _Email(
            subject="Discord was disconnected from your NEXUS account",
            heading="Discord was disconnected from your account",
            paragraphs=[
                f"{account} is no longer linked to your NEXUS account, and loses your roles and channels in your tournaments' Discord servers.",
                "If you didn't do this, secure your account.",
            ],
            cta_label="Review security settings",
            cta_url=_cta_url("/settings/security"),
            footnote=_CONTACT_SUPPORT,
        ),
    )


async def send_identity_unlinked_notice(to: str, provider_email: str | None) -> None:
    await _send_email(
        to,
        _Email(
            subject="Google was disconnected from your NEXUS account",
            heading="Google was disconnected from your account",
            paragraphs=[
                f"{provider_email or 'Your Google account'} can no longer be used to sign in to NEXUS.",
                "If you didn't do this, secure your account.",
            ],
            cta_label="Review security settings",
            cta_url=_cta_url("/settings/security"),
            footnote=_CONTACT_SUPPORT,
        ),
    )


async def send_password_changed_notice(to: str) -> None:
    await _send_email(
        to,
        _Email(
            subject="Your NEXUS password was changed",
            heading="Your password was changed",
            paragraphs=[
                "The password on your NEXUS account was just changed.",
                _Bold("If you made this change, no action is needed."),
                "If this wasn't you, please secure your account below.",
            ],
            cta_label="Secure your account",
            cta_url=_cta_url("/forgot-password"),
            footnote=f"If you need help, {_CONTACT_SUPPORT}.",
        ),
    )


# ---------------------------------------------------------------------------
# Tournament invite
# ---------------------------------------------------------------------------


def _invite_email(tournament_name: str, join_url: str, role_labels: list[str]) -> _Email:
    roles = f" as {', '.join(role_labels)}" if role_labels else ""
    invitation = f"You've been invited to join {tournament_name} on NEXUS{roles}."
    return _Email(
        subject=f"You're invited to join {tournament_name}",
        heading=f"You're invited to join {tournament_name}",
        paragraphs=[invitation, "Use the link below to join."],
        cta_label="Join tournament",
        cta_url=join_url,
        footnote=f"If you weren't expecting this, {_CONTACT_SUPPORT} to stop receiving invites.",
    )


async def send_invite_email(
    to: str, tournament_name: str, join_url: str, role_labels: list[str]
) -> None:
    await _send_email(to, _invite_email(tournament_name, join_url, role_labels))


def _invitation_email(
    to: str, tournament_name: str, redirect: str, paragraph: str, cta_label: str, path: str
) -> _Email:
    # The link fills in their email and lands them on `redirect` afterwards. The email goes in
    # the fragment, which browsers never send to a server, to keep it out of request logs.
    query = urlencode({"redirect": redirect})
    fragment = urlencode({"linked_email": to})
    return _Email(
        subject=f"You've been invited to join {tournament_name}",
        heading=f"You've been invited to join {tournament_name}",
        paragraphs=[paragraph],
        cta_label=cta_label,
        cta_url=f"{_cta_url(path)}?{query}#{fragment}",
        footnote=f"If you weren't expecting this, {_CONTACT_SUPPORT}.",
    )


type InvitationKind = Literal["sign_up", "sign_in"]


def _invitation(to: str, tournament_name: str, redirect: str, kind: InvitationKind) -> _Email:
    if kind == "sign_up":
        return _invitation_email(
            to,
            tournament_name,
            redirect,
            "Create your NEXUS account with this email, then accept the invitation. NEXUS is a "
            "volunteer management system for Science Olympiad.",
            "Create account",
            "/sign-up",
        )
    return _invitation_email(
        to,
        tournament_name,
        redirect,
        "Sign in to NEXUS to accept the invitation.",
        "Sign in",
        "/sign-in",
    )


async def send_invitation_sign_up_email(to: str, tournament_name: str, redirect: str) -> None:
    """To someone an import or staff invited to a tournament, whose account waits for them to
    claim it. The link lands them on `redirect` after signing up."""
    await _send_email(to, _invitation(to, tournament_name, redirect, "sign_up"))


async def send_invitation_sign_in_email(to: str, tournament_name: str, redirect: str) -> None:
    """To someone with an active account whom an import or staff invited to a tournament. The
    link lands them on `redirect` after signing in."""
    await _send_email(to, _invitation(to, tournament_name, redirect, "sign_in"))


async def send_invitation_emails(
    invitations: list[tuple[str, InvitationKind]], tournament_name: str, redirect: str
) -> list[bool]:
    """Sends each (address, kind) the sign-up or sign-in invitation above, as one batch.
    Returns whether each went out."""
    return await _send_emails(
        [(to, _invitation(to, tournament_name, redirect, kind)) for to, kind in invitations]
    )


async def send_invite_emails(
    to_emails: list[str], tournament_name: str, join_url: str, role_labels: list[str]
) -> list[str]:
    """Sends one invite per address (not BCC), as one batch, and returns the addresses that
    failed."""
    email = _invite_email(tournament_name, join_url, role_labels)
    sent = await _send_emails([(to, email) for to in to_emails])
    return [to for to, ok in zip(to_emails, sent, strict=True) if not ok]
