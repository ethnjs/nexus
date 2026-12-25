"""Tests for /tournaments/{tournament_id}/shifts endpoints (TournamentShift model)
and event/shift attach-detach."""

from datetime import UTC, date, datetime, timedelta

from app.models.models import (
    AuditLogEntry,
    Form,
    FormField,
    TournamentMembership,
    TournamentMembershipAvailability,
    TournamentRole,
    TournamentShift,
    TournamentTrackAssignment,
)
from tests.conftest import grant_role, login, primary_track_id

# td_tournament's primary track spans [today, today + 1 day] — a shift is
# bounded by its *track's* range, not the tournament's, so these are the same
# window only while the tournament has one track.
EVENT_DATE = date.today().isoformat()
BEFORE_TOURNAMENT = (date.today() - timedelta(days=1)).isoformat()
AFTER_TOURNAMENT = (date.today() + timedelta(days=3)).isoformat()


def _primary_track(client, tournament_id):
    tracks = client.get(f"/tournaments/{tournament_id}/tracks/?public=true").json()
    return next(t for t in tracks if t["is_primary"])["id"]


def _make_shift(client, tournament_id, **overrides):
    payload = {
        "track_id": _primary_track(client, tournament_id),
        "label": "Shift 1",
        "start": EVENT_DATE + "T08:00:00Z",
        "end": EVENT_DATE + "T12:00:00Z",
    }
    payload.update(overrides)
    return client.post(f"/tournaments/{tournament_id}/shifts/", json=payload)


def _make_event(client, tournament_id, **overrides):
    payload = {
        "tournament_id": tournament_id,
        "name": "Boomilever",
        "division": "C",
    }
    payload.update(overrides)
    return client.post(f"/tournaments/{tournament_id}/events/", json=payload).json()


def _set_shifts(client, tournament_id, event_id, shift_ids):
    """An event's shifts are a property of the event, set whole-set through
    the event itself — there is no attach/detach route."""
    return client.patch(
        f"/tournaments/{tournament_id}/events/{event_id}/",
        json={"shift_ids": shift_ids},
    )


# ---------------------------------------------------------------------------
# Shift CRUD
# ---------------------------------------------------------------------------


