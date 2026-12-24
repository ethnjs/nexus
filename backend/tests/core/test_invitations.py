"""When an invitation can't go out again yet (app/core/tournament/invitations.py). The route tests
deliver each email as it's queued, so an invitation still waiting to be sent is covered here."""

from app.core.tournament.invitations import recently_invited
from tests.conftest import deliver_emails, login


def test_a_queued_invitation_blocks_another_only_in_its_tournament(
    client, db, td_tournament, other_tournament, hold_emails, mock_send_email
):
    login(client, "td@test.com", "tdpass")
    hold_emails()
    mock_send_email.reset_mock()
    members_url = f"/tournaments/{td_tournament.id}/members/"
    person = {"first_name": "Pat", "email": "pat@example.com"}
    guest = client.post(members_url, json={"person": person}).json()
    url = f"{members_url}{guest['id']}/"

    results = []
    for _ in range(2):
        results.append(client.patch(url, json={"is_guest": False}).json()["invite_result"])
        client.patch(url, json={"is_guest": True})
    assert results == ["queued", "recently_invited"]

    emails = ["Pat@Example.com", "new@example.com"]
    assert recently_invited(db, td_tournament.id, emails) == {"pat@example.com"}
    assert recently_invited(db, other_tournament.id, emails) == set()

    deliver_emails(db)
    mock_send_email.assert_called_once()
    assert recently_invited(db, td_tournament.id, emails) == {"pat@example.com"}
