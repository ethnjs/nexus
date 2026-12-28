"""A tournament's email limit (app/core/tournament/email_quota.py), through the routes that send."""

from datetime import timedelta

import pytest

from app.models.models import JoinCode, OutboxEmail, TournamentMembership, utcnow
from tests.conftest import deliver_emails, grant_role, login


@pytest.fixture
def invite_url(db, td_user, td_tournament) -> str:
    code = JoinCode(tournament_id=td_tournament.id, code="QUOTA001", created_by=td_user.id)
    db.add(code)
    db.commit()
    return f"/tournaments/{td_tournament.id}/join-codes/{code.id}/emails/"


def _addresses(*names: str) -> dict:
    return {"emails": [f"{name}@example.com" for name in names]}


def _usage(client, tournament) -> dict:
    return client.get(f"/tournaments/{tournament.id}/email-usage/").json()


def _add_guest(client, tournament, name: str) -> int:
    response = client.post(
        f"/tournaments/{tournament.id}/members/",
        json={"person": {"first_name": name, "last_name": "G", "email": f"{name}@example.com"}},
    )
    return response.json()["id"]


def test_invite_emails_stop_at_the_limit_until_old_ones_age_out(
    client, td_user, td_tournament, db, invite_url
):
    td_tournament.daily_email_limit = 3
    db.commit()
    login(client, "td@test.com", "tdpass")
    assert client.post(invite_url, json=_addresses("a", "b")).status_code == 201
    refused = client.post(invite_url, json=_addresses("c", "d"))
    assert refused.status_code == 403
    assert "2 emails, but the tournament has 1 left of its 3" in refused.json()["detail"]
    # Refused whole: neither address used the one that was left.
    usage = _usage(client, td_tournament)
    assert (usage["limit"], usage["used"], usage["left"]) == (3, 2, 1)
    assert usage["next_freed_count"] == 2
    assert usage["next_freed_at"] is not None

    db.query(OutboxEmail).filter_by(tournament_id=td_tournament.id).update(
        {"created_at": utcnow() - timedelta(hours=24, minutes=1)}
    )
    db.commit()
    assert client.post(invite_url, json=_addresses("c", "d")).status_code == 201


def test_skipped_emails_and_other_tournaments_dont_count(
    client, td_user, td_tournament, other_tournament, db, invite_url
):
    td_tournament.daily_email_limit = 1
    now = utcnow()
    for tournament, status in ((td_tournament, "skipped"), (other_tournament, "sent")):
        db.add(
            OutboxEmail(
                to_email="x@example.com",
                subject="x",
                priority=1,
                unsolicited=True,
                status=status,
                next_attempt_at=now,
                expires_at=now,
                tournament_id=tournament.id,
            )
        )
    db.commit()
    login(client, "td@test.com", "tdpass")
    assert client.post(invite_url, json=_addresses("a")).status_code == 201


def test_unverified_tournament_sends_nothing(
    client, td_user, td_tournament, db, invite_url, mock_send_email
):
    td_tournament.is_verified = False
    db.commit()
    login(client, "td@test.com", "tdpass")
    mock_send_email.reset_mock()
    guest = _add_guest(client, td_tournament, "pat")
    members = f"/tournaments/{td_tournament.id}/members/"
    invites = {"membership_ids": [guest], "include": ["guest"]}
    assert client.post(invite_url, json=_addresses("a")).status_code == 403
    assert client.post(f"{members}invites/", json=invites).status_code == 403
    assert client.patch(f"{members}{guest}/", json={"is_guest": False}).status_code == 403
    assert db.get(TournamentMembership, guest).is_guest is True
    assert mock_send_email.call_count == 0
    assert _usage(client, td_tournament)["left"] == 0


def test_inviting_members_over_the_limit_changes_nobody(client, td_user, td_tournament, db):
    td_tournament.daily_email_limit = 1
    db.commit()
    login(client, "td@test.com", "tdpass")
    guests = [_add_guest(client, td_tournament, name) for name in ("pat", "sam")]
    members = f"/tournaments/{td_tournament.id}/members/"
    both = {"membership_ids": guests, "include": ["guest"]}
    assert client.post(f"{members}invites/", json=both).status_code == 403
    assert all(db.get(TournamentMembership, id_).is_guest for id_ in guests)

    assert client.patch(f"{members}{guests[0]}/", json={"is_guest": False}).status_code == 200
    assert client.patch(f"{members}{guests[1]}/", json={"is_guest": False}).status_code == 403
    db.expire_all()
    assert db.get(TournamentMembership, guests[1]).is_guest is True


def test_queued_invites_are_dropped_when_verification_is_revoked(
    client, td_user, td_tournament, db, invite_url, mock_send_email, hold_emails
):
    login(client, "td@test.com", "tdpass")
    mock_send_email.reset_mock()
    hold_emails()
    client.post(invite_url, json=_addresses("a"))
    td_tournament.is_verified = False
    db.commit()
    deliver_emails(db)
    assert mock_send_email.call_count == 0
    assert db.query(OutboxEmail).filter_by(tournament_id=td_tournament.id).one().status == "skipped"


def test_sent_invitation_counts_after_its_account_is_deleted(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    guest = _add_guest(client, td_tournament, "pat")
    url = f"/tournaments/{td_tournament.id}/members/{guest}/"
    assert client.patch(url, json={"is_guest": False}).status_code == 200
    assert _usage(client, td_tournament)["used"] == 1

    db.delete(db.get(TournamentMembership, guest).user)
    db.commit()
    assert _usage(client, td_tournament)["used"] == 1


def test_usage_needs_a_permission_that_sends_or_manages(
    client, td_user, other_user, td_tournament, db
):
    grant_role(db, td_tournament, other_user, "Volunteer")
    login(client, "other@test.com", "otherpass")
    assert client.get(f"/tournaments/{td_tournament.id}/email-usage/").status_code == 403


def test_admin_list_counts_each_tournaments_email(
    client, admin_user, td_tournament, other_tournament, db
):
    td_tournament.daily_email_limit = 800
    for status, age in [("sent", 1), ("failed", 1), ("skipped", 1), ("sent", 25)]:
        db.add(
            OutboxEmail(
                tournament_id=td_tournament.id,
                to_email="a@example.com",
                subject="Invite",
                priority=1,
                unsolicited=True,
                status=status,
                next_attempt_at=utcnow(),
                expires_at=utcnow(),
                created_at=utcnow() - timedelta(hours=age),
            )
        )
    db.commit()
    login(client, "admin@test.com", "adminpass")
    rows = {t["id"]: t for t in client.get("/admin/tournaments/").json()}
    listed = [
        (rows[t.id]["emails_used"], rows[t.id]["daily_email_limit"])
        for t in (td_tournament, other_tournament)
    ]
    assert listed == [(2, 800), (0, 500)]