def test_create_shift(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = _make_shift(client, td_tournament.id)
    assert response.status_code == 201
    data = response.json()
    assert data["label"] == "Shift 1"
    assert data["tournament_id"] == td_tournament.id


def test_get_shift_returns_the_row_with_its_event_count(client, td_user, td_tournament):
    """The shift panel reads its own row fresh on open."""
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    event = _make_event(client, td_tournament.id)
    _set_shifts(client, td_tournament.id, event["id"], [shift["id"]])

    response = client.get(f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/")

    assert response.status_code == 200
    assert response.json()["label"] == "Shift 1"
    assert response.json()["event_count"] == 1


def test_get_unknown_shift_is_404(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{td_tournament.id}/shifts/999999/").status_code == 404


def test_create_shift_end_before_start_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = _make_shift(
        client, td_tournament.id, start=EVENT_DATE + "T12:00:00Z", end=EVENT_DATE + "T08:00:00Z"
    )
    assert response.status_code == 422


def test_create_shift_before_track_start_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = _make_shift(
        client,
        td_tournament.id,
        start=BEFORE_TOURNAMENT + "T08:00:00Z",
        end=BEFORE_TOURNAMENT + "T12:00:00Z",
    )
    assert response.status_code == 409


def test_create_shift_after_track_end_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = _make_shift(
        client,
        td_tournament.id,
        start=AFTER_TOURNAMENT + "T08:00:00Z",
        end=AFTER_TOURNAMENT + "T12:00:00Z",
    )
    assert response.status_code == 409


def test_update_shift_outside_track_bounds_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_shift(client, td_tournament.id).json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/shifts/{created['id']}/",
        json={"start": AFTER_TOURNAMENT + "T08:00:00Z", "end": AFTER_TOURNAMENT + "T12:00:00Z"},
    )
    assert response.status_code == 409


def test_list_shifts(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    _make_shift(client, td_tournament.id, label="Shift 1")
    _make_shift(
        client,
        td_tournament.id,
        label="Shift 2",
        start=EVENT_DATE + "T12:00:00Z",
        end=EVENT_DATE + "T16:00:00Z",
    )
    response = client.get(f"/tournaments/{td_tournament.id}/shifts/")
    assert response.status_code == 200
    assert len(response.json()) == 2


def test_list_shifts_readable_by_plain_member(client, td_user, other_tournament, db):
    """Membership is the whole gate: the member edit page needs the catalog to
    render its own availability, and a shift is only a label and a time range,
    which any member answering an availability question already sees."""
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/shifts/").status_code == 200


def test_list_shifts_still_requires_membership(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/shifts/").status_code == 404


def test_shift_writes_still_require_manage_events(client, td_user, other_tournament, db):
    """Relaxing the read must not relax the write."""
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    response = client.post(
        f"/tournaments/{other_tournament.id}/shifts/",
        json={
            "track_id": 1,
            "label": "Sneaky",
            "start": EVENT_DATE + "T08:00:00Z",
            "end": EVENT_DATE + "T12:00:00Z",
        },
    )
    assert response.status_code == 403


def test_list_shifts_filtered_by_track(client, db, td_user, td_tournament):
    """Availability is scoped to a track's day, so the catalog can be too."""
    login(client, "td@test.com", "tdpass")
    _make_shift(client, td_tournament.id, label="On main")
    main = _primary_track(client, td_tournament.id)

    body = client.get(f"/tournaments/{td_tournament.id}/shifts/?track_id={main}").json()
    assert [s["label"] for s in body] == ["On main"]
    assert client.get(f"/tournaments/{td_tournament.id}/shifts/?track_id={main + 999}").json() == []


def test_shift_cannot_be_placed_on_a_cosmetic_track(client, td_user, td_tournament):
    """A cosmetic track has no dates, so there is no range for the shift to
    fall inside — and nothing would ever validate it."""
    login(client, "td@test.com", "tdpass")
    track = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()
    response = _make_shift(client, td_tournament.id, track_id=track["id"])
    assert response.status_code == 409
    assert "no dates" in response.json()["detail"]


def test_shift_cannot_be_placed_on_a_tbd_track(client, td_user, td_tournament):
    """A primary track whose dates are still TBD has no range either. Reported
    separately from the cosmetic case: this one the TD fixes by setting the
    dates, rather than being a permanent property of the track."""
    login(client, "td@test.com", "tdpass")
    track = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Day 2", "is_primary": True, "division": ["B"]},
    ).json()
    response = _make_shift(client, td_tournament.id, track_id=track["id"])
    assert response.status_code == 409
    assert "no dates yet" in response.json()["detail"]


def test_shift_can_be_placed_once_a_tbd_track_is_dated(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Day 2", "is_primary": True, "division": ["B"]},
    ).json()
    day = (date.today() + timedelta(days=30)).isoformat()
    client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track['id']}/",
        json={"start_date": day, "end_date": day},
    )
    response = _make_shift(
        client,
        td_tournament.id,
        track_id=track["id"],
        start=day + "T08:00:00Z",
        end=day + "T12:00:00Z",
    )
    assert response.status_code == 201, response.text


def test_track_dates_cannot_be_cleared_while_it_holds_shifts(client, td_user, td_tournament):
    """The reverse direction. Clearing the dates would leave the shift bounded
    by nothing, and re-dating the track later re-checks nothing."""
    login(client, "td@test.com", "tdpass")
    assert _make_shift(client, td_tournament.id).status_code == 201

    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{_primary_track(client, td_tournament.id)}/",
        json={"start_date": None, "end_date": None},
    )
    assert response.status_code == 409
    assert "shift(s)" in response.json()["detail"]


