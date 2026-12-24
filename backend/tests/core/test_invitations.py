"""Who has been invited already (app/core/tournament/invitations.py). The route tests deliver each
email as it's queued, so an invitation still waiting to be sent is covered here."""

from app.core.tournament.invitations import already_invited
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
