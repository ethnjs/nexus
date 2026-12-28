"""Who has been invited already (app/core/tournament/invitations.py). The route tests deliver each
email as it's queued, so an invitation still waiting to be sent is covered here."""

import pytest

from app.core.tournament.invitations import already_invited
from app.models.models import AuditLogEntry, OutboxEmail
from tests.conftest import deliver_emails, login


def test_a_queued_invitation_counts_only_in_its_tournament(
    client, db, td_tournament, other_tournament, hold_emails, mock_send_email
):
    login(client, "td@test.com", "tdpass")
    hold_emails()
    mock_send_email.reset_mock()
    members_url = f"/tournaments/{td_tournament.id}/members/"
    person = {"first_name": "Pat", "email": "pat@example.com"}
    guest = client.post(members_url, json={"person": person}).json()
    client.patch(f"{members_url}{guest['id']}/", json={"is_guest": False})

    again = client.post(f"{members_url}invites/", json={"membership_ids": [guest["id"]]}).json()
    assert [r["result"] for r in again] == ["recently_invited"]
    emails = ["Pat@Example.com", "new@example.com"]
    assert already_invited(db, td_tournament.id, emails) == {"pat@example.com"}
    assert already_invited(db, other_tournament.id, emails) == set()

    deliver_emails(db)
    mock_send_email.assert_called_once()
    assert already_invited(db, td_tournament.id, emails) == {"pat@example.com"}


@pytest.mark.parametrize("change", ["made a guest", "removed", "new email"])
def test_a_queued_invitation_is_dropped_once_its_out_of_date(
    client, db, td_tournament, hold_emails, mock_send_email, change
):
    login(client, "td@test.com", "tdpass")
    hold_emails()
    mock_send_email.reset_mock()
    members_url = f"/tournaments/{td_tournament.id}/members/"
    person = {"first_name": "Pat", "email": "pat@example.com"}
    guest = client.post(members_url, json={"person": person}).json()
    url = f"{members_url}{guest['id']}/"
    client.patch(url, json={"is_guest": False})

    if change == "removed":
        client.delete(url)
    else:
        client.patch(url, json={"is_guest": True})
    if change == "new email":
        client.patch(url, json={"person": {**person, "email": "new@example.com"}})
        client.patch(url, json={"is_guest": False})
    deliver_emails(db)

    emailed = [call.args[0] for call in mock_send_email.call_args_list]
    assert emailed == (["new@example.com"] if change == "new email" else [])
    dropped = db.query(OutboxEmail).filter_by(to_email="pat@example.com").one()
    assert dropped.status == "skipped"
    entries = db.query(AuditLogEntry).filter_by(action="member_invite_sent").order_by("id")
    assert entries[0].extra_data["status"] == "failed"
