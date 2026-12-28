"""Tests for /tournaments/{tournament_id}/audit-log/
(app/api/routes/tournament/audit.py).

Entries are written directly via log_action rather than by driving the routes
that emit them — these tests are about the read side (gating, keyset paging,
filtering, actor/role hydration), so building the log explicitly keeps each
case's fixture data visible instead of implied by a chain of other endpoints.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.core.tournament.audit import (
    DATA_EXPORTED,
    INVITE_EMAIL_SENT,
    JOIN_CODE_CREATED,
    MEMBER_INVITE_SENT,
    ROLE_CREATED,
    ROLE_DELETED,
    ROLE_UPDATED,
    log_action,
)
from app.core.user_emails import new_user
from app.models.models import AuditLogEntry, TournamentRole
from tests.conftest import deliver_emails, grant_role, login


def _log(db, tournament_id, actor_id, action=ROLE_CREATED, **kwargs):
    entry = log_action(db, tournament_id, actor_id, action, **kwargs)
    db.commit()
    db.refresh(entry)
    return entry


def _role_id(db, tournament_id, label):
    return (
        db.query(TournamentRole)
        .filter(TournamentRole.tournament_id == tournament_id, TournamentRole.label == label)
        .one()
        .id
    )


# ---------------------------------------------------------------------------
# GET /audit-log/ — permission gating (manage_tournament)
# ---------------------------------------------------------------------------


def test_list_audit_log_td_can_access(client, td_user, td_tournament, db):
    _log(db, td_tournament.id, td_user.id)
    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/audit-log/")
    assert response.status_code == 200
    assert len(response.json()["items"]) == 1


def test_list_audit_log_admin_can_access(client, admin_user, td_tournament, db, td_user):
    _log(db, td_tournament.id, td_user.id)
    login(client, "admin@test.com", "adminpass")
    assert client.get(f"/tournaments/{td_tournament.id}/audit-log/").status_code == 200


def test_list_audit_log_volunteer_member_forbidden(client, td_user, other_tournament, db):
    """manage_members isn't enough — the log is manage_tournament only."""
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/audit-log/").status_code == 403


