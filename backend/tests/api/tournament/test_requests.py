"""Tests for tournament requests: /tournaments/{id}/requests/ and /admin/tournaments/requests/."""

import pytest
from sqlalchemy import null

from app.models.models import (
    AuditLogEntry,
    TournamentMembership,
    TournamentRequest,
    TournamentRole,
    TournamentTrackAssignment,
    utcnow,
)
from tests.conftest import login, new_user, sent_emails

VERIFY = {"kind": "verification", "note": "Our site is example.org"}


@pytest.fixture(autouse=True)
def _unverified(db, td_tournament, other_tournament):
    td_tournament.is_verified = other_tournament.is_verified = False
    db.commit()


def _limit(amount: int) -> dict:
    return {"kind": "email_limit", "note": "Big roster", "requested_limit": amount}


def _pending(db, tournament, user, kind="verification", limit=None) -> TournamentRequest:
    request = TournamentRequest(
        tournament_id=tournament.id,
        kind=kind,
        note="Please",
        requested_limit=limit,
        requested_by_id=user.id,
    )
    db.add(request)
    db.commit()
    return request


def _actions(db, tournament) -> list[str]:
    entries = db.query(AuditLogEntry).filter_by(tournament_id=tournament.id)
    return [entry.action for entry in entries.order_by(AuditLogEntry.id)]


def test_request_verification(client, td_user, td_tournament, admin_user, db, mock_send_email):
    login(client, "td@test.com", "tdpass")
    mock_send_email.reset_mock()
    url = f"/tournaments/{td_tournament.id}/requests/"
    response = client.post(url, json=VERIFY)
    assert response.status_code == 201
    assert response.json()["status"] == "pending"
    assert [to for to, _ in sent_emails(mock_send_email)] == ["admin@test.com"]
    assert _actions(db, td_tournament) == ["tournament_request_created"]

    assert client.post(url, json=VERIFY).status_code == 409
    sent = client.get(url).json()
    assert [(r["note"], r["requested_by_name"]) for r in sent] == [(VERIFY["note"], "TD User")]


@pytest.mark.parametrize(
    ("verified", "payload"),
    [
        (True, VERIFY),
        (False, _limit(1000)),
        (True, _limit(500)),
    ],
    ids=["already verified", "limit while unverified", "limit not above the current one"],
)
def test_request_refused(client, td_user, td_tournament, db, verified, payload):
    td_tournament.is_verified = verified
    db.commit()
    login(client, "td@test.com", "tdpass")
    response = client.post(f"/tournaments/{td_tournament.id}/requests/", json=payload)
    assert response.status_code == 400


