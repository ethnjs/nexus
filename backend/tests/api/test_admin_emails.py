"""The admin list of every email NEXUS sent (app/api/routes/admin_emails.py)."""

import json
from datetime import datetime, timedelta

from app.core import email_suppression
from app.models.models import EmailSuppression, OutboxEmail, UserAuditEntry, utcnow
from tests.conftest import login

EMAILS = "/admin/emails/"
BLOCKED = "/admin/emails/blocked/"
USAGE = "/admin/emails/usage/"


def _filter(**fields: list[str]) -> str:
    conditions = [
        {"field": field, "op": "any_of", "values": values} for field, values in fields.items()
    ]
    return json.dumps({"op": "and", "conditions": conditions})


def _send_invites(client, tournament, *emails: str) -> dict:
    code = client.post(f"/tournaments/{tournament.id}/join-codes/", json={"label": "Staff"}).json()
    url = f"/tournaments/{tournament.id}/join-codes/{code['id']}/emails/"
    assert client.post(url, json={"emails": list(emails)}).status_code == 201
    return code


def test_requires_admin(client, td_user):
    login(client, "td@test.com", "tdpass")
    assert client.get(EMAILS).status_code == 403
    assert client.get(BLOCKED).status_code == 403
    assert client.get(USAGE).status_code == 403
    assert client.delete(f"{BLOCKED}1/").status_code == 403


def test_lists_account_and_tournament_emails(client, db, admin_user, td_user, td_tournament):
    db.add(EmailSuppression(email="bad@example.com", reason="bounce"))
    db.commit()
    login(client, "td@test.com", "tdpass")
    code = _send_invites(client, td_tournament, "a@example.com", "bad@example.com")
    login(client, "admin@test.com", "adminpass")

    res = client.get(EMAILS)

    _, bad, invite, sign_in = res.json()["items"]
    assert (sign_in["kind"], sign_in["email"]) == ("sign_in_code", "td@test.com")
    assert sign_in["tournament_id"] is None and sign_in["sender_id"] is None
    assert (invite["kind"], invite["status"]) == ("tournament_invite", "sent")
    assert (invite["sender_id"], invite["sender_name"]) == (td_user.id, "TD User")
    assert invite["tournament_id"] == td_tournament.id
    assert (invite["from_tournament"], sign_in["from_tournament"]) == (True, False)
    assert (invite["join_code"], invite["join_code_label"]) == (code["code"], "Staff")
    assert (bad["status"], bad["error"]) == ("skipped", "The address had already bounced")


def test_usage_counts_everything_sent_in_the_last_day(
    client, db, admin_user, td_user, td_tournament, hold_emails
):
    db.add(EmailSuppression(email="skipped@example.com", reason="bounce"))
    db.commit()
    login(client, "td@test.com", "tdpass")
    _send_invites(
        client,
        td_tournament,
        "skipped@example.com",
        "failed@example.com",
        "old@example.com",
        "late@example.com",
    )
    login(client, "admin@test.com", "adminpass")
    hold_emails()
    client.post("/auth/password/reset/request/", json={"email": "admin@test.com"})
    now = utcnow()

    def change(email: str, **columns) -> None:
        db.query(OutboxEmail).filter(OutboxEmail.to_email == email).update(columns)

    change("failed@example.com", status="failed")
    change("old@example.com", finished_at=now - timedelta(hours=25))
    # Held up for two days, then sent, so it still counts.
    sent_at = now - timedelta(hours=23)
    change("late@example.com", created_at=now - timedelta(days=2), finished_at=sent_at)
    db.commit()

    usage = client.get(USAGE).json()

    # Two sign-in codes, the late invite, and the waiting reset.
    assert (usage["used"], usage["limit"]) == (4, 50_000)
    assert usage["next_freed_count"] == 1
    assert datetime.fromisoformat(usage["next_freed_at"]) == sent_at + timedelta(hours=24)


def test_never_returns_a_waiting_emails_text(client, db, admin_user, hold_emails):
    login(client, "admin@test.com", "adminpass")
    hold_emails()
    client.post("/auth/password/reset/request/", json={"email": "admin@test.com"})
    waiting = db.query(OutboxEmail).filter(OutboxEmail.status == "queued").one()
    assert waiting.body_text is not None and "token=" in waiting.body_text

    res = client.get(EMAILS)

    assert res.json()["items"][0]["status"] == "queued"
    assert "token=" not in res.text


def test_pages_searches_and_filters(client, db, admin_user, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    _send_invites(client, td_tournament, "a@example.com", "b@example.com")
    login(client, "admin@test.com", "adminpass")
    db.query(OutboxEmail).filter(OutboxEmail.to_email == "a@example.com").update(
        {"report": "bounce"}
    )
    db.commit()

    def found(**params) -> list[str]:
        res = client.get(EMAILS, params=params)
        assert res.status_code == 200, res.text
        return [row["email"] for row in res.json()["items"]]

    first = client.get(EMAILS, params={"limit": 3}).json()
    assert len(first["items"]) == 3
    rest = client.get(EMAILS, params={"limit": 3, "before_id": first["next_before_id"]}).json()
    assert [row["email"] for row in rest["items"]] == ["td@test.com"]
    assert rest["next_before_id"] is None

    invites = ["b@example.com", "a@example.com"]
    assert found(q="staff td") == invites
    assert found(filter=_filter(tournament=[str(td_tournament.id)])) == invites
    assert found(filter=_filter(person=[str(td_user.id)], status=["sent"])) == ["b@example.com"]
    # A reported email isn't also "sent".
    assert found(filter=_filter(status=["bounced"])) == ["a@example.com"]
    assert found(filter=_filter(kind=["sign_in_code"])) == ["admin@test.com", "td@test.com"]


def test_lists_and_allows_blocked_addresses(client, db, admin_user, td_user, monkeypatch):
    removed = []
    monkeypatch.setattr(email_suppression, "remove_from_ses_suppression_list", removed.append)
    db.add(EmailSuppression(email="stranger@example.com", reason="bounce", detail="NoEmail"))
    db.flush()
    db.add(EmailSuppression(email="td@test.com", reason="complaint", detail="abuse"))
    db.commit()
    login(client, "admin@test.com", "adminpass")

    first = client.get(BLOCKED, params={"limit": 1}).json()
    [td] = first["items"]
    [stranger] = client.get(BLOCKED, params={"before_id": first["next_before_id"]}).json()["items"]
    assert (td["email"], td["reason"], td["detail"]) == ("td@test.com", "complaint", "abuse")
    assert td["account"] == {"id": td_user.id, "name": "TD User"}
    assert stranger["account"] is None
    found = client.get(BLOCKED, params={"q": "td user"}).json()["items"]
    assert [row["email"] for row in found] == ["td@test.com"]

    for row in (stranger, td, td):
        assert client.delete(f"{BLOCKED}{row['id']}/").status_code == 204

    assert removed == ["stranger@example.com", "td@test.com"]
    assert db.query(EmailSuppression).count() == 0
    # Only an address on an account has a log to go in.
    [entry] = db.query(UserAuditEntry).filter(UserAuditEntry.action == "email_unblocked")
    assert (entry.user_id, entry.extra_data) == (td_user.id, {"email": "td@test.com"})