def test_list_audit_log_non_member_gets_404(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/audit-log/").status_code == 404


def test_list_audit_log_unauthenticated(client, td_tournament):
    assert client.get(f"/tournaments/{td_tournament.id}/audit-log/").status_code == 401


# ---------------------------------------------------------------------------
# Ordering + tournament scoping
# ---------------------------------------------------------------------------


def test_list_audit_log_newest_first(client, td_user, td_tournament, db):
    first = _log(db, td_tournament.id, td_user.id, action=ROLE_CREATED)
    second = _log(db, td_tournament.id, td_user.id, action=ROLE_UPDATED)
    third = _log(db, td_tournament.id, td_user.id, action=ROLE_DELETED)

    login(client, "td@test.com", "tdpass")
    items = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"]
    assert [i["id"] for i in items] == [third.id, second.id, first.id]


def test_list_audit_log_excludes_other_tournaments(
    client, td_user, td_tournament, other_tournament, other_user, db
):
    mine = _log(db, td_tournament.id, td_user.id)
    _log(db, other_tournament.id, other_user.id)

    login(client, "td@test.com", "tdpass")
    items = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"]
    assert [i["id"] for i in items] == [mine.id]


def test_list_audit_log_empty(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    data = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()
    assert data["items"] == []
    assert data["next_before_id"] is None


# ---------------------------------------------------------------------------
# Keyset pagination
# ---------------------------------------------------------------------------


def test_list_audit_log_limit_and_next_before_id(client, td_user, td_tournament, db):
    entries = [_log(db, td_tournament.id, td_user.id) for _ in range(5)]
    login(client, "td@test.com", "tdpass")

    data = client.get(f"/tournaments/{td_tournament.id}/audit-log/?limit=2").json()
    assert [i["id"] for i in data["items"]] == [entries[4].id, entries[3].id]
    # A full page hands back its last id as the cursor for the next fetch.
    assert data["next_before_id"] == entries[3].id


def test_list_audit_log_before_id_fetches_next_page(client, td_user, td_tournament, db):
    entries = [_log(db, td_tournament.id, td_user.id) for _ in range(5)]
    login(client, "td@test.com", "tdpass")

    page2 = client.get(
        f"/tournaments/{td_tournament.id}/audit-log/?limit=2&before_id={entries[3].id}"
    ).json()
    assert [i["id"] for i in page2["items"]] == [entries[2].id, entries[1].id]


def test_list_audit_log_paging_walks_every_entry_once(client, td_user, td_tournament, db):
    entries = [_log(db, td_tournament.id, td_user.id) for _ in range(5)]
    login(client, "td@test.com", "tdpass")

    seen, cursor = [], None
    while True:
        url = f"/tournaments/{td_tournament.id}/audit-log/?limit=2"
        if cursor is not None:
            url += f"&before_id={cursor}"
        data = client.get(url).json()
        seen.extend(i["id"] for i in data["items"])
        cursor = data["next_before_id"]
        if cursor is None:
            break

    assert seen == [e.id for e in reversed(entries)]


def test_list_audit_log_shows_an_invite_batch_once_with_every_recipient(
    client, td_user, td_tournament, db
):
    def invite(email, **extra):
        return _log(
            db,
            td_tournament.id,
            td_user.id,
            INVITE_EMAIL_SENT,
            extra_data={
                "batch": "b1",
                "recipients": [{"email": email, "status": "sent"}],
                **extra,
            },
        )

    older = _log(db, td_tournament.id, td_user.id)
    invite("a@example.com")
    invite("b@example.com", report="bounce")
    newer = _log(db, td_tournament.id, td_user.id)
    newest_invite = invite("c@example.com")
    login(client, "td@test.com", "tdpass")

    # Paged two at a time, the second page would hold only the batch's older entries.
    seen, cursor = [], None
    while True:
        url = f"/tournaments/{td_tournament.id}/audit-log/?limit=2"
        if cursor is not None:
            url += f"&before_id={cursor}"
        data = client.get(url).json()
        # "Load more" must always add something while there's more to load.
        assert data["items"] or data["next_before_id"] is None
        seen.extend(data["items"])
        cursor = data["next_before_id"]
        if cursor is None:
            break

    assert [i["id"] for i in seen] == [newest_invite.id, newer.id, older.id]
    assert [(r["email"], r.get("report")) for r in seen[0]["extra_data"]["recipients"]] == [
        ("c@example.com", None),
        ("b@example.com", "bounce"),
        ("a@example.com", None),
    ]


def test_list_audit_log_partial_page_has_no_cursor(client, td_user, td_tournament, db):
    """next_before_id is None when the page came back short of `limit` — that's
    the signal there's nothing left, so a short page must not hand back a cursor."""
    [_log(db, td_tournament.id, td_user.id) for _ in range(3)]
    login(client, "td@test.com", "tdpass")

    data = client.get(f"/tournaments/{td_tournament.id}/audit-log/?limit=10").json()
    assert len(data["items"]) == 3
    assert data["next_before_id"] is None


def test_list_audit_log_limit_out_of_bounds_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{td_tournament.id}/audit-log/?limit=0").status_code == 422
    assert client.get(f"/tournaments/{td_tournament.id}/audit-log/?limit=201").status_code == 422


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


def test_list_audit_log_filter_by_action(client, td_user, td_tournament, db):
    _log(db, td_tournament.id, td_user.id, action=ROLE_CREATED)
    target = _log(db, td_tournament.id, td_user.id, action=JOIN_CODE_CREATED)

    login(client, "td@test.com", "tdpass")
    items = client.get(
        f"/tournaments/{td_tournament.id}/audit-log/?action={JOIN_CODE_CREATED}"
    ).json()["items"]
    assert [i["id"] for i in items] == [target.id]


def test_list_audit_log_filter_by_target_type(client, td_user, td_tournament, db):
    _log(db, td_tournament.id, td_user.id, target_type="role", target_id=1)
    target = _log(db, td_tournament.id, td_user.id, target_type="join_code", target_id=1)

    login(client, "td@test.com", "tdpass")
    items = client.get(f"/tournaments/{td_tournament.id}/audit-log/?target_type=join_code").json()[
        "items"
    ]
    assert [i["id"] for i in items] == [target.id]


def test_list_audit_log_filter_by_target_id(client, td_user, td_tournament, db):
    _log(db, td_tournament.id, td_user.id, target_type="join_code", target_id=11)
    target = _log(db, td_tournament.id, td_user.id, target_type="join_code", target_id=22)

    login(client, "td@test.com", "tdpass")
    items = client.get(f"/tournaments/{td_tournament.id}/audit-log/?target_id=22").json()["items"]
    assert [i["id"] for i in items] == [target.id]


def test_list_audit_log_filter_by_actor_id(client, td_user, td_tournament, other_user, db):
    grant_role(db, td_tournament, other_user, "Volunteer")
    _log(db, td_tournament.id, td_user.id)
    target = _log(db, td_tournament.id, other_user.id)

    login(client, "td@test.com", "tdpass")
    items = client.get(
        f"/tournaments/{td_tournament.id}/audit-log/?actor_id={other_user.id}"
    ).json()["items"]
    assert [i["id"] for i in items] == [target.id]


def _filter(*conditions, op="and"):
    """The `filter` query param for (field, op, values) conditions, or groups made by this."""
    rows = [
        json.loads(c) if isinstance(c, str) else {"field": c[0], "op": c[1], "values": c[2]}
        for c in conditions
    ]
    return json.dumps({"op": op, "conditions": rows})


def test_list_audit_log_filter_group(client, td_user, td_tournament, other_user, db):
    role = _log(db, td_tournament.id, td_user.id, action=ROLE_CREATED)
    invite = _log(db, td_tournament.id, other_user.id, action=JOIN_CODE_CREATED)
    deleted = _log(db, td_tournament.id, td_user.id, action=ROLE_DELETED)
    by_nobody = _log(db, td_tournament.id, None, action=ROLE_DELETED)
    login(client, "td@test.com", "tdpass")

    def ids(filter_):
        url = f"/tournaments/{td_tournament.id}/audit-log/"
        return [i["id"] for i in client.get(url, params={"filter": filter_}).json()["items"]]

    td = [str(td_user.id)]
    assert ids(_filter(("action", "any_of", [ROLE_CREATED, JOIN_CODE_CREATED]))) == [
        invite.id,
        role.id,
    ]
    assert ids(_filter(("action", "none_of", [ROLE_DELETED]), ("person", "any_of", td))) == [
        role.id
    ]
    # An entry with no person isn't by the one named.
    assert ids(_filter(("person", "none_of", td))) == [by_nobody.id, invite.id]
    created_by_td = _filter(("action", "any_of", [ROLE_CREATED]), ("person", "any_of", td))
    assert ids(_filter(created_by_td, ("person", "any_of", [str(other_user.id)]), op="or")) == [
        invite.id,
        role.id,
    ]
    # Nothing it can apply narrows nothing.
    assert len(ids(_filter(("action", "empty", [])))) == 4
    assert deleted.id in ids(_filter())


def test_list_audit_log_filter_days_are_in_the_given_time_zone(client, td_user, td_tournament, db):
    # 11 PM on March 5 in Los Angeles, and March 6 in UTC.
    entry = _log(db, td_tournament.id, td_user.id)
    entry.created_at = datetime(2027, 3, 6, 7, tzinfo=UTC)
    db.commit()
    login(client, "td@test.com", "tdpass")

    def count(op, day, time_zone):
        params = {"filter": _filter(("date", op, [day])), "time_zone": time_zone}
        url = f"/tournaments/{td_tournament.id}/audit-log/"
        return len(client.get(url, params=params).json()["items"])

    assert count("before", "2027-03-06", "America/Los_Angeles") == 1
    assert count("before", "2027-03-06", "UTC") == 0
    assert count("after", "2027-03-05", "America/Los_Angeles") == 0
    assert count("after", "2027-03-05", "UTC") == 1


def test_list_audit_log_filter_within_last_days(client, td_user, td_tournament, db):
    recent = _log(db, td_tournament.id, td_user.id)
    old = _log(db, td_tournament.id, td_user.id)
    old.created_at = datetime.now(UTC) - timedelta(days=10)
    db.commit()
    login(client, "td@test.com", "tdpass")

    items = client.get(
        f"/tournaments/{td_tournament.id}/audit-log/",
        params={"filter": _filter(("date", "within_last", ["7"]))},
    ).json()["items"]

    assert [i["id"] for i in items] == [recent.id]


@pytest.mark.parametrize(
    "params",
    [
        {"filter": "not json"},
        {"filter": _filter(("status", "any_of", ["sent"]))},
        {"time_zone": "Nowhere/Special"},
    ],
)
def test_list_audit_log_rejects_a_malformed_filter(client, td_user, td_tournament, params):
    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/audit-log/", params=params)
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        # A name and its division are stored apart.
        ("botany b", ["event"]),
        ("ADA@", ["member"]),
        ("lovelace", ["member"]),
        ("test writer", ["member"]),
        # The role's current name, which its entry doesn't record.
        ("photographer", ["role"]),
        ("td@test.com", ["role", "member", "event"]),
        ("botany lovelace", []),
        # A LIKE wildcard is matched literally, and stored keys and codes aren't searched.
        ("%", []),
        ("division", []),
        ("season", []),
    ],
)
def test_list_audit_log_search(client, td_user, td_tournament, db, q, expected):
    role = TournamentRole(tournament_id=td_tournament.id, label="Photographer", rank=900)
    db.add(role)
    db.commit()
    entries = {
        "event": _log(
            db,
            td_tournament.id,
            td_user.id,
            action="event_created",
            extra_data={"name": "Botany", "division": "B", "source": "season"},
        ),
        "member": _log(
            db,
            td_tournament.id,
            td_user.id,
            action="member_roles_updated",
            extra_data={
                "name": "Ada Lovelace",
                "email": "ada@example.com",
                "track": None,
                "added": ["Test Writer"],
                "removed": [],
            },
        ),
        "role": _log(
            db,
            td_tournament.id,
            td_user.id,
            action=ROLE_UPDATED,
            target_type="role",
            target_id=role.id,
            extra_data={"changes": [{"field": "permissions", "added": [], "removed": []}]},
        ),
    }
    login(client, "td@test.com", "tdpass")

    items = client.get(f"/tournaments/{td_tournament.id}/audit-log/", params={"q": q}).json()[
        "items"
    ]

    assert [i["id"] for i in items] == [entries[key].id for key in expected]


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("9f3c", []),
        ("2031", []),
        ("signup", ["import"]),
        ("morning", ["shift"]),
        ("vips", ["invite"]),
        # A date someone typed as an answer is shown as they typed it.
        ("2032-05-06", ["response"]),
    ],
)
def test_list_audit_log_search_skips_ids_and_stored_dates(
    client, td_user, td_tournament, db, q, expected
):
    extras = {
        "import": {
            "form_name": "Signup",
            "response_ids": ["9f3c-a"],
            "overwritten_response_ids": ["9f3c-b"],
        },
        "invite": {
            "code": "ABC",
            "changes": {"label": {"old": None, "new": "VIPs"}},
            "expires_at": {"old": None, "new": "2031-03-06T07:00:00+00:00"},
        },
        "shift": {
            "label": "Setup",
            "changes": [
                {"field": "label", "old": "Morning", "new": "Setup"},
                {
                    "field": "start",
                    "old": "2031-03-06T07:00:00+00:00",
                    "new": "2031-03-06T08:00:00+00:00",
                },
            ],
        },
        "track": {
            "name": "Main",
            "changes": [{"field": "start_date", "old": None, "new": "2031-03-06"}],
        },
        "response": {
            "form_name": "Availability",
            "changes": [{"question": "Arrival", "old": None, "new": "2032-05-06"}],
        },
    }
    entries = {
        key: _log(db, td_tournament.id, td_user.id, extra_data=extra)
        for key, extra in extras.items()
    }
    login(client, "td@test.com", "tdpass")

    items = client.get(f"/tournaments/{td_tournament.id}/audit-log/", params={"q": q}).json()[
        "items"
    ]

    assert [i["id"] for i in items] == [entries[key].id for key in expected]


