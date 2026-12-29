import asyncio
import logging
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from typing import Literal
from urllib.parse import urlencode

import boto3
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import get_settings
from app.services.markdown import markdown_to_html, markdown_to_text

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Content and rendering
#
# Each builder below describes its email as an Email, and both the HTML and the
# plain-text version are built from it, with every value escaped. Colors and
# fonts mirror frontend/app/globals.css. Styling stays inline because email
# clients strip <style> blocks unpredictably; only @font-face lives there.
# ---------------------------------------------------------------------------


class _Bold(str):
    """Template text rendered in bold. Markup is a type, not syntax inside the
    string, so a value such as a tournament name can never trigger it."""


class _Markdown(str):
    """A user's Markdown, as a paragraph of its own, shown in a box with its formatting."""


class _MarkdownBody(_Markdown):
    """Markdown that is the email's own text, so it has no box."""


# A paragraph is one string, or segments joined with spaces.
type _Paragraph = str | tuple[str, ...]


# Stored on each outbox row, so renaming one means migrating the rows.
type EmailKind = Literal[
    "sign_in_code",
    "sign_up_code",
    "google_sign_up_code",
    "step_up_code",
    "add_email_code",
    "invitation_code",
    "email_added",
    "primary_email_changed",
    "email_removed",
    "google_address_changed",
    "password_reset",
    "google_connected",
    "google_disconnected",
    "discord_connected",
    "discord_disconnected",
    "password_changed",
    "password_set",
    "tournament_request",
    "tournament_request_decision",
    "tournament_verified",
    "tournament_invite",
    "member_invitation",
    "announcement",
]

# NEXUS's own email about a tournament. It isn't about the account's security, so a complaint
# blocks it, but unlike an unsolicited email it isn't the tournament's own.
_TOURNAMENT_NOTICE_KINDS = (
    "tournament_request",
    "tournament_request_decision",
    "tournament_verified",
)


def blocked_by_complaint(kind: str | None, unsolicited: bool) -> bool:
    return unsolicited or kind in _TOURNAMENT_NOTICE_KINDS


@dataclass
class Email:
    kind: EmailKind
    subject: str
    heading: str
    paragraphs: list[_Paragraph]
    footnote: str
    cta_label: str | None = None
    cta_url: str | None = None
    code: str | None = None
    # An invite or announcement the recipient didn't ask for: a complaint blocks it, and it waits
    # behind account email.
    unsolicited: bool = False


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
    font = f"font-size:15px;line-height:1.6;font-family:{_FONT_SANS};"
    if isinstance(paragraph, _Markdown):
        note = markdown_to_html(
            paragraph, link_style=f"color:{_COLOR_TEXT_PRIMARY};text-decoration:underline;"
        )
        if isinstance(paragraph, _MarkdownBody):
            return f'<div style="margin:0 0 16px 0;{font}color:{_COLOR_TEXT_SECONDARY};text-align:left;overflow-wrap:anywhere;">{note}</div>'
        return f'<div style="margin:0 0 16px 0;padding:14px 18px;{font}color:{_COLOR_TEXT_PRIMARY};background-color:{_COLOR_BG};border:1px solid {_COLOR_BORDER};border-radius:6px;text-align:left;overflow-wrap:anywhere;">{note}</div>'
    content = " ".join(
        f"<b>{escape(segment)}</b>" if isinstance(segment, _Bold) else escape(segment)
        for segment in _segments(paragraph)
    ).replace("\n", "<br>")
    return f'<p style="margin:0 0 16px 0;{font}color:{_COLOR_TEXT_SECONDARY};text-align:center;">{content}</p>'


def _with_support_link(text: str) -> str:
    """Escapes footer text and links the support address. Only for template text."""
    link = f'<a href="mailto:{_SUPPORT_EMAIL}" style="color:{_COLOR_TEXT_SECONDARY};">{_SUPPORT_EMAIL}</a>'
    return escape(text).replace(_SUPPORT_EMAIL, link)


