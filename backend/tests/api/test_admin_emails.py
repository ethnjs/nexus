"""The admin list of every email NEXUS sent (app/api/routes/admin_emails.py)."""

import json

from app.models.models import EmailSuppression, OutboxEmail
from tests.conftest import login

EMAILS = "/admin/emails/"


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
    assert (invite["join_code"], invite["join_code_label"]) == (code["code"], "Staff")
    assert (bad["status"], bad["error"]) == ("skipped", "The address had already bounced")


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