def test_list_audit_log_search_keeps_a_matching_batch_whole(client, td_user, td_tournament, db):
    invites = [
        _log(
            db,
            td_tournament.id,
            td_user.id,
            INVITE_EMAIL_SENT,
            extra_data={"batch": "b1", "recipients": [{"email": email, "status": "sent"}]},
        )
        for email in ("a@example.com", "b@example.com", "c@example.com")
    ]
    login(client, "td@test.com", "tdpass")

    [item] = client.get(f"/tournaments/{td_tournament.id}/audit-log/", params={"q": "b@"}).json()[
        "items"
    ]

    assert item["id"] == invites[1].id
    assert len(item["extra_data"]["recipients"]) == 3


def test_list_audit_log_filters_are_anded(client, td_user, td_tournament, other_user, db):
    grant_role(db, td_tournament, other_user, "Volunteer")
    # Matches action only, actor only, then both.
    _log(db, td_tournament.id, td_user.id, action=JOIN_CODE_CREATED)
    _log(db, td_tournament.id, other_user.id, action=ROLE_CREATED)
    both = _log(db, td_tournament.id, other_user.id, action=JOIN_CODE_CREATED)

    login(client, "td@test.com", "tdpass")
    items = client.get(
        f"/tournaments/{td_tournament.id}/audit-log/"
        f"?action={JOIN_CODE_CREATED}&actor_id={other_user.id}"
    ).json()["items"]
    assert [i["id"] for i in items] == [both.id]