def _render_text(email: Email) -> str:
    return "\n\n".join(
        [
            email.heading,
            *(
                markdown_to_text(paragraph)
                if isinstance(paragraph, _Markdown)
                else " ".join(_segments(paragraph))
                for paragraph in email.paragraphs
            ),
            *([f"Your code: {email.code}"] if email.code else []),
            *([f"{email.cta_label}: {email.cta_url}"] if email.cta_url else []),
            email.footnote,
            _ORG_LINE,
        ]
    )


def _action_html(email: Email) -> str:
    """The code block for code emails, else the button and its fallback link, if it has one."""
    if email.code:
        return f"""<p style="margin:24px 0 8px 0;padding:16px 0 16px 0.3em;font-size:32px;font-weight:600;letter-spacing:0.3em;color:{_COLOR_TEXT_PRIMARY};background-color:{_COLOR_BG};border:1px solid {_COLOR_BORDER};border-radius:6px;font-family:{_FONT_SANS};text-align:center;">{escape(email.code)}</p>"""
    if email.cta_label is None or email.cta_url is None:
        return ""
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


def _render_html(email: Email) -> str:
    paragraphs = "".join(_paragraph_html(paragraph) for paragraph in email.paragraphs)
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


async def _send(to: str, subject: str, text: str, html: str) -> str | None:
    """Sends through SES, which retries throttled attempts, and returns its message id, unless
    `_logged_instead`. Only the outbox drain calls it (app/core/email_outbox.py), which paces it."""
    if _logged_instead(to, subject, text):
        return None
    settings = get_settings()
    # Bounce and complaint events reach /webhooks/ses/ only through the configuration set.
    configuration_set = (
        {"ConfigurationSetName": settings.ses_configuration_set}
        if settings.ses_configuration_set
        else {}
    )
    # The lambda builds the cached client in the thread too: creating one reads its model from disk.
    response = await asyncio.to_thread(
        lambda **kwargs: _ses_client().send_email(**kwargs),
        **configuration_set,
        ReplyToAddresses=[settings.email_reply_to],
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
    return response.get("MessageId")


def render(email: Email) -> tuple[str, str, str]:
    """The subject, plain text, and HTML of `email`."""
    return email.subject, _render_text(email), _render_html(email)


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


# ---------------------------------------------------------------------------
# Account emails
#
# Each builds an Email for `app.core.email_outbox.queue_email`.
# ---------------------------------------------------------------------------


def sign_in_code_email(code: str) -> Email:
    return Email(
        kind="sign_in_code",
        subject="Your NEXUS sign-in code",
        heading="Your sign-in code",
        paragraphs=["Enter this code to finish signing in to NEXUS."],
        code=code,
        footnote=f"This code expires in 10 minutes. If you didn't try to sign in, someone may know your password or have access to your Google account. Change your password or secure your Google account, and {_CONTACT_SUPPORT} if you have any questions.",
    )


def sign_up_code_email(code: str) -> Email:
    return Email(
        kind="sign_up_code",
        subject="Verify your email on NEXUS",
        heading="Verify your email",
        paragraphs=[
            "Thanks for signing up for NEXUS. Enter this code to confirm your email address and create your account.",
        ],
        code=code,
        footnote=f"This code expires in 10 minutes. If you didn't sign up for NEXUS, don't share this code, and {_CONTACT_SUPPORT}.",
    )


def google_sign_up_code_email(code: str) -> Email:
    return Email(
        kind="google_sign_up_code",
        subject="Your NEXUS code to continue with Google",
        heading="Continue with Google",
        paragraphs=[
            "Enter this code to finish signing in to NEXUS with Google. If this email already has a NEXUS account, your Google account will be connected to it.",
        ],
        code=code,
        footnote=f"This code expires in 10 minutes. If you didn't try to sign in with Google, don't share this code, and {_CONTACT_SUPPORT}.",
    )


def step_up_code_email(code: str) -> Email:
    return Email(
        kind="step_up_code",
        subject="Confirm it's you on NEXUS",
        heading="Confirm it's you",
        paragraphs=["Enter this code in NEXUS to continue with the change you're making."],
        code=code,
        footnote=f"This code expires in 10 minutes. If you didn't request it, someone may be signed in to your account. Choose Log out everywhere else in Settings → Security, and {_CONTACT_SUPPORT}.",
    )


def add_email_code_email(code: str) -> Email:
    return Email(
        kind="add_email_code",
        subject="Your code to verify this email on NEXUS",
        heading="Verify your email",
        paragraphs=["Enter this code in NEXUS to verify this address for your account."],
        code=code,
        footnote=f"This code expires in 10 minutes. If you didn't request it, {_CONTACT_SUPPORT}.",
    )


def invitation_code_email(code: str) -> Email:
    return Email(
        kind="invitation_code",
        subject="Confirm adding an email on NEXUS",
        heading="Confirm it's you",
        paragraphs=[
            "Enter this code in NEXUS to add the email you were invited with to your account. Anyone who can read that email will be able to sign in to your account."
        ],
        code=code,
        footnote=f"This code expires in 10 minutes. If you didn't request it, someone may be signed in to your account. Choose Log out everywhere else in Settings → Security, and {_CONTACT_SUPPORT}.",
    )


def _email_change_notice(
    kind: EmailKind, subject: str, heading: str, change: str, revert_token: str
) -> Email:
    return Email(
        kind=kind,
        subject=subject,
        heading=heading,
        paragraphs=[
            change,
            _Bold("If you made this change, no action is needed."),
            "If this wasn't you, restore your account below. That undoes this change and any made after it. You'll also set a new password, and every device will be signed out.",
        ],
        cta_label="Restore and secure account",
        cta_url=_cta_url("/revert-email-change", revert_token),
        footnote=f"This link expires in 7 days. If you need help, {_CONTACT_SUPPORT}.",
    )


def email_added_notice(added: str, revert_token: str) -> Email:
    return _email_change_notice(
        "email_added",
        "An email was added to your NEXUS account",
        "An email was added to your account",
        f"{added} was added to your NEXUS account. It can now be used to sign in and reset your password.",
        revert_token,
    )


def primary_email_changed_notice(new_primary: str, revert_token: str) -> Email:
    return _email_change_notice(
        "primary_email_changed",
        "Your primary email on NEXUS was changed",
        "Your primary email was changed",
        f"{new_primary} is now the primary email on your NEXUS account. Email from NEXUS will go there instead of here.",
        revert_token,
    )


def email_removed_notice(
    removed: str, revert_token: str, *, google_disconnected: bool = False
) -> Email:
    google = " Google was disconnected too." if google_disconnected else ""
    return _email_change_notice(
        "email_removed",
        "An email was removed from your NEXUS account",
        "An email was removed from your account",
        f"{removed} was removed from your NEXUS account. It can no longer be used to sign in.{google}",
        revert_token,
    )


def google_address_changed_notice(old: str, new: str) -> Email:
    return Email(
        kind="google_address_changed",
        subject="Your Google email changed on NEXUS",
        heading="Your Google email changed",
        paragraphs=[
            f"The Google account connected to your NEXUS account changed its email from {old} to {new}, so NEXUS now uses {new} too.",
            _Bold("If you expected this, no action is needed."),
        ],
        cta_label="Review your emails",
        cta_url=_cta_url("/settings/account"),
        footnote=f"If you didn't expect this, {_CONTACT_SUPPORT}.",
    )


def password_reset_email(token: str) -> Email:
    return Email(
        kind="password_reset",
        subject="Reset your password on NEXUS",
        heading="Reset your password",
        paragraphs=[
            "We received a request to reset the password on your NEXUS account.",
            "Choose a new password to regain access.",
        ],
        cta_label="Reset password",
        cta_url=_cta_url("/reset-password", token),
        footnote=f"This link expires in 1 hour. If you didn't request this, {_CONTACT_SUPPORT}.",
    )


def identity_linked_notice(google_email: str, revert_token: str) -> Email:
    return _email_change_notice(
        "google_connected",
        "Google was connected to your NEXUS account",
        "Google was connected to your account",
        f"The Google account {google_email} can now be used to sign in to your NEXUS account.",
        revert_token,
    )


def discord_linked_notice(username: str | None) -> Email:
    account = f"The Discord account {username}" if username else "A Discord account"
    return Email(
        kind="discord_connected",
        subject="Discord was connected to your NEXUS account",
        heading="Discord was connected to your account",
        paragraphs=[
            f"{account} is now linked to your NEXUS account, and gets your roles and channels in your tournaments' Discord servers.",
            "If you didn't do this, secure your account and disconnect Discord.",
        ],
        cta_label="Review security settings",
        cta_url=_cta_url("/settings/security"),
        footnote=_CONTACT_SUPPORT,
    )


def discord_unlinked_notice(username: str | None) -> Email:
    account = f"The Discord account {username}" if username else "Your Discord account"
    return Email(
        kind="discord_disconnected",
        subject="Discord was disconnected from your NEXUS account",
        heading="Discord was disconnected from your account",
        paragraphs=[
            f"{account} is no longer linked to your NEXUS account, and loses your roles and channels in your tournaments' Discord servers.",
            "If you didn't do this, secure your account.",
        ],
        cta_label="Review security settings",
        cta_url=_cta_url("/settings/security"),
        footnote=_CONTACT_SUPPORT,
    )


def identity_unlinked_notice(google_email: str, revert_token: str) -> Email:
    return _email_change_notice(
        "google_disconnected",
        "Google was disconnected from your NEXUS account",
        "Google was disconnected from your account",
        f"The Google account {google_email} can no longer sign in to your NEXUS account. The email itself stays on your account.",
        revert_token,
    )


def password_changed_notice() -> Email:
    return Email(
        kind="password_changed",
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
    )


def password_set_notice() -> Email:
    return Email(
        kind="password_set",
        subject="A password was added to your NEXUS account",
        heading="A password was added",
        paragraphs=[
            "Your NEXUS account now has a password, so you can sign in with it.",
            (
                _Bold("If you added it, no action is needed."),
                "You can safely ignore this email.",
            ),
            "If this wasn't you, please secure your account below.",
        ],
        cta_label="Secure your account",
        cta_url=_cta_url("/forgot-password"),
        footnote=f"If you need help, {_CONTACT_SUPPORT}.",
    )


# ---------------------------------------------------------------------------
# Tournament requests to site admins
# ---------------------------------------------------------------------------

type TournamentRequestKind = Literal["verification", "email_limit"]


def tournament_request_notice(
    tournament_name: str,
    requester: str,
    kind: TournamentRequestKind,
    note: str,
    requested_limit: int | None,
) -> Email:
    """To site admins, about a new request."""
    if kind == "verification":
        heading = f"{tournament_name} asked to be verified"
        ask = f"{requester} asked for {tournament_name} to be verified, and wrote:"
    else:
        heading = f"{tournament_name} asked to send more email"
        ask = f"{requester} asked for {tournament_name} to send up to {requested_limit:,} emails every 24 hours, and wrote:"
    return Email(
        kind="tournament_request",
        subject=heading,
        heading=heading,
        paragraphs=[ask, _Markdown(note)],
        cta_label="Review requests",
        cta_url=_cta_url("/dashboard/admin/tournaments?tab=requests"),
        footnote="You're receiving this because you're a NEXUS admin.",
    )


def tournament_request_decision(
    tournament_name: str,
    tournament_id: int,
    kind: TournamentRequestKind,
    *,
    approved_limit: int | None = None,
    decline_reason: str | None = None,
) -> Email:
    """To whoever made the request, unless it's an approved verification, which sends
    `tournament_verified` instead. Declined when there's a `decline_reason`."""
    subject_line = "verification" if kind == "verification" else "email limit"
    paragraphs: list[_Paragraph]
    if decline_reason is not None:
        heading = f"Your {subject_line} request for {tournament_name} was declined"
        paragraphs = [
            (_Bold("Reason:"),),
            _Markdown(decline_reason),
            "You can send another request from the tournament's settings.",
        ]
    else:
        heading = f"{tournament_name} can send more email"
        paragraphs = [
            f"{tournament_name} can now send up to {approved_limit:,} emails every 24 hours."
        ]
    return Email(
        kind="tournament_request_decision",
        subject=heading,
        heading=heading,
        paragraphs=paragraphs,
        cta_label="Open settings",
        cta_url=_cta_url(f"/dashboard/tournaments/{tournament_id}/settings/general"),
        footnote=f"If you have questions, {_CONTACT_SUPPORT}.",
    )


def tournament_verified(tournament_name: str, tournament_id: int) -> Email:
    """To everyone who can manage the tournament."""
    heading = f"{tournament_name} is verified"
    return Email(
        kind="tournament_verified",
        subject=heading,
        heading=heading,
        paragraphs=[f"{tournament_name} can now email invites and invite people from imports."],
        cta_label="Open settings",
        cta_url=_cta_url(f"/dashboard/tournaments/{tournament_id}/settings/general"),
        footnote=f"If you have questions, {_CONTACT_SUPPORT}.",
    )


# ---------------------------------------------------------------------------
# Tournament invites: unsolicited, so a complaint blocks them, and queued behind account email.
# ---------------------------------------------------------------------------


def invite_email(tournament_name: str, join_url: str, role_labels: list[str]) -> Email:
    roles = f" as {', '.join(role_labels)}" if role_labels else ""
    invitation = f"You've been invited to join {tournament_name} on NEXUS{roles}."
    return Email(
        kind="tournament_invite",
        subject=f"You're invited to join {tournament_name}",
        heading=f"You're invited to join {tournament_name}",
        paragraphs=[invitation, "Use the link below to join."],
        cta_label="Join tournament",
        cta_url=join_url,
        footnote=f"If you weren't expecting this, {_CONTACT_SUPPORT} to stop receiving invites.",
        unsolicited=True,
    )


type InvitationKind = Literal["sign_up", "sign_in"]


def invitation_email(
    to: str, tournament_name: str, redirect: str, kind: InvitationKind, token: str
) -> Email:
    """To someone an import or staff invited to a tournament: `sign_up` for an account waiting to
    be claimed, `sign_in` for an active one. `token` is the link's raw token; once it no longer
    works, the link still fills in their email and lands them on `redirect`."""
    if kind == "sign_up":
        paragraph = (
            "Create your NEXUS account with this email, then accept the invitation. NEXUS is a "
            "volunteer management system for Science Olympiad."
        )
        cta_label = "Create account"
    else:
        paragraph = "Sign in to NEXUS to accept the invitation."
        cta_label = "Sign in"
    # The token and email go in the fragment, which browsers never send to a server, to keep them
    # out of request logs.
    query = urlencode({"redirect": redirect})
    fragment = urlencode({"token": token, "linked_email": to})
    return Email(
        kind="member_invitation",
        subject=f"You've been invited to join {tournament_name}",
        heading=f"You've been invited to join {tournament_name}",
        paragraphs=[paragraph],
        cta_label=cta_label,
        cta_url=f"{_cta_url('/invitation')}?{query}#{fragment}",
        footnote=f"This link is only for you, so don't forward it. If you weren't expecting this, {_CONTACT_SUPPORT}.",
        unsolicited=True,
    )


# ---------------------------------------------------------------------------
# Announcements from site admins to every active user
# ---------------------------------------------------------------------------


def announcement_email(
    subject: str,
    heading: str,
    body: str,
    button_label: str | None = None,
    button_url: str | None = None,
) -> Email:
    """`body` is Markdown."""
    return Email(
        kind="announcement",
        subject=subject,
        heading=heading,
        paragraphs=[_MarkdownBody(body)],
        cta_label=button_label,
        cta_url=button_url,
        footnote=f"If you have any questions, email {_SUPPORT_EMAIL}.",
        unsolicited=True,
    )