def test_requests_are_for_the_tournaments_own_staff(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    url = f"/tournaments/{other_tournament.id}/requests/"
    assert client.get(url).status_code == 404
    assert client.post(url, json=VERIFY).status_code == 404


def test_review_routes_are_admin_only(client, td_user, td_tournament, db):
    request = _pending(db, td_tournament, td_user)
    login(client, "td@test.com", "tdpass")
    base = "/admin/tournaments"
    assert client.get(f"{base}/requests/").status_code == 403
    assert client.post(f"{base}/requests/{request.id}/approve/", json={}).status_code == 403
    assert (
        client.post(f"{base}/requests/{request.id}/decline/", json={"reason": "No"}).status_code
        == 403
    )
    assert (
        client.patch(
            f"{base}/{td_tournament.id}/email-limit/", json={"daily_email_limit": 9000}
        ).status_code
        == 403
    )


def test_approve_verification(client, admin_user, td_user, td_tournament, db, mock_send_email):
    request = _pending(db, td_tournament, td_user)
    login(client, "admin@test.com", "adminpass")
    mock_send_email.reset_mock()
    url = f"/admin/tournaments/requests/{request.id}/approve/"
    response = client.post(url, json={})
    assert response.status_code == 200
    assert response.json()["tournament"]["is_verified"] is True
    assert response.json()["reviewed_by"]["id"] == admin_user.id
    assert [to for to, _ in sent_emails(mock_send_email)] == ["td@test.com"]
    assert _actions(db, td_tournament) == ["tournament_verified"]

    assert client.post(url, json={}).status_code == 409


def test_verifying_directly_approves_the_pending_request(
    client, admin_user, td_user, td_tournament, db
):
    request = _pending(db, td_tournament, td_user)
    login(client, "admin@test.com", "adminpass")
    url = f"/admin/tournaments/{td_tournament.id}/verify/"
    client.patch(url, json={"is_verified": False})
    db.refresh(request)
    assert request.status == "pending"
    client.patch(url, json={"is_verified": True})
    db.refresh(request)
    assert request.status == "approved"


def test_verifying_emails_everyone_who_manages_the_tournament(
    client, admin_user, td_user, other_user, td_tournament, db, mock_send_email
):
    def join(user, permissions, accepted_at):
        role = TournamentRole(
            tournament_id=td_tournament.id, label=user.email, rank=10, permissions=permissions
        )
        membership = TournamentMembership(
            user_id=user.id,
            tournament_id=td_tournament.id,
            source="manual",
            accepted_at=accepted_at,
        )
        membership.track_assignments = [
            TournamentTrackAssignment(role=role, is_tournament_wide=True)
        ]
        db.add(membership)

    users = [other_user]
    for name in ("helper", "invited"):
        users.append(new_user(email=f"{name}@test.com", role="user", status="active"))
    db.add_all(users)
    db.flush()
    join(users[0], ["manage_tournament"], utcnow())
    join(users[1], ["manage_events"], utcnow())
    join(users[2], ["manage_tournament"], null())
    db.commit()
    login(client, "admin@test.com", "adminpass")
    mock_send_email.reset_mock()

    url = f"/admin/tournaments/{td_tournament.id}/verify/"
    client.patch(url, json={"is_verified": True})
    client.patch(url, json={"is_verified": True})

    assert sorted(to for to, _ in sent_emails(mock_send_email)) == ["other@test.com", "td@test.com"]
    logged = client.get("/admin/emails/").json()["items"][:2]
    assert {row["kind"] for row in logged} == {"tournament_verified"}
    assert _actions(db, td_tournament) == ["tournament_verified"]
    assert {row["tournament_id"] for row in logged} == {td_tournament.id}
    assert not any(row["from_tournament"] for row in logged)


def test_nexus_emails_reach_unverified_tournaments_and_dont_count(
    client, admin_user, td_user, td_tournament, db, mock_send_email
):
    request = _pending(db, td_tournament, td_user)
    login(client, "admin@test.com", "adminpass")
    mock_send_email.reset_mock()
    client.post(f"/admin/tournaments/requests/{request.id}/decline/", json={"reason": "No website"})

    assert [to for to, _ in sent_emails(mock_send_email)] == ["td@test.com"]
    logged = client.get("/admin/emails/").json()["items"][0]
    assert (logged["tournament_id"], logged["status"]) == (td_tournament.id, "sent")
    rows = {t["id"]: t for t in client.get("/admin/tournaments/").json()}
    assert rows[td_tournament.id]["emails_used"] == 0


def test_decline_then_ask_again(client, admin_user, td_user, td_tournament, db, mock_send_email):
    request = _pending(db, td_tournament, td_user)
    login(client, "admin@test.com", "adminpass")
    mock_send_email.reset_mock()
    response = client.post(
        f"/admin/tournaments/requests/{request.id}/decline/", json={"reason": "No website"}
    )
    assert response.status_code == 200
    assert response.json()["decline_reason"] == "No website"
    assert response.json()["tournament"]["is_verified"] is False
    assert "No website" in mock_send_email.call_args.args[2]
    assert _actions(db, td_tournament) == ["tournament_request_declined"]

    login(client, "td@test.com", "tdpass")
    assert client.post(f"/tournaments/{td_tournament.id}/requests/", json=VERIFY).status_code == 201


@pytest.mark.parametrize(("body", "approved"), [({}, 1000), ({"daily_email_limit": 750}, 750)])
def test_approve_email_limit(client, admin_user, td_user, td_tournament, db, body, approved):
    td_tournament.is_verified = True
    request = _pending(db, td_tournament, td_user, "email_limit", 1000)
    login(client, "admin@test.com", "adminpass")
    url = f"/admin/tournaments/requests/{request.id}/approve/"
    assert client.post(url, json={"daily_email_limit": 500}).status_code == 400
    response = client.post(url, json=body)
    assert response.status_code == 200
    assert response.json()["approved_limit"] == approved
    assert response.json()["tournament"]["daily_email_limit"] == approved


def test_approve_email_limit_needs_a_verified_tournament(
    client, admin_user, td_user, td_tournament, db
):
    request = _pending(db, td_tournament, td_user, "email_limit", 1000)
    login(client, "admin@test.com", "adminpass")
    response = client.post(f"/admin/tournaments/requests/{request.id}/approve/", json={})
    assert response.status_code == 400


def test_unverified_tournament_cant_have_its_own_limit(
    client, admin_user, td_user, td_tournament, db, mock_send_email
):
    td_tournament.is_verified = True
    td_tournament.daily_email_limit = 800
    request = _pending(db, td_tournament, td_user, "email_limit", 1000)
    login(client, "admin@test.com", "adminpass")
    mock_send_email.reset_mock()
    base = f"/admin/tournaments/{td_tournament.id}"
    client.patch(f"{base}/verify/", json={"is_verified": False})
    db.refresh(td_tournament)
    assert td_tournament.daily_email_limit is None

    response = client.patch(f"{base}/email-limit/", json={"daily_email_limit": 1000})
    assert response.status_code == 400
    db.refresh(request)
    assert request.status == "pending"
    assert mock_send_email.call_count == 0
    assert _actions(db, td_tournament) == ["tournament_verified", "email_limit_updated"]


def test_set_email_limit_directly(client, admin_user, td_user, td_tournament, db):
    td_tournament.is_verified = True
    request = _pending(db, td_tournament, td_user, "email_limit", 1000)
    login(client, "admin@test.com", "adminpass")
    url = f"/admin/tournaments/{td_tournament.id}/email-limit/"
    assert client.patch(url, json={"daily_email_limit": 800}).json()["daily_email_limit"] == 800
    db.refresh(request)
    assert request.status == "pending"

    client.patch(url, json={"daily_email_limit": 2000})
    db.refresh(request)
    assert (request.status, request.approved_limit) == ("approved", 2000)

    assert client.patch(url, json={"daily_email_limit": None}).json()["daily_email_limit"] == 500
    entries = db.query(AuditLogEntry).filter_by(action="email_limit_updated")
    assert [e.extra_data for e in entries.order_by(AuditLogEntry.id)] == [
        {"old": 500, "new": 800},
        {"old": 800, "new": 2000},
        {"old": 2000, "new": 500},
    ]


def test_admin_list_filters_and_hides_pending_archived(
    client, admin_user, td_user, td_tournament, other_tournament, db
):
    pending = _pending(db, td_tournament, td_user)
    declined = _pending(db, other_tournament, td_user)
    declined.status = "declined"
    db.commit()
    login(client, "admin@test.com", "adminpass")

    def listed(**params) -> list[int]:
        return [r["id"] for r in client.get("/admin/tournaments/requests/", params=params).json()]

    assert listed() == [declined.id, pending.id]
    assert listed(status="pending") == [pending.id]
    td_tournament.is_archived = other_tournament.is_archived = True
    db.commit()
    assert listed() == [declined.id]