def test_list_audit_log_filter_since_and_until(client, td_user, td_tournament, db):
    old = _log(db, td_tournament.id, td_user.id)
    recent = _log(db, td_tournament.id, td_user.id)

    # Backdate the first entry so the two straddle the cutoff.
    old.created_at = datetime.now(UTC) - timedelta(days=10)
    db.commit()
    cutoff = (datetime.now(UTC) - timedelta(days=1)).isoformat()

    # params= rather than an f-string — the tz offset's "+" would otherwise
    # decode as a space and 422 the request.
    login(client, "td@test.com", "tdpass")
    url = f"/tournaments/{td_tournament.id}/audit-log/"

    since = client.get(url, params={"since": cutoff}).json()["items"]
    assert [i["id"] for i in since] == [recent.id]

    until = client.get(url, params={"until": cutoff}).json()["items"]
    assert [i["id"] for i in until] == [old.id]


# ---------------------------------------------------------------------------
# Actor + role hydration
# ---------------------------------------------------------------------------


def test_list_audit_log_actor_resolves_to_membership(client, td_user, td_tournament, db):
    _log(db, td_tournament.id, td_user.id)
    login(client, "td@test.com", "tdpass")

    actor = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]["actor"]
    assert actor["user_id"] == td_user.id
    assert actor["membership_id"] is not None
    assert [r["label"] for r in actor["roles"]] == ["Tournament Director"]


