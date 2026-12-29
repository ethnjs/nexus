"""Announcements emailed to every active user (app/api/routes/admin_announcements.py)."""

import pytest

from app.api.routes import admin_announcements
from app.models.models import Announcement, EmailSuppression, OutboxEmail
from tests.conftest import login, sent_emails

ANNOUNCEMENTS = "/admin/announcements/"
CONTENT = {
    "subject": "New terms",
    "heading": "Review our terms",
    "body": "Read the **new** [terms](https://example.com/terms).",
    "button_label": "Sign in",
    "button_url": "https://example.com/",
}
SEND = {**CONTENT, "send_key": "3f0e5b1c-6f0b-4a56-9d0e-2b7a1c9d8e7f"}


def _announcement_rows(db) -> dict[str, str]:
    rows = db.query(OutboxEmail).filter(OutboxEmail.kind == "announcement")
    return {row.to_email: row.status for row in rows}


def test_requires_admin(client, td_user):
    login(client, "td@test.com", "tdpass")
    assert client.get(ANNOUNCEMENTS).status_code == 403
    assert client.get(f"{ANNOUNCEMENTS}audience/").status_code == 403
    assert client.post(f"{ANNOUNCEMENTS}preview/", json=CONTENT).status_code == 403
    assert client.post(f"{ANNOUNCEMENTS}test/", json=CONTENT).status_code == 403
    assert client.post(ANNOUNCEMENTS, json=SEND).status_code == 403


def test_only_sending_needs_a_recent_code(client, db, admin_user):
    login(client, "admin@test.com", "adminpass", stepped_up=False)

    res = client.post(ANNOUNCEMENTS, json=SEND)

    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "step_up_required"
    assert db.query(Announcement).count() == 0
    assert client.post(f"{ANNOUNCEMENTS}test/", json=CONTENT).status_code == 204


def test_sends_once_to_active_users_who_are_not_blocked(
    client, db, admin_user, td_user, other_user, mock_send_email
):
    blocked = other_user.email
    db.add(EmailSuppression(email=blocked, reason="complaint"))
    db.commit()
    login(client, "admin@test.com", "adminpass")
    audience = client.get(f"{ANNOUNCEMENTS}audience/").json()

    first = client.post(ANNOUNCEMENTS, json=SEND)
    again = client.post(ANNOUNCEMENTS, json=SEND)

    assert first.status_code == 201
    assert again.json() == first.json()
    assert first.json()["recipient_count"] == audience["recipient_count"] == 2
    assert first.json()["sender_id"] == admin_user.id
    assert _announcement_rows(db) == {
        "admin@test.com": "sent",
        "td@test.com": "sent",
        blocked: "skipped",
    }
    assert sent_emails(mock_send_email).count(("td@test.com", "New terms")) == 1
    listed = client.get(ANNOUNCEMENTS).json()["items"]
    assert [(item["id"], item["body"]) for item in listed] == [
        (first.json()["id"], CONTENT["body"])
    ]
    logged = client.get("/admin/emails/").json()["items"][0]
    assert (logged["kind"], logged["sender_id"]) == ("announcement", admin_user.id)
    assert logged["from_tournament"] is False
    assert logged["announcement_id"] == first.json()["id"]


@pytest.mark.parametrize("account_status", ["invited", "deactivated", "locked"])
def test_leaves_out_accounts_that_are_not_active(client, db, admin_user, td_user, account_status):
    td_user.status = account_status
    db.commit()
    login(client, "admin@test.com", "adminpass")

    assert client.post(ANNOUNCEMENTS, json=SEND).json()["recipient_count"] == 1
    assert _announcement_rows(db) == {"admin@test.com": "sent"}


def test_refuses_more_recipients_than_emails_left(client, db, admin_user, td_user, monkeypatch):
    login(client, "admin@test.com", "adminpass")
    used, _ = admin_announcements.account_usage(db)
    monkeypatch.setattr(admin_announcements, "MAX_DAILY_EMAIL_LIMIT", used + 1)

    res = client.post(ANNOUNCEMENTS, json=SEND)

    assert res.status_code == 403
    assert "This would send 2 emails, but NEXUS has 1 left" in res.json()["detail"]
    assert db.query(Announcement).count() == 0
    assert _announcement_rows(db) == {}


def test_test_email_goes_only_to_the_admin(client, db, admin_user, td_user, mock_send_email):
    login(client, "admin@test.com", "adminpass")

    assert client.post(f"{ANNOUNCEMENTS}test/", json=CONTENT).status_code == 204

    assert sent_emails(mock_send_email)[-1] == ("admin@test.com", "[Test] New terms")
    assert _announcement_rows(db) == {"admin@test.com": "sent"}
    assert db.query(Announcement).count() == 0

    db.add(EmailSuppression(email="admin@test.com", reason="complaint"))
    db.commit()
    assert client.post(f"{ANNOUNCEMENTS}test/", json=CONTENT).status_code == 409


def test_preview_formats_the_body_and_escapes_html(client, admin_user):
    login(client, "admin@test.com", "adminpass")
    body = CONTENT["body"] + " <script>x</script>"

    html = client.post(f"{ANNOUNCEMENTS}preview/", json={**CONTENT, "body": body}).json()["html"]

    assert "<b>new</b>" in html and 'href="https://example.com/terms"' in html
    assert "Sign in" in html and "<script>" not in html

    plain = {key: CONTENT[key] for key in ("subject", "heading", "body")}
    html = client.post(f"{ANNOUNCEMENTS}preview/", json=plain).json()["html"]
    assert "If the button doesn't work" not in html


@pytest.mark.parametrize(
    "change",
    [
        {"button_url": None},
        {"button_label": None},
        {"button_url": "javascript:alert(1)"},
        {"button_url": "example.com"},
        {"subject": "Two\nlines"},
        {"body": "   "},
    ],
)
def test_rejects_content_that_cannot_be_sent(client, admin_user, change):
    login(client, "admin@test.com", "adminpass")
    res = client.post(f"{ANNOUNCEMENTS}preview/", json={**CONTENT, **change})
    assert res.status_code == 422