def test_track_dates_can_be_cleared_once_its_shifts_are_gone(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    client.delete(f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/")

    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{_primary_track(client, td_tournament.id)}/",
        json={"start_date": None, "end_date": None},
    )
    assert response.status_code == 200, response.text
    assert response.json()["start_date"] is None


def test_track_with_shifts_cannot_be_deleted(client, td_user, td_tournament, db):
    """Shifts carry member availability — deleting a track is not a licence to
    destroy answers people gave."""
    login(client, "td@test.com", "tdpass")
    second = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={
            "name": "Day 2",
            "is_primary": True,
            "start_date": EVENT_DATE,
            "end_date": EVENT_DATE,
            "location": "Elsewhere",
            "division": ["B"],
        },
    ).json()
    _make_shift(client, td_tournament.id, track_id=second["id"])

    response = client.delete(f"/tournaments/{td_tournament.id}/tracks/{second['id']}/")
    assert response.status_code == 200
    assert response.json()["purged"] is False
    assert response.json()["blocked_by"] == ["1 shift(s)"]


def test_moving_the_last_shift_off_a_pending_track_purges_it(client, td_user, td_tournament, db):
    """Repointing the blocker - not deleting it - is what finishes the delete."""
    from app.models.models import TournamentTrack

    login(client, "td@test.com", "tdpass")
    main = _primary_track(client, td_tournament.id)
    second = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={
            "name": "Day 2",
            "is_primary": True,
            "start_date": EVENT_DATE,
            "end_date": EVENT_DATE,
            "location": "Elsewhere",
            "division": ["B"],
        },
    ).json()
    shift = _make_shift(client, td_tournament.id, track_id=second["id"]).json()

    assert (
        client.delete(f"/tournaments/{td_tournament.id}/tracks/{second['id']}/").json()["purged"]
        is False
    )

    moved = client.patch(
        f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/",
        json={"track_id": main},
    )
    assert moved.status_code == 200
    assert db.query(TournamentTrack).filter(TournamentTrack.id == second["id"]).count() == 0