def test_list_audit_log_actor_carries_no_contact_details(client, td_user, td_tournament, db):
    """A reference credits an action; it is not a directory entry. The whole
    roster row used to ride along here — email, phone, age flags, lunch."""
    _log(db, td_tournament.id, td_user.id)
    login(client, "td@test.com", "tdpass")

    actor = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]["actor"]
    assert set(actor) == {"user_id", "membership_id", "first_name", "last_name", "roles"}


def test_list_audit_log_actor_role_carries_no_permissions(client, td_user, td_tournament, db):
    """PersonRoleRead, not RoleRead — rank and permissions are the
    authorization model, not part of naming who acted."""
    _log(db, td_tournament.id, td_user.id)
    login(client, "td@test.com", "tdpass")

    role = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]["actor"][
        "roles"
    ][0]
    assert set(role) == {"id", "label"}


def test_list_audit_log_actor_falls_back_to_user_without_membership(
    client, td_user, td_tournament, admin_user, db
):
    """A site admin can act on a tournament without ever joining it — the log
    still has to name them, so roles come back null rather than empty."""
    _log(db, td_tournament.id, admin_user.id)
    login(client, "td@test.com", "tdpass")

    actor = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]["actor"]
    assert actor["user_id"] == admin_user.id
    assert actor["membership_id"] is None
    assert actor["roles"] is None


def test_list_audit_log_returns_actor_snapshot(client, td_user, td_tournament, db):
    _log(db, td_tournament.id, td_user.id)
    login(client, "td@test.com", "tdpass")

    entry = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]
    assert entry["actor_name"] == "TD User"
    assert entry["actor_email"] == "td@test.com"


def test_list_audit_log_keeps_snapshot_after_actor_deleted(client, td_user, td_tournament, db):
    gone = new_user(email="gone@test.com", first_name="Gone", last_name="Person")
    db.add(gone)
    db.commit()
    _log(db, td_tournament.id, gone.id)
    db.delete(gone)
    db.commit()
    login(client, "td@test.com", "tdpass")

    entry = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]
    assert entry["actor"]["user_id"] is None
    assert entry["actor_name"] == "Gone Person"
    assert entry["actor_email"] == "gone@test.com"


def test_list_audit_log_hydrates_role_target(client, td_user, td_tournament, db):
    role_id = _role_id(db, td_tournament.id, "Volunteer")
    _log(
        db, td_tournament.id, td_user.id, action=ROLE_UPDATED, target_type="role", target_id=role_id
    )

    login(client, "td@test.com", "tdpass")
    entry = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]
    assert entry["role"]["id"] == role_id
    assert entry["role"]["label"] == "Volunteer"


def test_list_audit_log_role_is_none_for_deleted_role(client, td_user, td_tournament, db):
    """role_deleted entries outlive the role they point at — the entry still
    renders, with role left null rather than 500ing on the missing row."""
    role_id = _role_id(db, td_tournament.id, "Volunteer")
    _log(
        db, td_tournament.id, td_user.id, action=ROLE_DELETED, target_type="role", target_id=role_id
    )
    db.query(TournamentRole).filter(TournamentRole.id == role_id).delete()
    db.commit()

    login(client, "td@test.com", "tdpass")
    entry = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]
    assert entry["role"] is None


