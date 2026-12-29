"""Write every email to tmp_emails/ for previewing in a browser. Nothing is sent.

    uv run python -m scripts.render_emails

Run from backend/. See docs/email-previews.md.
"""

from html import escape
from pathlib import Path

from app.core.config import get_settings
from app.services import email_service as es

OUT = Path(__file__).resolve().parents[1] / "tmp_emails"
TO = "volunteer@example.com"
NEW = "new-address@example.com"
OLD = "current-address@example.com"
TOKEN = "placeholder-token"
NOTE = "Our official site is example.org, which lists me as the director."
CODE = "123456"
ANNOUNCEMENT = (
    "NEXUS now has Terms of Service and a Privacy Policy",
    "Review our terms",
    "NEXUS now has Terms of Service and a Privacy Policy.\n\nSign in to review and accept them. "
    "You'll need to do this before you can keep using NEXUS.",
)
TOURNAMENT = "2026 SoCal Invitational"
FORM_ID = "AbCdEfGhIjKl"

Sent = tuple[str, str, str, str]


def _render_all() -> list[Sent]:
    join_url = f"{get_settings().frontend_url.rstrip('/')}/join?code=ABC123"
    emails = [
        (TO, es.sign_in_code_email(CODE)),
        (TO, es.sign_up_code_email(CODE)),
        (TO, es.google_sign_up_code_email(CODE)),
        (TO, es.step_up_code_email(CODE)),
        (NEW, es.add_email_code_email(CODE)),
        (TO, es.invitation_code_email(CODE)),
        (OLD, es.email_added_notice(NEW, TOKEN)),
        (OLD, es.primary_email_changed_notice(NEW, TOKEN)),
        (OLD, es.email_removed_notice(NEW, TOKEN)),
        (OLD, es.email_removed_notice(NEW, TOKEN, google_disconnected=True)),
        (OLD, es.google_address_changed_notice(OLD, NEW)),
        (TO, es.password_reset_email(TOKEN)),
        (TO, es.identity_linked_notice(NEW, TOKEN)),
        (TO, es.identity_unlinked_notice(NEW, TOKEN)),
        (TO, es.discord_linked_notice("tdhandle")),
        (TO, es.discord_unlinked_notice("tdhandle")),
        (TO, es.password_changed_notice()),
        (TO, es.password_set_notice()),
        (TO, es.tournament_request_notice(TOURNAMENT, "Test TD", "verification", NOTE, None)),
        (TO, es.tournament_request_notice(TOURNAMENT, "Test TD", "email_limit", NOTE, 1000)),
        (TO, es.tournament_verified(TOURNAMENT, 1)),
        (TO, es.tournament_request_decision(TOURNAMENT, 1, "email_limit", approved_limit=1000)),
        (TO, es.tournament_request_decision(TOURNAMENT, 1, "verification", decline_reason=NOTE)),
        (TO, es.invite_email(TOURNAMENT, join_url, ["Event Supervisor"])),
        (TO, es.invitation_email(TO, TOURNAMENT, f"/forms/{FORM_ID}/view", "sign_up", TOKEN)),
        (TO, es.invitation_email(TO, TOURNAMENT, "/dashboard/tournaments/1", "sign_in", TOKEN)),
        (TO, es.announcement_email(*ANNOUNCEMENT, "Sign in to NEXUS", get_settings().frontend_url)),
        (TO, es.announcement_email(*ANNOUNCEMENT)),
    ]
    return [(to, *es.render(email)) for to, email in emails]


def _write_files(sent: list[Sent]) -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / ".gitignore").write_text("*\n", encoding="utf-8")
    sender = get_settings().email_from_address
    cards = []
    for i, (to, subject, text, body_html) in enumerate(sent, start=1):
        slug = f"{i:02d}"
        (OUT / f"{slug}.html").write_text(body_html, encoding="utf-8")
        (OUT / f"{slug}.txt").write_text(
            f"To: {to}\nSubject: {subject}\n\n{text}", encoding="utf-8"
        )
        cards.append(
            f"<section><h2>{i}. {escape(subject)}</h2>"
            f'<p class="meta">From: {escape(sender)}<br>To: {escape(to)}</p>'
            # srcdoc shares this page's origin, so onload can size the frame to fit (src can't on file://).
            f'<iframe srcdoc="{escape(body_html)}" title="{escape(subject)}" scrolling="no"'
            " onload=\"this.style.height='0';this.style.height=this.contentDocument.documentElement.scrollHeight+'px'\">"
            "</iframe>"
            f"<h3>Plain-text version</h3><pre>{escape(text)}</pre>"
            "</section>"
        )

    (OUT / "index.html").write_text(
        """<!DOCTYPE html><html><head><meta charset="utf-8"><title>NEXUS emails</title>
<style>
  body { margin: 0; background: #f7f7f5; font-family: system-ui, sans-serif; color: #0a0a0a; }
  main { max-width: 640px; margin: 0 auto; padding: 32px 16px 64px; }
  h1 { font-size: 22px; }
  section { margin: 40px 0; }
  h2 { font-size: 18px; margin-bottom: 4px; }
  h3 { font-size: 14px; margin: 16px 0 6px; }
  .meta { margin: 0 0 12px; font-size: 13px; color: #555; }
  iframe { display: block; width: 100%; height: 720px; border: 1px solid #e2e2de; border-radius: 10px; background: white; }
  pre { white-space: pre-wrap; font-size: 12px; margin: 0; padding: 12px; border: 1px solid #e2e2de; border-radius: 10px; background: white; }
  @page { margin: 0.3in; }
  @media print {
    body { background: white; }
    main { padding: 0; }
    section { margin: 0; break-inside: avoid; }
    h1 + p { margin-bottom: 8px; }
    pre { font-size: 11px; }
    section + section { break-before: page; }
  }
</style></head><body><main>
<h1>NEXUS email previews</h1>
<p>Placeholder recipient, token, and links. These were not sent.</p>
"""
        + "\n".join(cards)
        + "</main></body></html>",
        encoding="utf-8",
    )


def main() -> None:
    sent = _render_all()
    _write_files(sent)
    print(f"Wrote {len(sent)} emails to {OUT / 'index.html'}")


if __name__ == "__main__":
    main()