def test_deleting_the_last_shift_on_a_pending_track_purges_it(client, td_user, td_tournament, db):
    from app.models.models import TournamentTrack

    login(client, "td@test.com", "tdpass")
    second = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={
            "name": "Day 2",
            "is_primary": True,
            "start_date": EVENT_DATE,
            "end_date": EVENT_DATE,
            "location": "Elsewhere",
            "division": ["B"],
        },
    ).json()
    shift = _make_shift(client, td_tournament.id, track_id=second["id"]).json()
    client.delete(f"/tournaments/{td_tournament.id}/tracks/{second['id']}/")

    assert (
        client.delete(f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/").status_code == 204
    )
    assert db.query(TournamentTrack).filter(TournamentTrack.id == second["id"]).count() == 0


def test_update_shift(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_shift(client, td_tournament.id).json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/shifts/{created['id']}/",
        json={"label": "Renamed Shift"},
    )
    assert response.status_code == 200
    assert response.json()["label"] == "Renamed Shift"


def test_update_shift_start_alone_past_stored_end_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_shift(client, td_tournament.id).json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/shifts/{created['id']}/",
        json={"start": EVENT_DATE + "T13:00:00Z"},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "End must be after the start"


def test_shift_event_count(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    assert shift["event_count"] == 0

    event1 = _make_event(client, td_tournament.id, name="Boomilever")
    event2 = _make_event(client, td_tournament.id, name="Hovercraft")
    _set_shifts(client, td_tournament.id, event1["id"], [shift["id"]])
    _set_shifts(client, td_tournament.id, event2["id"], [shift["id"]])

    listed = client.get(f"/tournaments/{td_tournament.id}/shifts/").json()
    assert next(s for s in listed if s["id"] == shift["id"])["event_count"] == 2


def test_delete_shift(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_shift(client, td_tournament.id).json()
    assert (
        client.delete(f"/tournaments/{td_tournament.id}/shifts/{created['id']}/").status_code == 204
    )


def test_delete_shift_attached_to_two_events_detaches_both(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    event1 = _make_event(client, td_tournament.id, name="Boomilever")
    event2 = _make_event(client, td_tournament.id, name="Hovercraft")

    assert _set_shifts(client, td_tournament.id, event1["id"], [shift["id"]]).status_code == 200
    assert _set_shifts(client, td_tournament.id, event2["id"], [shift["id"]]).status_code == 200

    assert (
        client.delete(f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/").status_code == 204
    )

    e1 = client.get(f"/tournaments/{td_tournament.id}/events/{event1['id']}/").json()
    e2 = client.get(f"/tournaments/{td_tournament.id}/events/{event2['id']}/").json()
    assert e1["shifts"] == []
    assert e2["shifts"] == []


def _td_membership(db, td_user, td_tournament):
    return (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == td_user.id,
            TournamentMembership.tournament_id == td_tournament.id,
        )
        .one()
    )


def _availability_form(db, td_user, td_tournament, *fields):
    """A form holding `fields`, each a (field_key, options, is_archived) triple."""
    form = Form(
        owner_type="tournament",
        tournament_id=td_tournament.id,
        name="Volunteer form",
        created_by=td_user.id,
    )
    db.add(form)
    db.flush()
    rows = [
        FormField(
            form_id=form.id,
            order=order,
            label="Availability",
            field_key=field_key,
            question_type="multi_select_checkbox",
            config={"options": options},
            is_archived=is_archived,
        )
        for order, (field_key, options, is_archived) in enumerate(fields, start=1)
    ]
    db.add_all(rows)
    db.commit()
    return rows


def _pin_staffing(db, td_tournament, user, event_id, shift):
    membership = grant_role(db, td_tournament, user, "Test Writer")
    role = (
        db.query(TournamentRole)
        .filter_by(tournament_id=td_tournament.id, label="Test Writer")
        .one()
    )
    row = TournamentTrackAssignment(
        membership_id=membership.id,
        role_id=role.id,
        tournament_event_id=event_id,
        tournament_shift_id=shift["id"],
        tournament_track_id=shift["track_id"],
    )
    db.add(row)
    db.commit()
    return row


def test_delete_shift_removes_it_from_member_availability(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    db.add(
        TournamentMembershipAvailability(
            membership_id=_td_membership(db, td_user, td_tournament).id,
            tournament_shift_id=shift["id"],
        )
    )
    db.commit()

    assert (
        client.delete(f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/").status_code == 204
    )
    remaining = db.query(TournamentMembershipAvailability).filter_by(
        tournament_shift_id=shift["id"]
    )
    assert remaining.count() == 0


def test_delete_shift_removes_it_from_every_option(client, db, td_user, td_tournament):
    """Live and archived options on live and archived fields, in both value shapes. An option
    left with no shifts stays, as a "Can't make it" choice."""
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    kept = _make_shift(
        client,
        td_tournament.id,
        label="Shift 2",
        start=EVENT_DATE + "T13:00:00Z",
        end=EVENT_DATE + "T17:00:00Z",
    ).json()
    track_id = primary_track_id(db, td_tournament.id)
    statuses = [{"id": track_id, "status": "interested"}]
    live, with_statuses, archived = _availability_form(
        db,
        td_user,
        td_tournament,
        (
            f"availability_{track_id}",
            [
                {"option_id": "opt_1", "value": [shift["id"], kept["id"]], "label": "All Day"},
                {"option_id": "opt_2", "value": [shift["id"]], "label": "Morning"},
                {"option_id": "opt_3", "value": [shift["id"]], "label": "Old", "is_archived": True},
            ],
            False,
        ),
        (
            f"availability_{track_id}_judges",
            [
                {
                    "option_id": "opt_1",
                    "value": {"shift_ids": [shift["id"]], "track_statuses": statuses},
                    "label": "Morning",
                }
            ],
            False,
        ),
        (
            f"availability_{track_id}_old",
            [{"option_id": "opt_1", "value": [shift["id"]], "label": "All Day"}],
            True,
        ),
    )

    assert (
        client.delete(f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/").status_code == 204
    )
    for field in (live, with_statuses, archived):
        db.refresh(field)
    assert [o["value"] for o in live.config["options"]] == [[kept["id"]], [], []]
    assert with_statuses.config["options"][0]["value"] == {
        "shift_ids": [],
        "track_statuses": statuses,
    }
    assert archived.config["options"][0]["value"] == []


def test_delete_shift_unpins_staffing(client, db, td_user, td_tournament, other_user):
    """The member stays on the event; only the time goes."""
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    event = _make_event(client, td_tournament.id)
    _set_shifts(client, td_tournament.id, event["id"], [shift["id"]])
    row = _pin_staffing(db, td_tournament, other_user, event["id"], shift)

    assert (
        client.delete(f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/").status_code == 204
    )
    db.refresh(row)
    assert row.tournament_shift_id is None
    assert row.tournament_event_id == event["id"]


def test_delete_shift_drops_a_pinned_row_already_held_unpinned(
    client, db, td_user, td_tournament, other_user
):
    """uq_track_assignment_event allows one unpinned row per member, role, event and track."""
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    event = _make_event(client, td_tournament.id)
    _set_shifts(client, td_tournament.id, event["id"], [shift["id"]])
    pinned = _pin_staffing(db, td_tournament, other_user, event["id"], shift)
    db.add(
        TournamentTrackAssignment(
            membership_id=pinned.membership_id,
            role_id=pinned.role_id,
            tournament_event_id=event["id"],
            tournament_shift_id=None,
            tournament_track_id=shift["track_id"],
        )
    )
    db.commit()

    assert (
        client.delete(f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/").status_code == 204
    )
    rows = (
        db.query(TournamentTrackAssignment)
        .filter_by(membership_id=pinned.membership_id, tournament_event_id=event["id"])
        .all()
    )
    assert [r.tournament_shift_id for r in rows] == [None]


def test_shift_delete_impact(client, db, td_user, td_tournament, other_user):
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    untouched = _make_shift(
        client,
        td_tournament.id,
        label="Shift 2",
        start=EVENT_DATE + "T13:00:00Z",
        end=EVENT_DATE + "T17:00:00Z",
    ).json()
    db.add(
        TournamentMembershipAvailability(
            membership_id=_td_membership(db, td_user, td_tournament).id,
            tournament_shift_id=shift["id"],
        )
    )
    track_id = primary_track_id(db, td_tournament.id)
    _availability_form(
        db,
        td_user,
        td_tournament,
        (
            f"availability_{track_id}",
            [
                {"option_id": "opt_1", "value": [shift["id"]], "label": "Morning"},
                {"option_id": "opt_2", "value": [shift["id"]], "label": "Old", "is_archived": True},
            ],
            False,
        ),
    )
    event = _make_event(client, td_tournament.id)
    _set_shifts(client, td_tournament.id, event["id"], [shift["id"]])
    _pin_staffing(db, td_tournament, other_user, event["id"], shift)

    response = client.get(
        f"/tournaments/{td_tournament.id}/shifts/delete-impact/",
        params={"ids": [shift["id"], untouched["id"]]},
    )
    assert response.status_code == 200
    assert response.json() == [
        {
            "shift_id": shift["id"],
            "availability_count": 1,
            "option_count": 2,
            "assignment_count": 1,
        },
        {
            "shift_id": untouched["id"],
            "availability_count": 0,
            "option_count": 0,
            "assignment_count": 0,
        },
    ]


def test_shift_write_routes_require_manage_events(client, td_user, other_tournament, db):
    """The read is membership-gated (see above); every write still isn't."""
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    base = f"/tournaments/{other_tournament.id}/shifts/"
    assert (
        client.post(
            base,
            json={
                "track_id": 1,
                "label": "Nope",
                "start": EVENT_DATE + "T08:00:00Z",
                "end": EVENT_DATE + "T12:00:00Z",
            },
        ).status_code
        == 403
    )
    assert client.patch(f"{base}1/", json={"label": "Nope"}).status_code == 403
    assert client.delete(f"{base}1/").status_code == 403
    assert client.get(f"{base}delete-impact/", params={"ids": [1]}).status_code == 403


# ---------------------------------------------------------------------------
# An event's shift set
#
# Set through the event, not through attach/detach routes — see
# events.py's _apply_shifts_and_tracks.
# ---------------------------------------------------------------------------


def test_set_event_shifts(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id)
    shift = _make_shift(client, td_tournament.id).json()

    response = _set_shifts(client, td_tournament.id, event["id"], [shift["id"]])
    assert response.status_code == 200
    assert len(response.json()["shifts"]) == 1


def test_setting_shifts_links_the_event_to_their_tracks(client, td_user, td_tournament):
    """An event scheduled on Day 1 plainly runs on Day 1 — the TD shouldn't
    have to say so twice."""
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id)
    shift = _make_shift(client, td_tournament.id).json()

    body = _set_shifts(client, td_tournament.id, event["id"], [shift["id"]]).json()
    assert [t["id"] for t in body["tracks"]] == [shift["track_id"]]


def test_clearing_shifts_keeps_the_track_link(client, td_user, td_tournament):
    """A TD reshuffling a schedule shouldn't silently lose track membership —
    and an event can belong to a track it has no shifts on at all."""
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id)
    shift = _make_shift(client, td_tournament.id).json()
    _set_shifts(client, td_tournament.id, event["id"], [shift["id"]])

    body = _set_shifts(client, td_tournament.id, event["id"], []).json()
    assert body["shifts"] == []
    assert [t["id"] for t in body["tracks"]] == [shift["track_id"]]


def test_event_schedule_comes_from_its_shifts(client, td_user, td_tournament):
    """An event has no dates of its own — reading its schedule means reading
    the shifts attached to it."""
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id)
    shift = _make_shift(client, td_tournament.id).json()

    assert _set_shifts(client, td_tournament.id, event["id"], []).json()["shifts"] == []
    body = _set_shifts(client, td_tournament.id, event["id"], [shift["id"]]).json()
    assert [s["start"][:10] for s in body["shifts"]] == [EVENT_DATE]


def test_event_on_a_cosmetic_track_has_no_shifts(client, td_user, td_tournament):
    """Test Writing has no schedule, so an event on it has none either — which
    is exactly why the track link can't be derived from shifts."""
    login(client, "td@test.com", "tdpass")
    track = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()
    event = _make_event(client, td_tournament.id, track_details=[{"track_id": track["id"]}])

    assert [t["id"] for t in event["tracks"]] == [track["id"]]
    assert event["shifts"] == []


def test_overlapping_shifts_on_one_event_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id)
    early = _make_shift(
        client,
        td_tournament.id,
        label="Early",
        start=EVENT_DATE + "T08:00:00Z",
        end=EVENT_DATE + "T12:00:00Z",
    ).json()
    late = _make_shift(
        client,
        td_tournament.id,
        label="Late",
        start=EVENT_DATE + "T11:00:00Z",
        end=EVENT_DATE + "T15:00:00Z",
    ).json()

    response = _set_shifts(client, td_tournament.id, event["id"], [early["id"], late["id"]])
    assert response.status_code == 409


def test_adjacent_shifts_on_one_event_allowed(client, td_user, td_tournament):
    """end == start is adjacency, not overlap."""
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id)
    first = _make_shift(
        client,
        td_tournament.id,
        label="Morning",
        start=EVENT_DATE + "T08:00:00Z",
        end=EVENT_DATE + "T12:00:00Z",
    ).json()
    second = _make_shift(
        client,
        td_tournament.id,
        label="Afternoon",
        start=EVENT_DATE + "T12:00:00Z",
        end=EVENT_DATE + "T16:00:00Z",
    ).json()

    response = _set_shifts(client, td_tournament.id, event["id"], [first["id"], second["id"]])
    assert response.status_code == 200
    assert len(response.json()["shifts"]) == 2


def _event_with_morning_and_afternoon(client, tournament_id):
    event = _make_event(client, tournament_id)
    morning = _make_shift(
        client,
        tournament_id,
        label="Morning",
        start=EVENT_DATE + "T08:00:00Z",
        end=EVENT_DATE + "T12:00:00Z",
    ).json()
    afternoon = _make_shift(
        client,
        tournament_id,
        label="Afternoon",
        start=EVENT_DATE + "T13:00:00Z",
        end=EVENT_DATE + "T16:00:00Z",
    ).json()
    response = _set_shifts(client, tournament_id, event["id"], [morning["id"], afternoon["id"]])
    assert response.status_code == 200
    return event, morning, afternoon


def test_editing_a_shift_into_an_overlap_on_its_event_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    _, _, afternoon = _event_with_morning_and_afternoon(client, td_tournament.id)

    response = client.patch(
        f"/tournaments/{td_tournament.id}/shifts/{afternoon['id']}/",
        json={"start": EVENT_DATE + "T11:00:00Z"},
    )

    assert response.status_code == 409
    assert "Boomilever" in response.json()["detail"]


def test_editing_a_shift_to_touch_its_neighbour_allowed(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    _, _, afternoon = _event_with_morning_and_afternoon(client, td_tournament.id)

    response = client.patch(
        f"/tournaments/{td_tournament.id}/shifts/{afternoon['id']}/",
        json={"start": EVENT_DATE + "T12:00:00Z"},
    )

    assert response.status_code == 200, response.text


def test_same_shift_on_multiple_events(client, td_user, td_tournament):
    """Reuse case — a shift isn't scoped to a single event."""
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    one = _make_event(client, td_tournament.id, name="Boomilever")
    two = _make_event(client, td_tournament.id, name="Hovercraft")

    assert _set_shifts(client, td_tournament.id, one["id"], [shift["id"]]).status_code == 200
    assert _set_shifts(client, td_tournament.id, two["id"], [shift["id"]]).status_code == 200


def test_unknown_shift_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id)
    assert _set_shifts(client, td_tournament.id, event["id"], [9999]).status_code == 422


def test_shifts_from_another_tournament_rejected(
    client, td_user, td_tournament, other_tournament, db
):
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id)
    foreign = TournamentShift(
        tournament_id=other_tournament.id,
        track_id=primary_track_id(db, other_tournament.id),
        label="Elsewhere",
        start=datetime.now(UTC),
        end=datetime.now(UTC) + timedelta(hours=2),
    )
    db.add(foreign)
    db.commit()

    assert _set_shifts(client, td_tournament.id, event["id"], [foreign.id]).status_code == 422


def test_track_with_events_cannot_be_deleted(client, td_user, td_tournament):
    """The bridge is a TD-authored reference, same class as shifts."""
    login(client, "td@test.com", "tdpass")
    track = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()
    _make_event(client, td_tournament.id, track_details=[{"track_id": track["id"]}])

    response = client.delete(f"/tournaments/{td_tournament.id}/tracks/{track['id']}/")
    assert response.json()["purged"] is False
    assert response.json()["blocked_by"] == ["1 event(s)"]


def test_shift_changes_are_logged(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    url = f"/tournaments/{td_tournament.id}/shifts/{shift['id']}/"
    # Unchanged, though the end is written in another offset.
    client.patch(url, json={"label": "Shift 1", "end": EVENT_DATE + "T05:00:00-07:00"})
    client.patch(url, json={"label": "Morning", "end": EVENT_DATE + "T13:00:00Z"})
    client.delete(url)

    entries = db.query(AuditLogEntry).order_by(AuditLogEntry.id).all()
    start, end = f"{EVENT_DATE}T08:00:00+00:00", f"{EVENT_DATE}T12:00:00+00:00"
    later = f"{EVENT_DATE}T13:00:00+00:00"
    assert [(e.action, e.target_id, e.extra_data) for e in entries] == [
        (
            "shift_created",
            shift["id"],
            {"label": "Shift 1", "track": "Main", "start": start, "end": end},
        ),
        (
            "shift_updated",
            shift["id"],
            {
                "label": "Morning",
                "track": "Main",
                "changes": [
                    {"field": "label", "old": "Shift 1", "new": "Morning"},
                    {"field": "end", "old": end, "new": later},
                ],
            },
        ),
        (
            "shift_deleted",
            shift["id"],
            {"label": "Morning", "track": "Main", "start": start, "end": later},
        ),
    ]