def test_list_audit_log_role_is_none_for_non_role_target(client, td_user, td_tournament, db):
    """target_id is only a role id when target_type says so — a join_code with
    the same numeric id must not pick up a role."""
    role_id = _role_id(db, td_tournament.id, "Volunteer")
    _log(
        db,
        td_tournament.id,
        td_user.id,
        action=JOIN_CODE_CREATED,
        target_type="join_code",
        target_id=role_id,
    )

    login(client, "td@test.com", "tdpass")
    entry = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]
    assert entry["role"] is None


def test_list_audit_log_returns_extra_data(client, td_user, td_tournament, db):
    _log(db, td_tournament.id, td_user.id, extra_data={"old": "a", "new": "b"})
    login(client, "td@test.com", "tdpass")

    entry = client.get(f"/tournaments/{td_tournament.id}/audit-log/").json()["items"][0]
    assert entry["extra_data"] == {"old": "a", "new": "b"}


# ---------------------------------------------------------------------------
# GET /audit-log/actors/
# ---------------------------------------------------------------------------


def test_list_audit_log_actors_counts_per_actor(client, td_user, td_tournament, other_user, db):
    grant_role(db, td_tournament, other_user, "Volunteer")
    _log(db, td_tournament.id, td_user.id)
    _log(db, td_tournament.id, other_user.id)
    _log(db, td_tournament.id, other_user.id)

    login(client, "td@test.com", "tdpass")
    rows = client.get(f"/tournaments/{td_tournament.id}/audit-log/actors/").json()

    counts = {row["actor"]["user_id"]: row["count"] for row in rows}
    assert counts == {td_user.id: 1, other_user.id: 2}


def test_list_audit_log_actors_most_active_first(client, td_user, td_tournament, other_user, db):
    grant_role(db, td_tournament, other_user, "Volunteer")
    _log(db, td_tournament.id, td_user.id)
    for _ in range(3):
        _log(db, td_tournament.id, other_user.id)

    login(client, "td@test.com", "tdpass")
    rows = client.get(f"/tournaments/{td_tournament.id}/audit-log/actors/").json()
    assert [row["actor"]["user_id"] for row in rows] == [other_user.id, td_user.id]


def test_list_audit_log_actors_excludes_other_tournaments(
    client, td_user, td_tournament, other_tournament, other_user, db
):
    _log(db, td_tournament.id, td_user.id)
    _log(db, other_tournament.id, other_user.id)

    login(client, "td@test.com", "tdpass")
    rows = client.get(f"/tournaments/{td_tournament.id}/audit-log/actors/").json()
    assert [row["actor"]["user_id"] for row in rows] == [td_user.id]


