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
CODE = "123456"
TOURNAMENT = "2026 SoCal Invitational"
FORM_ID = "AbCdEfGhIjKl"

Sent = tuple[str, str, str, str]


def _render_all() -> list[Sent]:
    join_url = f"{get_settings().frontend_url.rstrip('/')}/join?code=ABC123"
    emails = [
        (TO, es.sign_in_code_email(CODE)),
        (TO, es.sign_up_code_email(CODE)),
        (TO, es.step_up_code_email(CODE)),
        (NEW, es.email_change_email(TOKEN)),
        (OLD, es.email_change_requested_notice(NEW, TOKEN)),
        (TO, es.password_reset_email(TOKEN)),
        (TO, es.identity_linked_notice(NEW)),
        (TO, es.identity_unlinked_notice(NEW)),
        (TO, es.discord_linked_notice("tdhandle")),
        (TO, es.discord_unlinked_notice("tdhandle")),
        (TO, es.password_changed_notice()),
        (TO, es.invite_email(TOURNAMENT, join_url, ["Event Supervisor"])),
        (TO, es.invitation_email(TO, TOURNAMENT, f"/forms/{FORM_ID}/view", "sign_up")),
        (TO, es.invitation_email(TO, TOURNAMENT, "/dashboard/tournaments/1", "sign_in")),
    ]
    return [(to, *es.render(email)) for to, email in emails]


def _write_files(sent: list[Sent]) -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / ".gitignore").write_text("*\n", encoding="utf-8")
    cards = []
    for i, (to, subject, text, body_html) in enumerate(sent, start=1):
        slug = f"{i:02d}"
        (OUT / f"{slug}.html").write_text(body_html, encoding="utf-8")
        (OUT / f"{slug}.txt").write_text(
            f"To: {to}\nSubject: {subject}\n\n{text}", encoding="utf-8"
        )
        cards.append(
            f"<section><h2>{escape(subject)}</h2><p>To: {escape(to)}</p>"
            f'<iframe src="{slug}.html" title="{escape(subject)}"></iframe>'
            f"<details><summary>Plain text</summary><pre>{escape(text)}</pre></details>"
            "</section>"
        )

    (OUT / "index.html").write_text(
        """<!DOCTYPE html><html><head><meta charset="utf-8"><title>NEXUS emails</title>
<style>
  body { margin: 0; background: #f7f7f5; font-family: system-ui, sans-serif; color: #0a0a0a; }
  main { max-width: 640px; margin: 0 auto; padding: 32px 16px 64px; }
  h1 { font-size: 22px; }
  section { margin: 40px 0; }
  iframe { width: 100%; height: 720px; border: 1px solid #e2e2de; border-radius: 10px; background: white; }
  pre { white-space: pre-wrap; font-size: 13px; }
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