def test_list_audit_log_actors_empty(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{td_tournament.id}/audit-log/actors/").json() == []


def test_list_audit_log_actors_volunteer_member_forbidden(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/audit-log/actors/").status_code == 403


def test_list_audit_log_actors_non_member_gets_404(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/audit-log/actors/").status_code == 404


# ---------------------------------------------------------------------------
# POST /audit-log/exports/ — gated on manage_members, like the roster
# ---------------------------------------------------------------------------

EXPORT_BODY = {
    "preset": "Email list",
    "output": "copy",
    "fields": ["contact"],
}


def test_log_data_export_records_entry(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    body = {
        **EXPORT_BODY,
        "preset": "TORUS",
        "track": "Day 1",
        "role": "Test Writer",
        "output": "csv",
        "columns": ["Name", "Phone"],
    }
    response = client.post(f"/tournaments/{td_tournament.id}/audit-log/exports/", json=body)
    assert response.status_code == 204

    entry = db.query(AuditLogEntry).filter(AuditLogEntry.action == DATA_EXPORTED).one()
    assert entry.tournament_id == td_tournament.id
    assert entry.actor_id == td_user.id
    assert entry.actor_email == "td@test.com"
    assert entry.extra_data == body


def test_log_data_export_leaves_out_missing_optional_fields(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/audit-log/exports/", json=EXPORT_BODY)

    entry = db.query(AuditLogEntry).filter(AuditLogEntry.action == DATA_EXPORTED).one()
    assert entry.extra_data == EXPORT_BODY


def test_log_data_export_allowed_with_manage_members(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer Coordinator")
    login(client, "td@test.com", "tdpass")
    response = client.post(
        f"/tournaments/{other_tournament.id}/audit-log/exports/", json=EXPORT_BODY
    )
    assert response.status_code == 204


def test_log_data_export_volunteer_forbidden(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    response = client.post(
        f"/tournaments/{other_tournament.id}/audit-log/exports/", json=EXPORT_BODY
    )
    assert response.status_code == 403


def test_log_data_export_rejects_unknown_output(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.post(
        f"/tournaments/{td_tournament.id}/audit-log/exports/",
        json={**EXPORT_BODY, "output": "pdf"},
    )
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# GET /audit-log/emails/ — manage_tournament
# ---------------------------------------------------------------------------


def test_list_emails_covers_every_kind_newest_first(
    client, td_user, td_tournament, other_tournament, other_user, db
):
    now = datetime.now(UTC)

    def email(minutes_ago, action, extra, tournament_id=td_tournament.id, actor=td_user):
        entry = log_action(db, tournament_id, actor.id, action, extra_data=extra)
        entry.created_at = now - timedelta(minutes=minutes_ago)

    def invitation(address, source, **extra):
        return {"email": address, "name": "Ann", "status": "sent", "source": source, **extra}

    email(1, MEMBER_INVITE_SENT, invitation("a@example.com", "import", form_name="Signup"))
    email(2, MEMBER_INVITE_SENT, invitation("b@example.com", "members", report="bounce"))
    # Logged last but sent earlier, like the entries migration 09438f58a6be added.
    email(4, MEMBER_INVITE_SENT, invitation(None, "switch", report="complaint"))
    # An entry from before the outbox, listing its whole request.
    old_recipients = [
        {"email": "c@example.com", "status": "sent"},
        {"email": "d@example.com", "status": "failed"},
    ]
    email(
        3,
        INVITE_EMAIL_SENT,
        {"join_code": "CODE0001", "label": "Vols", "recipients": old_recipients},
    )
    email(0, ROLE_CREATED, {"label": "Not an email"})
    email(
        0,
        MEMBER_INVITE_SENT,
        invitation("x@example.com", "members"),
        other_tournament.id,
        other_user,
    )
    db.commit()
    login(client, "td@test.com", "tdpass")

    rows = client.get(f"/tournaments/{td_tournament.id}/audit-log/emails/").json()["items"]

    assert [(r["email"], r["purpose"], r["status"]) for r in rows] == [
        ("a@example.com", "import", "sent"),
        ("b@example.com", "members", "bounced"),
        ("c@example.com", "join_code", "sent"),
        ("d@example.com", "join_code", "failed"),
        (None, "switch", "complained"),
    ]
    assert (rows[0]["name"], rows[0]["form_name"]) == ("Ann", "Signup")
    assert (rows[2]["join_code"], rows[2]["join_code_label"]) == ("CODE0001", "Vols")
    assert {r["sender"]["user_id"] for r in rows} == {td_user.id}


def test_list_emails_shows_queued_until_sent(client, td_user, td_tournament, db, hold_emails):
    login(client, "td@test.com", "tdpass")
    code = client.post(f"/tournaments/{td_tournament.id}/join-codes/", json={}).json()
    hold_emails()
    client.post(
        f"/tournaments/{td_tournament.id}/join-codes/{code['id']}/emails/",
        json={"emails": ["a@example.com"]},
    )
    url = f"/tournaments/{td_tournament.id}/audit-log/emails/"

    [queued] = client.get(url).json()["items"]
    assert (queued["email"], queued["status"]) == ("a@example.com", "queued")
    assert (queued["purpose"], queued["join_code"]) == ("join_code", code["code"])
    assert queued["sender"]["user_id"] == td_user.id

    deliver_emails(db)

    assert [(r["email"], r["status"]) for r in client.get(url).json()["items"]] == [
        ("a@example.com", "sent")
    ]


def _log_invitation(db, tournament, actor, address, minutes_ago, **extra):
    data = {"email": address, "name": "Ann", "status": "sent", "source": "members", **extra}
    entry = log_action(db, tournament.id, actor.id, MEMBER_INVITE_SENT, extra_data=data)
    entry.created_at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    db.flush()


def test_list_emails_paging_walks_queued_then_sent_once(
    client, td_user, td_tournament, db, hold_emails
):
    # Logged out of time order, so paging by id alone would skip or repeat some.
    for address, minutes_ago in [("s2", 2), ("s4", 4), ("s1", 1), ("s3", 3)]:
        _log_invitation(db, td_tournament, td_user, f"{address}@example.com", minutes_ago)
    db.commit()
    login(client, "td@test.com", "tdpass")
    code = client.post(f"/tournaments/{td_tournament.id}/join-codes/", json={}).json()
    hold_emails()
    client.post(
        f"/tournaments/{td_tournament.id}/join-codes/{code['id']}/emails/",
        json={"emails": ["q3@example.com", "q2@example.com", "q1@example.com"]},
    )

    pages, before = [], None
    while True:
        params = {"limit": 2, **({"before": before} if before else {})}
        page = client.get(f"/tournaments/{td_tournament.id}/audit-log/emails/", params=params)
        pages.append([r["email"].split("@")[0] for r in page.json()["items"]])
        before = page.json()["next_before"]
        if before is None:
            break

    assert pages == [["q1", "q2"], ["q3", "s1"], ["s2", "s3"], ["s4"]]


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("ANN@", ["ann@example.com"]),
        ("lovelace", ["ada@example.com"]),
        ("intake form", ["ada@example.com"]),
        ("code0001", ["old1@example.com", "old2@example.com"]),
        ("old2@", ["old1@example.com", "old2@example.com"]),
        # A LIKE wildcard is matched literally, and the stored keys aren't searched.
        ("%", []),
        ("recipients", []),
    ],
)
def test_list_emails_search(client, td_user, td_tournament, db, q, expected):
    _log_invitation(db, td_tournament, td_user, "ann@example.com", 1)
    _log_invitation(
        db,
        td_tournament,
        td_user,
        "ada@example.com",
        2,
        name="Ada Lovelace",
        form_name="Intake Form",
    )
    recipients = [{"email": f"old{n}@example.com", "status": "sent"} for n in (1, 2)]
    entry = log_action(
        db,
        td_tournament.id,
        td_user.id,
        INVITE_EMAIL_SENT,
        extra_data={"join_code": "Code0001", "label": None, "recipients": recipients},
    )
    entry.created_at = datetime.now(UTC) - timedelta(minutes=3)
    db.commit()
    login(client, "td@test.com", "tdpass")

    rows = client.get(f"/tournaments/{td_tournament.id}/audit-log/emails/", params={"q": q})

    assert [r["email"] for r in rows.json()["items"]] == expected


@pytest.mark.parametrize(
    ("conditions", "expected"),
    [
        ([("status", "any_of", ["sent"])], ["a", "c"]),
        ([("status", "any_of", ["failed"])], ["d"]),
        ([("status", "any_of", ["bounced"])], ["b"]),
        ([("status", "any_of", ["bounced", "failed"])], ["b", "d"]),
        ([("status", "none_of", ["sent"])], ["q", "b", "d"]),
        ([("status", "any_of", ["queued"])], ["q"]),
        ([("purpose", "any_of", ["members"])], ["a", "b"]),
        ([("purpose", "any_of", ["join_code"]), ("status", "any_of", ["sent"])], ["c"]),
        ([("date", "after", ["2000-01-01"])], ["q", "a", "b", "c", "d"]),
        ([("person", "any_of", ["0"])], []),
    ],
)
def test_list_emails_filter(client, td_user, td_tournament, db, hold_emails, conditions, expected):
    _log_invitation(db, td_tournament, td_user, "a@example.com", 1)
    _log_invitation(db, td_tournament, td_user, "b@example.com", 2, report="bounce")
    entry = log_action(
        db,
        td_tournament.id,
        td_user.id,
        INVITE_EMAIL_SENT,
        extra_data={
            "join_code": "CODE0001",
            "label": None,
            "recipients": [
                {"email": "c@example.com", "status": "sent"},
                {"email": "d@example.com", "status": "failed"},
            ],
        },
    )
    entry.created_at = datetime.now(UTC) - timedelta(minutes=3)
    db.commit()
    login(client, "td@test.com", "tdpass")
    code = client.post(f"/tournaments/{td_tournament.id}/join-codes/", json={}).json()
    hold_emails()
    client.post(
        f"/tournaments/{td_tournament.id}/join-codes/{code['id']}/emails/",
        json={"emails": ["q@example.com"]},
    )

    rows = client.get(
        f"/tournaments/{td_tournament.id}/audit-log/emails/",
        params={"filter": _filter(*conditions)},
    )

    assert [r["email"].split("@")[0] for r in rows.json()["items"]] == expected


def test_list_emails_needs_manage_tournament(client, td_user, other_tournament, db):
    # The default role with manage_invites but not manage_tournament.
    grant_role(db, other_tournament, td_user, "Volunteer Coordinator")
    login(client, "td@test.com", "tdpass")

    response = client.get(f"/tournaments/{other_tournament.id}/audit-log/emails/")

    assert response.status_code == 403
