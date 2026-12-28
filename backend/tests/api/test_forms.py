"""Route tests for /forms/ (app/api/routes/forms.py). Model CRUD, field
helpers, slugify/uniqueness, and the access-control dependency functions are
covered directly in tests/core/test_forms.py — this file exercises the HTTP
layer on top."""

from datetime import UTC, datetime, timedelta
from functools import partial

import pytest
from sqlalchemy.orm.attributes import flag_modified

from app.core.tournament.permissions import MANAGE_EVENTS
from app.models.models import (
    AuditLogEntry,
    ChapterMembership,
    Form,
    FormAnswer,
    FormField,
    FormResponse,
    TournamentEvent,
    TournamentForm,
    TournamentMembership,
    TournamentMembershipAvailability,
    TournamentMembershipEventPreference,
    TournamentMembershipLunch,
    TournamentMembershipTrackStatus,
    TournamentRole,
    TournamentShift,
    TournamentTrack,
    utcnow,
)
from tests.api.chapter._helpers import make_chapter, make_university, make_user
from tests.conftest import form_response, grant_role, login, primary_track_id

# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _second_track(db, tournament, name="Day 2"):
    """A second primary track, for the tests that prove one availability
    question can't disturb another's shifts. That used to be two days on one
    tournament; track is the scope now."""
    from datetime import date as _date
    from datetime import timedelta as _timedelta

    from app.models.models import TournamentTrack

    track = TournamentTrack(
        tournament_id=tournament.id,
        name=name,
        is_primary=True,
        start_date=_date.today(),
        end_date=_date.today() + _timedelta(days=1),
        location="Elsewhere",
        division=["B"],
    )
    db.add(track)
    db.flush()
    return track


def _make_form(db, user, tournament, **overrides):
    defaults = dict(
        owner_type="tournament",
        tournament_id=tournament.id,
        chapter_id=None,
        name="Test form",
        created_by=user.id,
    )
    defaults.update(overrides)
    form = Form(**defaults)
    db.add(form)
    db.flush()
    return form


def _role(db, tournament, label):
    return (
        db.query(TournamentRole)
        .filter(TournamentRole.tournament_id == tournament.id, TournamentRole.label == label)
        .one()
    )


def _make_chapter_form(db, user, chapter, **overrides):
    defaults = dict(
        owner_type="chapter",
        chapter_id=chapter.id,
        tournament_id=None,
        name="Test chapter form",
        created_by=user.id,
    )
    defaults.update(overrides)
    form = Form(**defaults)
    db.add(form)
    db.flush()
    return form


def _make_field(
    db,
    form,
    *,
    order=1,
    field_key="favorite_color",
    question_type="single_select_dropdown",
    **overrides,
):
    defaults = dict(
        form_id=form.id,
        order=order,
        label="Favorite color",
        description="Pick a color",
        question_type=question_type,
        field_key=field_key,
        config={
            "required": False,
            "options": [
                {"option_id": "opt_1", "value": "opt_1", "label": "Red"},
                {"option_id": "opt_2", "value": "opt_2", "label": "Blue"},
            ],
        },
        is_archived=False,
    )
    defaults.update(overrides)
    field = FormField(**defaults)
    db.add(field)
    db.flush()
    return field


@pytest.fixture(name="chapter")
def chapter_fixture(db):
    university = make_university(db)
    return make_chapter(db, university.id)


def _chapter_lead(db, chapter, email="chapterlead@test.com", password="LeadPass123!"):
    user = make_user(db, email, password=password)
    db.add(ChapterMembership(chapter_id=chapter.id, user_id=user.id, role="lead"))
    db.commit()
    return user


def _make_event(db, tournament, name="Anatomy", division="B"):
    event = TournamentEvent(tournament_id=tournament.id, name=name, division=division)
    db.add(event)
    db.flush()
    return event


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/forms/ and POST /chapters/{chapter_id}/forms/
# ---------------------------------------------------------------------------


class TestCreateForm:
    def test_td_can_create_tournament_form(self, client, td_user, td_tournament):
        login(client, "td@test.com", "tdpass")
        res = client.post(
            f"/tournaments/{td_tournament.id}/forms/",
            json={
                "name": "Interest form",
                "owner_type": "tournament",
                "tournament_id": td_tournament.id,
            },
        )
        assert res.status_code == 201
        data = res.json()
        assert data["owner_type"] == "tournament"
        assert data["tournament_id"] == td_tournament.id
        assert data["status"] == "draft"

    def test_non_member_forbidden_via_404(self, client, other_user, td_tournament):
        login(client, "other@test.com", "otherpass")
        res = client.post(
            f"/tournaments/{td_tournament.id}/forms/",
            json={
                "name": "Interest form",
                "owner_type": "tournament",
                "tournament_id": td_tournament.id,
            },
        )
        assert res.status_code == 404

    def test_member_without_manage_forms_forbidden(self, client, db, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Runner")
        login(client, "other@test.com", "otherpass")
        res = client.post(
            f"/tournaments/{td_tournament.id}/forms/",
            json={
                "name": "Interest form",
                "owner_type": "tournament",
                "tournament_id": td_tournament.id,
            },
        )
        assert res.status_code == 403

    def test_owner_type_mismatch_rejected(self, client, td_user, td_tournament):
        login(client, "td@test.com", "tdpass")
        res = client.post(
            f"/tournaments/{td_tournament.id}/forms/",
            json={"name": "Bad", "owner_type": "chapter", "chapter_id": 1},
        )
        assert res.status_code == 422

    def test_chapter_lead_can_create_chapter_form(self, client, db, chapter):
        _chapter_lead(db, chapter)
        login(client, "chapterlead@test.com", "LeadPass123!")
        res = client.post(
            f"/chapters/{chapter.id}/forms/",
            json={"name": "Alumni form", "owner_type": "chapter", "chapter_id": chapter.id},
        )
        assert res.status_code == 201
        assert res.json()["owner_type"] == "chapter"
        assert res.json()["chapter_id"] == chapter.id

    def test_chapter_plain_member_forbidden(self, client, db, chapter):
        member = make_user(db, "plainmember@test.com", password="MemberPass123!")
        db.add(ChapterMembership(chapter_id=chapter.id, user_id=member.id, role="member"))
        db.commit()
        login(client, "plainmember@test.com", "MemberPass123!")
        res = client.post(
            f"/chapters/{chapter.id}/forms/",
            json={"name": "Alumni form", "owner_type": "chapter", "chapter_id": chapter.id},
        )
        assert res.status_code == 403

    def test_unauthenticated_forbidden(self, client, td_tournament):
        res = client.post(
            f"/tournaments/{td_tournament.id}/forms/",
            json={
                "name": "Interest form",
                "owner_type": "tournament",
                "tournament_id": td_tournament.id,
            },
        )
        assert res.status_code == 401


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/forms/ and GET /chapters/{chapter_id}/forms/
# ---------------------------------------------------------------------------


class TestListForms:
    def test_manager_lists_tournament_forms(self, client, db, td_user, td_tournament):
        _make_form(db, td_user, td_tournament, name="First")
        _make_form(db, td_user, td_tournament, name="Second")
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get(f"/tournaments/{td_tournament.id}/forms/")
        assert res.status_code == 200
        names = {f["name"] for f in res.json()}
        assert names == {"First", "Second"}

    def test_list_excludes_other_tournaments_and_chapter_forms(
        self, client, db, td_user, td_tournament, chapter
    ):
        _make_form(db, td_user, td_tournament, name="Mine")
        _make_chapter_form(db, td_user, chapter, name="Not mine")
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get(f"/tournaments/{td_tournament.id}/forms/")
        assert res.status_code == 200
        names = [f["name"] for f in res.json()]
        assert names == ["Mine"]

    def test_member_without_manage_forms_forbidden(self, client, db, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Runner")
        login(client, "other@test.com", "otherpass")
        res = client.get(f"/tournaments/{td_tournament.id}/forms/")
        assert res.status_code == 403

    def test_chapter_lead_lists_chapter_forms(self, client, db, chapter, td_user):
        lead = _chapter_lead(db, chapter)
        _make_chapter_form(db, lead, chapter, name="Alumni interest")
        db.commit()
        login(client, "chapterlead@test.com", "LeadPass123!")
        res = client.get(f"/chapters/{chapter.id}/forms/")
        assert res.status_code == 200
        assert [f["name"] for f in res.json()] == ["Alumni interest"]

    def test_chapter_plain_member_forbidden(self, client, db, chapter):
        member = make_user(db, "plainmember@test.com", password="MemberPass123!")
        db.add(ChapterMembership(chapter_id=chapter.id, user_id=member.id, role="member"))
        db.commit()
        login(client, "plainmember@test.com", "MemberPass123!")
        res = client.get(f"/chapters/{chapter.id}/forms/")
        assert res.status_code == 403

    def test_admin_lists_every_tournaments_forms(
        self,
        client,
        db,
        admin_user,
        td_user,
        td_tournament,
        other_user,
        other_tournament,
        chapter,
    ):
        onboarding = _make_form(db, td_user, td_tournament, name="Onboarding")
        db.add(
            TournamentForm(
                form_id=onboarding.id, tournament_id=td_tournament.id, is_onboarding=True, order=1
            )
        )
        _make_form(db, other_user, other_tournament, name="Other", kind="import")
        _make_chapter_form(db, td_user, chapter, name="Chapter")
        db.commit()
        login(client, "admin@test.com", "adminpass")
        res = client.get("/admin/forms/")
        assert res.status_code == 200
        by_name = {f["name"]: f for f in res.json()}
        assert set(by_name) == {"Onboarding", "Other"}
        assert by_name["Onboarding"]["is_onboarding"] is True
        assert by_name["Onboarding"]["tournament_name"] == td_tournament.name
        assert td_tournament.season_year is not None
        assert by_name["Onboarding"]["tournament_year"] == td_tournament.season_year
        assert by_name["Onboarding"]["tournament_dates"] == [
            d.isoformat() for d in td_tournament.dates
        ]
        assert by_name["Onboarding"]["tournament_owner"]["email"] == td_user.email
        assert by_name["Other"]["is_onboarding"] is False
        assert by_name["Other"]["kind"] == "import"
        assert by_name["Other"]["tournament_id"] == other_tournament.id

    def test_admin_list_forbidden_to_tournament_owner(self, client, db, td_user, td_tournament):
        login(client, "td@test.com", "tdpass")
        assert client.get("/admin/forms/").status_code == 403


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/forms/field-keys/
# ---------------------------------------------------------------------------


class TestListTournamentFieldKeys:
    def test_lists_live_keys_with_the_forms_using_them(self, client, db, td_user, td_tournament):
        form_a = _make_form(db, td_user, td_tournament, name="A")
        form_b = _make_form(db, td_user, td_tournament, name="B")
        _make_field(db, form_a, field_key="favorite_color")
        _make_field(db, form_a, order=2, field_key="shirt_size")
        _make_field(db, form_b, field_key="favorite_color")
        _make_field(db, form_b, order=2, field_key="archived_key", is_archived=True)
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get(f"/tournaments/{td_tournament.id}/forms/field-keys/")
        assert res.status_code == 200
        assert res.json() == [
            {
                "field_key": "favorite_color",
                "forms": [{"id": form_a.id, "name": "A"}, {"id": form_b.id, "name": "B"}],
            },
            {"field_key": "shirt_size", "forms": [{"id": form_a.id, "name": "A"}]},
        ]

    def test_excludes_chapter_forms(self, client, db, td_user, td_tournament, chapter):
        form_a = _make_form(db, td_user, td_tournament, name="A")
        _make_field(db, form_a, field_key="favorite_color")
        chapter_form = _make_chapter_form(db, td_user, chapter, name="Chapter form")
        _make_field(db, chapter_form, field_key="alumni_only_key")
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get(f"/tournaments/{td_tournament.id}/forms/field-keys/")
        assert res.status_code == 200
        assert [usage["field_key"] for usage in res.json()] == ["favorite_color"]

    def test_member_without_manage_forms_forbidden(self, client, db, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Runner")
        login(client, "other@test.com", "otherpass")
        res = client.get(f"/tournaments/{td_tournament.id}/forms/field-keys/")
        assert res.status_code == 403


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/forms/{form_id}/prerequisites/
# POST /tournaments/{tournament_id}/forms/prerequisites/preview/
# ---------------------------------------------------------------------------


def _requires_role(role, *, inverse=False):
    return {"roles": [{"ids": [role.id], "match": "any", "inverse": inverse}]}


class TestTournamentFormPrerequisites:
    def _link(self, db, form, tournament, **overrides):
        row = TournamentForm(form_id=form.id, tournament_id=tournament.id, **overrides)
        db.add(row)
        db.commit()
        return row

    def test_manager_replaces_prerequisites_and_response_includes_them(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament)
        runner = _role(db, td_tournament, "Runner")
        volunteer = _role(db, td_tournament, "Volunteer")
        self._link(db, form, td_tournament)
        login(client, "td@test.com", "tdpass")

        payload = {
            "roles": [
                {"ids": [runner.id, volunteer.id], "match": "all", "inverse": False},
                {"ids": [volunteer.id], "match": "any", "inverse": True},
            ]
        }
        res = client.patch(
            f"/tournaments/{td_tournament.id}/forms/{form.id}/prerequisites/", json=payload
        )

        assert res.status_code == 200
        assert res.json()["prerequisites"] == payload
        listed = client.get(f"/tournaments/{td_tournament.id}/forms/")
        assert listed.status_code == 200
        assert listed.json()[0]["prerequisites"] == payload

    def test_onboarding_form_accepts_prerequisites(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        self._link(db, form, td_tournament, is_onboarding=True, order=1)
        login(client, "td@test.com", "tdpass")

        res = client.patch(
            f"/tournaments/{td_tournament.id}/forms/{form.id}/prerequisites/",
            json=_requires_role(_role(db, td_tournament, "Runner")),
        )

        assert res.status_code == 200

    def test_rejects_role_from_another_tournament(
        self, client, db, td_user, td_tournament, other_tournament
    ):
        form = _make_form(db, td_user, td_tournament)
        self._link(db, form, td_tournament)
        other_role = (
            db.query(TournamentRole)
            .filter(TournamentRole.tournament_id == other_tournament.id)
            .first()
        )
        login(client, "td@test.com", "tdpass")

        res = client.patch(
            f"/tournaments/{td_tournament.id}/forms/{form.id}/prerequisites/",
            json=_requires_role(other_role),
        )

        assert res.status_code == 422

    @pytest.mark.parametrize(
        "body",
        [
            {"roles": [{"ids": [], "match": "any"}]},
            {"roles": [{"ids": [1], "match": "none"}]},
            {"roles": {"ids": [1], "match": "any"}},
            {"availability": {"shift_ids": [1], "match": "any"}},
            {"onboarding_complete": True},
        ],
    )
    def test_rejects_malformed_or_removed_shapes(self, client, db, td_user, td_tournament, body):
        form = _make_form(db, td_user, td_tournament)
        self._link(db, form, td_tournament)
        login(client, "td@test.com", "tdpass")

        res = client.patch(
            f"/tournaments/{td_tournament.id}/forms/{form.id}/prerequisites/", json=body
        )

        assert res.status_code == 422

    def test_member_without_manage_forms_is_forbidden(
        self, client, db, td_user, td_tournament, other_user
    ):
        form = _make_form(db, td_user, td_tournament)
        self._link(db, form, td_tournament)
        grant_role(db, td_tournament, other_user, "Runner")
        login(client, "other@test.com", "otherpass")
        body = _requires_role(_role(db, td_tournament, "Runner"))

        assert (
            client.patch(
                f"/tournaments/{td_tournament.id}/forms/{form.id}/prerequisites/", json=body
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/tournaments/{td_tournament.id}/forms/prerequisites/preview/", json=body
            ).status_code
            == 403
        )

    def test_preview_lists_matching_members_with_roles(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        runner = _role(db, td_tournament, "Runner")
        login(client, "td@test.com", "tdpass")
        url = f"/tournaments/{td_tournament.id}/forms/prerequisites/preview/"

        holders = client.post(url, json=_requires_role(runner))
        others = client.post(url, json=_requires_role(runner, inverse=True))
        everyone = client.post(url, json={"roles": []})

        assert holders.status_code == 200
        assert [m["user_id"] for m in holders.json()] == [other_user.id]
        assert holders.json()[0]["roles"] == [{"id": runner.id, "label": "Runner"}]
        assert [m["user_id"] for m in others.json()] == [td_user.id]
        assert {m["user_id"] for m in everyone.json()} == {td_user.id, other_user.id}

    def test_preview_rejects_role_from_another_tournament(
        self, client, db, td_tournament, other_tournament
    ):
        other_role = (
            db.query(TournamentRole)
            .filter(TournamentRole.tournament_id == other_tournament.id)
            .first()
        )
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/tournaments/{td_tournament.id}/forms/prerequisites/preview/",
            json=_requires_role(other_role),
        )

        assert res.status_code == 422


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/forms/flow/?membership_id=
# ---------------------------------------------------------------------------


class TestMemberFormFlow:
    def _form(
        self, db, user, tournament, name, *, status="published", order=None, prerequisites=None
    ):
        form = _make_form(db, user, tournament, name=name, status=status)
        db.add(
            TournamentForm(
                form_id=form.id,
                tournament_id=tournament.id,
                is_onboarding=order is not None,
                order=order,
                prerequisites=prerequisites or {},
            )
        )
        db.commit()
        return form

    def test_lists_onboarding_steps_and_other_forms_for_the_member(
        self, client, db, td_user, td_tournament, other_user
    ):
        supervisors = _requires_role(_role(db, td_tournament, "Lead Event Supervisor"))
        answered = self._form(db, td_user, td_tournament, "Welcome", order=1)
        draft_step = self._form(db, td_user, td_tournament, "Waiver", status="draft", order=2)
        excluded_step = self._form(
            db, td_user, td_tournament, "Briefing", order=3, prerequisites=supervisors
        )
        open_form = self._form(db, td_user, td_tournament, "A Lunch")
        blocked_form = self._form(db, td_user, td_tournament, "B Judges", prerequisites=supervisors)
        membership = grant_role(db, td_tournament, other_user, "Runner")
        db.add(form_response(db, answered, other_user.id))
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.get(
            f"/tournaments/{td_tournament.id}/forms/flow/?membership_id={membership.id}"
        )

        assert res.status_code == 200
        body = res.json()
        assert body["exempt_from_onboarding"] is False
        # The draft step isn't owed yet and the excluded one isn't theirs.
        assert body["held_to_onboarding"] is False
        assert [(s["form_id"], s["completed"], s["applies"]) for s in body["onboarding"]] == [
            (answered.id, True, True),
            (draft_step.id, False, True),
            (excluded_step.id, False, False),
        ]
        assert [(f["form_id"], f["applies"]) for f in body["forms"]] == [
            (open_form.id, True),
            (blocked_form.id, False),
        ]

    def test_is_scoped_and_manage_forms_gated(
        self, client, db, td_user, td_tournament, other_user, other_tournament
    ):
        membership = grant_role(db, td_tournament, other_user, "Runner")
        db.commit()
        query = f"/forms/flow/?membership_id={membership.id}"

        login(client, "td@test.com", "tdpass")
        assert client.get(f"/tournaments/{other_tournament.id}{query}").status_code in (403, 404)
        login(client, "other@test.com", "otherpass")
        assert client.get(f"/tournaments/{td_tournament.id}{query}").status_code == 403


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/forms/me/
# ---------------------------------------------------------------------------


class TestMyTournamentForms:
    def _form(
        self,
        db,
        user,
        tournament,
        *,
        status="published",
        is_onboarding=False,
        order=None,
        prerequisites=None,
    ):
        form = _make_form(db, user, tournament, status=status)
        db.add(
            TournamentForm(
                form_id=form.id,
                tournament_id=tournament.id,
                is_onboarding=is_onboarding,
                order=order,
                prerequisites=prerequisites or {},
            )
        )
        db.commit()
        return form

    def test_lists_completed_history_and_currently_eligible_forms(
        self, client, db, td_user, td_tournament, other_user
    ):
        membership = grant_role(db, td_tournament, other_user, "Runner")
        completed_archived = self._form(db, td_user, td_tournament, status="archived")
        waiting_standard = self._form(db, td_user, td_tournament)
        blocked_standard = self._form(
            db,
            td_user,
            td_tournament,
            prerequisites=_requires_role(_role(db, td_tournament, "Volunteer")),
        )
        completed_onboarding = self._form(db, td_user, td_tournament, is_onboarding=True, order=1)
        next_onboarding = self._form(db, td_user, td_tournament, is_onboarding=True, order=2)
        db.add_all(
            [
                form_response(db, completed_archived, other_user.id),
                form_response(db, completed_onboarding, other_user.id),
            ]
        )
        db.commit()
        login(client, "other@test.com", "otherpass")

        res = client.get(f"/tournaments/{td_tournament.id}/forms/me/")

        assert res.status_code == 200
        rows = {row["id"]: row for row in res.json()}
        assert set(rows) == {
            completed_archived.id,
            completed_onboarding.id,
            next_onboarding.id,
        }
        assert rows[completed_archived.id]["completed"] is True
        assert rows[completed_archived.id]["eligible"] is False
        assert rows[completed_onboarding.id]["is_onboarding"] is True
        assert rows[next_onboarding.id]["eligible"] is True
        # Standard forms wait until the member finishes onboarding.
        assert waiting_standard.id not in rows
        assert blocked_standard.id not in rows
        assert membership.onboarded_at is None

    def test_permission_holder_sees_standard_forms_during_onboarding(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        _role(db, td_tournament, "Runner").permissions = [MANAGE_EVENTS]
        standard = self._form(db, td_user, td_tournament)
        self._form(db, td_user, td_tournament, is_onboarding=True, order=1)
        login(client, "other@test.com", "otherpass")

        rows = {
            row["id"]: row
            for row in client.get(f"/tournaments/{td_tournament.id}/forms/me/").json()
        }
        assert rows[standard.id]["eligible"] is True

    def test_requires_a_tournament_membership(self, client, td_user, td_tournament, other_user):
        login(client, "other@test.com", "otherpass")

        assert client.get(f"/tournaments/{td_tournament.id}/forms/me/").status_code == 404

    def test_reports_allow_response_edits(self, client, db, td_user, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Runner")
        editable = self._form(db, td_user, td_tournament)
        editable.allow_response_edits = True
        locked = self._form(db, td_user, td_tournament)
        db.add_all(
            [
                form_response(db, editable, other_user.id),
                form_response(db, locked, other_user.id),
            ]
        )
        db.commit()
        login(client, "other@test.com", "otherpass")

        rows = {
            row["id"]: row
            for row in client.get(f"/tournaments/{td_tournament.id}/forms/me/").json()
        }
        assert rows[editable.id]["allow_response_edits"] is True
        assert rows[locked.id]["allow_response_edits"] is False


# ---------------------------------------------------------------------------
# GET /forms/{form_id}/
# ---------------------------------------------------------------------------


class TestGetFormRaw:
    """?raw=true is the builder's shape — managers only."""

    def test_member_gets_403(self, client, db, td_user, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament, status="published")
        db.add(TournamentForm(form_id=form.id, tournament_id=td_tournament.id))
        db.commit()
        login(client, "other@test.com", "otherpass")

        assert client.get(f"/forms/{form.id}/").status_code == 200
        assert client.get(f"/forms/{form.id}/?raw=true").status_code == 403

    def test_manager_gets_200(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")
        assert client.get(f"/forms/{form.id}/?raw=true").status_code == 200


class TestGetForm:
    def test_manager_can_view(self, client, td_user, td_tournament, db):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get(f"/forms/{form.id}/")
        assert res.status_code == 200
        assert res.json()["id"] == form.id

    def test_plain_member_can_view(self, client, db, td_user, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament, status="published")
        db.add(TournamentForm(form_id=form.id, tournament_id=td_tournament.id))
        db.commit()
        login(client, "other@test.com", "otherpass")
        res = client.get(f"/forms/{form.id}/")
        assert res.status_code == 200

    def test_non_member_forbidden(self, client, db, td_user, td_tournament, other_user):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "other@test.com", "otherpass")
        res = client.get(f"/forms/{form.id}/")
        assert res.status_code == 404

    def test_missing_form_404(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.get("/forms/9999/")
        assert res.status_code == 404

    def test_includes_active_fields_ordered(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        _make_field(db, form, order=2, field_key="second")
        _make_field(db, form, order=1, field_key="first")
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get(f"/forms/{form.id}/")
        keys = [f["field_key"] for f in res.json()["fields"]]
        assert keys == ["first", "second"]

    def test_includes_archived_fields_in_their_slot(self, client, db, td_user, td_tournament):
        """Archived questions come back so a past response renders in order. A
        stale order tied with a live field sorts after it."""
        form = _make_form(db, td_user, td_tournament)
        _make_field(db, form, order=1, field_key="first")
        _make_field(db, form, order=2, field_key="old", is_archived=True)
        _make_field(db, form, order=3, field_key="second")
        _make_field(db, form, order=3, field_key="stale", is_archived=True)
        db.commit()
        login(client, "td@test.com", "tdpass")

        fields = client.get(f"/forms/{form.id}/").json()["fields"]

        assert [(f["field_key"], f["is_archived"]) for f in fields] == [
            ("first", False),
            ("old", True),
            ("second", False),
            ("stale", True),
        ]


# ---------------------------------------------------------------------------
# PATCH / delete /forms/{form_id}/
# ---------------------------------------------------------------------------


class TestOnboardingGate:
    """A member who owes an onboarding step reaches only that step until it's
    answered, unless they hold a tournament permission."""

    def _published(self, db, td_user, td_tournament, **link):
        form = _make_form(db, td_user, td_tournament, status="published")
        db.add(TournamentForm(form_id=form.id, tournament_id=td_tournament.id, **link))
        db.flush()
        return form

    def test_standard_form_waits_for_onboarding(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        step = self._published(db, td_user, td_tournament, is_onboarding=True, order=1)
        form = self._published(db, td_user, td_tournament)
        db.commit()
        login(client, "other@test.com", "otherpass")

        res = client.get(f"/forms/{form.id}/")
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "onboarding_required"
        assert res.json()["detail"]["tournament_id"] == td_tournament.id
        assert res.json()["detail"]["is_onboarding"] is False
        submit = client.post(f"/forms/{form.id}/responses/", json={"answers": []})
        assert submit.status_code == 403

        assert client.get(f"/forms/{step.id}/").status_code == 200
        db.add(form_response(db, step, other_user.id))
        db.commit()
        assert client.get(f"/forms/{form.id}/").status_code == 200

    def test_later_step_sends_member_back_to_the_sequence(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        self._published(db, td_user, td_tournament, is_onboarding=True, order=1)
        later = self._published(db, td_user, td_tournament, is_onboarding=True, order=2)
        db.commit()
        login(client, "other@test.com", "otherpass")

        res = client.get(f"/forms/{later.id}/")
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "onboarding_required"
        assert res.json()["detail"]["is_onboarding"] is True

    def test_permission_holder_is_exempt(self, client, db, td_user, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Runner")
        _role(db, td_tournament, "Runner").permissions = [MANAGE_EVENTS]
        self._published(db, td_user, td_tournament, is_onboarding=True, order=1)
        form = self._published(db, td_user, td_tournament)
        db.commit()
        login(client, "other@test.com", "otherpass")

        assert client.get(f"/forms/{form.id}/").status_code == 200


class TestRespondentNotFound:
    """A respondent can't tell a draft, or an archived form they never
    answered, from a form that doesn't exist."""

    def _published_link(self, db, form, td_tournament):
        db.add(TournamentForm(form_id=form.id, tournament_id=td_tournament.id))
        db.commit()

    def test_draft_and_unanswered_archived_are_404(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        draft = _make_form(db, td_user, td_tournament, status="draft")
        archived = _make_form(db, td_user, td_tournament, status="archived")
        self._published_link(db, draft, td_tournament)
        self._published_link(db, archived, td_tournament)
        login(client, "other@test.com", "otherpass")

        assert client.get(f"/forms/{draft.id}/").status_code == 404
        assert client.get(f"/forms/{archived.id}/").status_code == 404
        assert client.get(f"/forms/{archived.id}/responses/me/").status_code == 404

    def test_archived_form_with_a_response_stays_readable(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament, status="archived")
        field = _make_field(db, form, field_key="color")
        db.add(
            TournamentForm(
                form_id=form.id,
                tournament_id=td_tournament.id,
                prerequisites=_requires_role(_role(db, td_tournament, "Volunteer")),
            )
        )
        db.add(form_response(db, form, other_user.id))
        db.commit()
        login(client, "other@test.com", "otherpass")

        # Readable even though the member no longer meets the prerequisites.
        assert client.get(f"/forms/{form.id}/").status_code == 200
        assert client.get(f"/forms/{form.id}/responses/me/").status_code == 200
        answers = {"answers": [{"field_id": field.id, "value": ["opt_1"]}]}
        assert client.patch(f"/forms/{form.id}/responses/me/", json=answers).status_code == 409

    def test_non_member_is_404_on_every_form_route(
        self, client, db, td_user, td_tournament, other_user
    ):
        form = _make_form(db, td_user, td_tournament, status="published")
        self._published_link(db, form, td_tournament)
        login(client, "other@test.com", "otherpass")

        assert client.get(f"/forms/{form.id}/").status_code == 404
        assert client.get(f"/forms/{form.id}/?raw=true").status_code == 404
        assert client.get(f"/forms/{form.id}/responses/").status_code == 404

    def test_member_without_manage_forms_still_gets_403_on_builder_routes(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament, status="draft")
        self._published_link(db, form, td_tournament)
        login(client, "other@test.com", "otherpass")

        assert client.get(f"/forms/{form.id}/responses/").status_code == 403
        assert client.get(f"/forms/{form.id}/?raw=true").status_code == 403


class TestUpdateArchiveDeleteForm:
    def test_patch_updates_fields(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        _make_field(db, form)
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.patch(f"/forms/{form.id}/", json={"name": "Renamed", "status": "published"})
        assert res.status_code == 200
        assert res.json()["name"] == "Renamed"
        assert res.json()["status"] == "published"

    def test_patch_archives_form(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.patch(f"/forms/{form.id}/", json={"status": "archived"})
        assert res.status_code == 200
        assert res.json()["status"] == "archived"

    def test_member_cannot_view_standard_form_without_prerequisites(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament, status="published")
        db.add(
            TournamentForm(
                form_id=form.id,
                tournament_id=td_tournament.id,
                prerequisites=_requires_role(_role(db, td_tournament, "Volunteer")),
            )
        )
        db.commit()
        login(client, "other@test.com", "otherpass")

        assert client.get(f"/forms/{form.id}/").status_code == 403
        assert client.post(f"/forms/{form.id}/responses/", json={"answers": []}).status_code == 403
        grant_role(db, td_tournament, other_user, "Volunteer")
        assert client.get(f"/forms/{form.id}/").status_code == 200

    def test_patch_restores_archived_form_to_draft(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="archived")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.patch(f"/forms/{form.id}/", json={"status": "draft"})

        assert res.status_code == 200
        assert res.json()["status"] == "draft"

    def test_archived_form_content_is_read_only(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="archived")
        field = _make_field(db, form)
        db.commit()
        login(client, "td@test.com", "tdpass")

        for payload in (
            {"name": "Renamed"},
            {"title": "New title"},
            {"description": "New description"},
            {"allow_response_edits": True},
            {"name": "Renamed", "status": "draft"},
        ):
            assert client.patch(f"/forms/{form.id}/", json=payload).status_code == 409
        assert client.put(f"/forms/{form.id}/fields/", json={"fields": []}).status_code == 409
        assert client.delete(f"/forms/{form.id}/fields/{field.id}/").status_code == 409

        db.refresh(form)
        assert form.status == "archived"
        assert form.name != "Renamed"
        assert db.query(FormField).filter(FormField.id == field.id).first() is not None

    def test_archived_form_without_responses_can_be_deleted(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament, status="archived")
        db.commit()
        login(client, "td@test.com", "tdpass")

        assert client.delete(f"/forms/{form.id}/").status_code == 204

    def test_unpublish_published_form_to_draft(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.patch(f"/forms/{form.id}/", json={"status": "draft"})

        assert res.status_code == 200
        assert res.json()["status"] == "draft"

    def test_delete_succeeds_with_no_responses(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.delete(f"/forms/{form.id}/")
        assert res.status_code == 204
        assert db.query(Form).filter(Form.id == form.id).first() is None

    def test_delete_blocked_when_responses_exist(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.add(form_response(db, form, td_user.id))
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.delete(f"/forms/{form.id}/")
        assert res.status_code == 409
        assert db.query(Form).filter(Form.id == form.id).first() is not None


# ---------------------------------------------------------------------------
# PUT /forms/{form_id}/fields/ — bulk field replace (Edit Lifecycle)
# ---------------------------------------------------------------------------


def _simple_entry(**overrides):
    entry = {
        "field_key": "color",
        "label": "Favorite color",
        "question_type": "short_text",
        "config": {"required": False, "max_length": 100},
    }
    entry.update(overrides)
    return entry


class TestArchivedTournamentFreezesForms:
    """Forms are set up published here, bypassing the archive cascade, so each
    route's own guard is what's under test."""

    def _frozen_form(self, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(db, form)
        td_tournament.is_archived = True
        db.commit()
        return form, field

    def test_manage_writes_rejected(self, client, db, td_user, td_tournament):
        form, field = self._frozen_form(db, td_user, td_tournament)
        login(client, "td@test.com", "tdpass")

        assert client.patch(f"/forms/{form.id}/", json={"status": "draft"}).status_code == 403
        assert client.put(f"/forms/{form.id}/fields/", json={"fields": []}).status_code == 403
        assert client.delete(f"/forms/{form.id}/fields/{field.id}/").status_code == 403
        assert client.delete(f"/forms/{form.id}/").status_code == 403
        created = client.post(
            f"/tournaments/{td_tournament.id}/forms/",
            json={"name": "New", "owner_type": "tournament", "tournament_id": td_tournament.id},
        )
        assert created.status_code == 403

    def test_responses_rejected(self, client, db, td_user, td_tournament):
        form, field = self._frozen_form(db, td_user, td_tournament)
        login(client, "td@test.com", "tdpass")
        answers = {"answers": [{"field_id": field.id, "value": ["opt_1"]}]}

        assert client.post(f"/forms/{form.id}/responses/", json=answers).status_code == 403
        assert client.patch(f"/forms/{form.id}/responses/me/", json=answers).status_code == 403

    def test_read_reports_tournament_archive(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        db.commit()
        login(client, "td@test.com", "tdpass")
        assert client.get(f"/forms/{form.id}/").json()["tournament_is_archived"] is False

        td_tournament.is_archived = True
        db.commit()
        assert client.get(f"/forms/{form.id}/").json()["tournament_is_archived"] is True


class TestBulkUpdateFieldsDraft:
    def test_create_update_delete_apply_directly(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)  # draft by default
        existing = _make_field(
            db,
            form,
            field_key="to_delete",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        keep = _make_field(
            db,
            form,
            field_key="to_update",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": keep.id,
                        "label": "Updated label",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 200},
                    },
                    _simple_entry(field_key="brand_new"),
                ]
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert {f["field_key"] for f in data} == {"to_update", "brand_new"}

        assert (
            db.query(FormField).filter(FormField.id == existing.id).first() is None
        )  # hard-deleted
        db.refresh(keep)
        assert keep.label == "Updated label"
        assert keep.config["max_length"] == 200

    def test_question_type_change_applies_in_place_no_replacement(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "label": "Color",
                        "question_type": "long_text",
                        "config": {"required": False, "max_length": 500},
                    }
                ]
            },
        )
        assert res.status_code == 200
        assert res.json()[0]["id"] == field.id
        assert res.json()[0]["question_type"] == "long_text"
        assert db.query(FormField).filter(FormField.form_id == form.id).count() == 1


class TestBulkUpdateFieldsPublished:
    def _publish(self, client, form):
        return client.patch(f"/forms/{form.id}/", json={"status": "published"})

    def test_label_only_edit_applies_in_place(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "label": "New label",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 50},
                    }
                ]
            },
        )
        assert res.status_code == 200
        assert res.json()[0]["id"] == field.id
        assert res.json()[0]["label"] == "New label"

    def test_question_type_change_applies_in_place(self, client, db, td_user, td_tournament):
        """A type change edits the field rather than archiving and replacing
        it, so the id survives and answers stay attached without any lineage
        bookkeeping."""
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            order=1,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "label": "Color",
                        "question_type": "long_text",
                        "config": {"required": False, "max_length": 500},
                    }
                ]
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert len(data) == 1
        assert data[0]["id"] == field.id
        assert data[0]["field_key"] == "color"
        assert data[0]["question_type"] == "long_text"

        db.refresh(field)
        assert field.is_archived is False
        assert field.field_key == "color"
        assert db.query(FormField).filter(FormField.form_id == form.id).count() == 1

    def test_preset_applied_to_existing_field_uses_submitted_key(
        self, client, db, td_user, td_tournament
    ):
        """Applying a preset renames the field_key *and* changes the
        question_type in one save. The new config must be validated against
        the submitted key, not the pre-preset one, or it 422s."""
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            order=1,
            field_key="interest",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        track = TournamentTrack(tournament_id=td_tournament.id, name="Test Writing")
        db.add(track)
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "field_key": "track_status_volunteer_interest",
                        "label": "Interested?",
                        "question_type": "single_select_radio",
                        "config": {
                            "required": True,
                            "options": [
                                {
                                    "option_id": "yes",
                                    "label": "Yes",
                                    "value": [{"id": track.id, "status": "interested"}],
                                },
                                {"option_id": "no", "label": "No", "value": []},
                            ],
                        },
                    }
                ]
            },
        )
        assert res.status_code == 200, res.json()
        assert res.json()[0]["field_key"] == "track_status_volunteer_interest"

    def test_field_key_rename_applies_in_place(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "field_key": "favorite_color",
                        "label": "Color",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 50},
                    }
                ]
            },
        )
        assert res.status_code == 200, res.json()
        assert res.json()[0]["id"] == field.id
        assert res.json()[0]["field_key"] == "favorite_color"

    def _two_keyed_fields(self, db, form, first_key, second_key):
        config = {"required": False, "max_length": 50}
        first = _make_field(
            db, form, field_key=first_key, question_type="short_text", config=config
        )
        second = _make_field(
            db, form, order=2, field_key=second_key, question_type="short_text", config=config
        )
        return first, second

    def _keyed_entry(self, field_id, field_key):
        return {
            "id": field_id,
            "field_key": field_key,
            "label": field_key,
            "question_type": "short_text",
            "config": {"required": False, "max_length": 50},
        }

    def test_key_freed_and_taken_in_one_save(self, client, db, td_user, td_tournament):
        """The second question takes the key the first gives up in the same
        save."""
        form = _make_form(db, td_user, td_tournament)
        first, second = self._two_keyed_fields(db, form, "a", "b")
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={"fields": [self._keyed_entry(first.id, "c"), self._keyed_entry(second.id, "a")]},
        )
        assert res.status_code == 200, res.json()
        assert {f["id"]: f["field_key"] for f in res.json()} == {first.id: "c", second.id: "a"}

    def test_two_questions_swap_keys(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        first, second = self._two_keyed_fields(db, form, "a", "b")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={"fields": [self._keyed_entry(first.id, "b"), self._keyed_entry(second.id, "a")]},
        )
        assert res.status_code == 200, res.json()
        assert {f["id"]: f["field_key"] for f in res.json()} == {first.id: "b", second.id: "a"}

    def test_same_key_twice_in_one_save_rejected(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        first, second = self._two_keyed_fields(db, form, "a", "b")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={"fields": [self._keyed_entry(first.id, "a"), self._keyed_entry(second.id, "a")]},
        )
        assert res.status_code == 409
        assert "field_key 'a' is used twice on this form" in res.json()["detail"]

    def test_key_used_on_another_form_allowed(self, client, db, td_user, td_tournament):
        other = _make_form(db, td_user, td_tournament, name="Other")
        _make_field(db, other, field_key="taken")
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="mine",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={"fields": [self._keyed_entry(field.id, "taken")]},
        )
        assert res.status_code == 200, res.json()
        assert res.json()[0]["field_key"] == "taken"

    def test_shared_key_shows_the_latest_answer(
        self, client, db, td_user, td_tournament, other_user
    ):
        """Editing the older form's answer makes it the latest again."""
        membership = grant_role(db, td_tournament, other_user, "Runner")
        first = _make_form(db, td_user, td_tournament, name="First", status="published")
        second = _make_form(db, td_user, td_tournament, name="Second", status="published")
        text = {"required": False, "max_length": 50}
        first_field = _make_field(
            db, first, field_key="shirt_size", question_type="short_text", config=text
        )
        second_field = _make_field(
            db, second, field_key="shirt_size", question_type="short_text", config=text
        )
        for form in (first, second):
            db.add(TournamentForm(form_id=form.id, tournament_id=td_tournament.id))
        first.allow_response_edits = True
        db.commit()

        def shown():
            login(client, "td@test.com", "tdpass")
            custom = client.get(f"/tournaments/{td_tournament.id}/members/{membership.id}/").json()[
                "custom_responses"
            ]
            return [(a["field_key"], a["value"]) for a in custom]

        login(client, "other@test.com", "otherpass")
        client.post(
            f"/forms/{first.id}/responses/",
            json={"answers": [{"field_id": first_field.id, "value": "S"}]},
        )
        client.post(
            f"/forms/{second.id}/responses/",
            json={"answers": [{"field_id": second_field.id, "value": "M"}]},
        )
        assert shown() == [("shirt_size", "M")]

        login(client, "other@test.com", "otherpass")
        res = client.patch(
            f"/forms/{first.id}/responses/me/",
            json={"answers": [{"field_id": first_field.id, "value": "L"}]},
        )
        assert res.status_code == 200, res.json()
        assert shown() == [("shirt_size", "L")]

    def test_removed_field_archives_not_deletes(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.put(f"/forms/{form.id}/fields/", json={"fields": []})
        assert res.status_code == 200
        assert res.json() == []

        db.refresh(field)
        assert field.is_archived is True
        assert db.query(FormField).filter(FormField.id == field.id).first() is not None

    def test_unpublished_form_with_responses_preserves_removed_field(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)
        assert (
            client.post(
                f"/forms/{form.id}/responses/",
                json={"answers": [{"field_id": field.id, "value": "blue"}]},
            ).status_code
            == 200
        )

        assert client.patch(f"/forms/{form.id}/", json={"status": "draft"}).status_code == 200
        res = client.put(f"/forms/{form.id}/fields/", json={"fields": []})

        assert res.status_code == 200
        db.refresh(field)
        assert field.is_archived is True
        assert db.query(FormField).filter(FormField.id == field.id).first() is not None

    def test_new_entry_inserts(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "label": "Favorite color",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 50},
                    },
                    _simple_entry(field_key="brand_new"),
                ]
            },
        )
        assert res.status_code == 200
        assert {f["field_key"] for f in res.json()} == {"color", "brand_new"}

    def test_whole_batch_rejected_together_on_dangling_next_field_id(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament)
        branch_field = _make_field(
            db,
            form,
            field_key="branch",
            question_type="single_select_radio",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_yes", "value": "yes", "label": "Yes", "next_field_id": 9999}
                ],
            },
        )
        other_field = _make_field(
            db,
            form,
            order=2,
            field_key="other",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": branch_field.id,
                        "label": "Branch",
                        "question_type": "single_select_radio",
                        "config": {
                            "required": False,
                            "options": [
                                {
                                    "option_id": "opt_yes",
                                    "value": "yes",
                                    "label": "Yes",
                                    "next_field_id": 9999,
                                }
                            ],
                        },
                    },
                    {
                        "id": other_field.id,
                        "label": "New label that should not stick",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 50},
                    },
                ]
            },
        )
        assert res.status_code == 422

        db.refresh(other_field)
        assert other_field.label != "New label that should not stick"

    def test_reorder_that_points_a_branch_backward_rejected(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament)
        target = _make_field(
            db,
            form,
            order=2,
            field_key="target",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        branch_config = {
            "required": False,
            "options": [
                {
                    "option_id": "opt_yes",
                    "value": "yes",
                    "label": "Yes",
                    "next_field_id": target.id,
                }
            ],
        }
        branch_field = _make_field(
            db,
            form,
            field_key="branch",
            question_type="single_select_radio",
            config=branch_config,
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": target.id,
                        "label": "Target",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 50},
                    },
                    {
                        "id": branch_field.id,
                        "label": "Branch",
                        "question_type": "single_select_radio",
                        "config": branch_config,
                    },
                ]
            },
        )
        assert res.status_code == 422
        assert "after its own" in str(res.json())

        db.refresh(branch_field)
        assert branch_field.order == 1

    OPTIONS = [
        {"option_id": "opt_red", "value": "red", "label": "Red"},
        {"option_id": "opt_blue", "value": "blue", "label": "Blue"},
    ]

    def _colour_field(self, db, form):
        return _make_field(
            db,
            form,
            field_key="color",
            question_type="multi_select_checkbox",
            config={"required": False, "options": [dict(o) for o in self.OPTIONS]},
        )

    def _save_options(self, client, form, field, options):
        return client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "label": "Favorite color",
                        "question_type": "multi_select_checkbox",
                        "config": {"required": False, "options": options},
                    }
                ]
            },
        )

    def test_archiving_an_option_keeps_it(self, client, db, td_user, td_tournament):
        """Archive means "we ran out" — the option stops being offered, but
        everyone who already picked it still has a valid answer."""
        form = _make_form(db, td_user, td_tournament)
        field = self._colour_field(db, form)
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_red"]}]},
        )

        res = self._save_options(
            client,
            form,
            field,
            [
                {**self.OPTIONS[0], "is_archived": True},
                self.OPTIONS[1],
            ],
        )
        assert res.status_code == 200, res.json()

        # PUT returns the raw config (the editor's view): the archived option
        # is still there, just marked.
        returned = {o["option_id"]: o["is_archived"] for o in res.json()[0]["config"]["options"]}
        assert returned == {"opt_red": True, "opt_blue": False}

        # GET (the respondent-facing render) filters it out.
        res = client.get(f"/forms/{form.id}/")
        assert {o["option_id"] for o in res.json()["fields"][0]["config"]["options"]} == {
            "opt_blue"
        }

    def test_invalidating_an_option_removes_it_and_keeps_the_answer(
        self, client, db, td_user, td_tournament
    ):
        """Omitting an option entirely is the invalidate verb: it leaves
        storage, and answers that picked it keep their snapshot."""
        form = _make_form(db, td_user, td_tournament)
        field = self._colour_field(db, form)
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_red"]}]},
        )

        res = self._save_options(client, form, field, [self.OPTIONS[1]])
        assert res.status_code == 200, res.json()
        assert {o["option_id"] for o in res.json()[0]["config"]["options"]} == {"opt_blue"}

        db.refresh(field)
        assert {o["option_id"] for o in field.config["options"]} == {"opt_blue"}

        answer = db.query(FormAnswer).filter(FormAnswer.field_id == field.id).one()
        assert answer.value == [{"option_id": "opt_red", "value": "red", "label": "Red"}]

    def test_cross_shape_type_change_keeps_the_stored_answer(
        self, client, db, td_user, td_tournament
    ):
        """The answer keeps the type it was given under, so it still reads as
        the text the respondent typed."""
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "blue"}]},
        )
        response_id = res.json()["id"]

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "label": "Color",
                        "question_type": "single_select_radio",
                        "config": {
                            "required": False,
                            "options": [
                                {"option_id": "opt_blue", "value": "blue", "label": "Blue"},
                            ],
                        },
                    }
                ]
            },
        )
        assert res.status_code == 200, res.json()

        answer = db.query(FormAnswer).filter(FormAnswer.response_id == response_id).one()
        assert answer.value == "blue"
        assert answer.question_type == "short_text"

    def test_archived_field_can_be_unarchived_and_keeps_its_answers(
        self, client, db, td_user, td_tournament
    ):
        """A question deleted by mistake comes back by naming it in the
        payload. It never lost its id, so its answers re-link with no work."""
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)

        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "blue"}]},
        )

        # Archive it by leaving it out.
        res = client.put(f"/forms/{form.id}/fields/", json={"fields": []})
        assert res.status_code == 200
        db.refresh(field)
        assert field.is_archived is True

        # Name it again to bring it back.
        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "label": "Color",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 50},
                    }
                ]
            },
        )
        assert res.status_code == 200, res.json()
        assert [f["id"] for f in res.json()] == [field.id]

        db.refresh(field)
        assert field.is_archived is False
        answer = db.query(FormAnswer).filter(FormAnswer.field_id == field.id).one()
        assert answer.value == "blue"

    def _text_entry(self, field):
        return {
            "id": field.id,
            "label": field.label,
            "question_type": "short_text",
            "config": {"required": False, "max_length": 50},
        }

    def _text_fields(self, db, form, *keys):
        return [
            _make_field(
                db,
                form,
                order=i,
                field_key=key,
                question_type="short_text",
                config={"required": False, "max_length": 50},
            )
            for i, key in enumerate(keys, start=1)
        ]

    def test_archived_field_keeps_its_slot_through_a_reorder(
        self, client, db, td_user, td_tournament
    ):
        """An archived question stays right after the one it followed, wherever
        that one moves, so old responses still read in their original order."""
        form = _make_form(db, td_user, td_tournament, status="published")
        a, b, c = self._text_fields(db, form, "a", "b", "c")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={"fields": [self._text_entry(a), self._text_entry(c)]},
        )
        assert res.status_code == 200, res.json()
        db.refresh(b)
        assert b.is_archived is True

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={"fields": [self._text_entry(c), self._text_entry(a)]},
        )
        assert res.status_code == 200, res.json()

        for field in (a, b, c):
            db.refresh(field)
        assert (c.order, a.order, b.order) == (1, 2, 3)

    def test_archived_first_field_stays_at_the_start(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        a, b, c = self._text_fields(db, form, "a", "b", "c")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={"fields": [self._text_entry(c), self._text_entry(b)]},
        )
        assert res.status_code == 200, res.json()

        for field in (a, b, c):
            db.refresh(field)
        assert a.is_archived is True
        assert (a.order, c.order, b.order) == (1, 2, 3)

    def test_unarchiving_rejected_when_key_was_claimed(self, client, db, td_user, td_tournament):
        """An archived field doesn't reserve its key, so another question on
        the same form may hold it by the time the TD wants it back."""
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._publish(client, form)
        client.put(f"/forms/{form.id}/fields/", json={"fields": []})

        # A new question takes the freed key.
        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "field_key": "color",
                        "label": "Colour",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 50},
                    }
                ]
            },
        )
        assert res.status_code == 200
        replacement_id = res.json()[0]["id"]

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": replacement_id,
                        "label": "Colour",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 50},
                    },
                    {
                        "id": field.id,
                        "label": "Color",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 50},
                    },
                ]
            },
        )
        assert res.status_code == 409

    def test_option_without_option_id_gets_one_generated(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "label": "Color",
                        "field_key": "color",
                        "question_type": "multi_select_checkbox",
                        "config": {
                            "required": False,
                            "options": [
                                {"value": "red", "label": "Red"},
                                {"value": "blue", "label": "Blue"},
                            ],
                        },
                    },
                ]
            },
        )
        assert res.status_code == 200
        options = res.json()[0]["config"]["options"]
        ids = [o["option_id"] for o in options]
        assert all(ids)
        assert len(set(ids)) == 2

    def test_option_id_preserved_across_update_when_echoed_back(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_red", "value": "red", "label": "Red"}],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "label": "Favorite color",
                        "question_type": "multi_select_checkbox",
                        "config": {
                            "required": False,
                            "options": [
                                {"option_id": "opt_red", "value": "red", "label": "Red"},
                                {"value": "blue", "label": "Blue"},
                            ],
                        },
                    },
                ]
            },
        )
        assert res.status_code == 200
        options = res.json()[0]["config"]["options"]
        by_value = {o["value"]: o["option_id"] for o in options}
        assert by_value["red"] == "opt_red"
        assert by_value["blue"] != "opt_red"
        assert by_value["blue"]

    def test_duplicate_option_id_within_field_rejected(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "label": "Color",
                        "field_key": "color",
                        "question_type": "multi_select_checkbox",
                        "config": {
                            "required": False,
                            "options": [
                                {"option_id": "opt_1", "value": "red", "label": "Red"},
                                {"option_id": "opt_1", "value": "blue", "label": "Blue"},
                            ],
                        },
                    },
                ]
            },
        )
        assert res.status_code == 422


# ---------------------------------------------------------------------------
# POST /forms/{form_id}/responses/ — submission and resubmission
# ---------------------------------------------------------------------------


class TestListArchivedFields:
    def test_lists_only_archived_fields(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        live = _make_field(db, form, field_key="live_one")
        archived = _make_field(db, form, order=2, field_key="archived_one", is_archived=True)
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.get(f"/forms/{form.id}/fields/archived/")
        assert res.status_code == 200
        assert [f["id"] for f in res.json()] == [archived.id]
        assert live.id not in {f["id"] for f in res.json()}

    def test_config_comes_back_unresolved(self, client, db, td_user, td_tournament):
        """It's read only to be sent straight back to PUT .../fields/, so the
        option values must be the round-trippable ids, not a rendering."""
        shift = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Morning",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        db.add(shift)
        db.flush()
        form = _make_form(db, td_user, td_tournament, status="published")
        _make_field(
            db,
            form,
            field_key=f"availability_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            is_archived=True,
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_morning", "value": [shift.id], "label": "Morning"},
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.get(f"/forms/{form.id}/fields/archived/")
        assert res.json()[0]["config"]["options"][0]["value"] == [shift.id]

    def test_requires_manage_access(self, client, db, td_user, td_tournament, other_user):
        form = _make_form(db, td_user, td_tournament, status="published")
        db.commit()
        grant_role(db, td_tournament, other_user, "Runner")
        login(client, "other@test.com", "otherpass")
        assert client.get(f"/forms/{form.id}/fields/archived/").status_code == 403


class TestInvalidateField:
    """DELETE /forms/{id}/fields/{field_id}/ — the one destructive field
    action: archive the question *and* destroy what it collected."""

    def test_answers_are_purged(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        keep = _make_field(
            db,
            form,
            order=2,
            field_key="name",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        client.post(
            f"/forms/{form.id}/responses/",
            json={
                "answers": [
                    {"field_id": field.id, "value": "blue"},
                    {"field_id": keep.id, "value": "sam"},
                ]
            },
        )

        field_id = field.id
        res = client.delete(f"/forms/{form.id}/fields/{field_id}/")
        assert res.status_code == 204

        assert db.query(FormField).filter(FormField.id == field_id).first() is None
        assert db.query(FormAnswer).filter(FormAnswer.field_id == field_id).count() == 0

        # Only that question's data goes.
        assert db.query(FormAnswer).filter(FormAnswer.field_id == keep.id).count() == 1

    def test_archiving_instead_keeps_the_field_and_answers(
        self, client, db, td_user, td_tournament
    ):
        """The contrast that makes the separate route worth having: leaving a
        field out of the bulk payload retires it without touching history, and
        stays undoable."""
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "blue"}]},
        )

        res = client.put(f"/forms/{form.id}/fields/", json={"fields": []})
        assert res.status_code == 200
        db.refresh(field)
        assert field.is_archived is True
        assert db.query(FormAnswer).filter(FormAnswer.field_id == field.id).count() == 1

    def test_lunch_write_through_is_kept(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"lunch_{primary_track_id(db, td_tournament.id)}_protein",
            question_type="single_select_radio",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_chicken", "value": "chicken", "label": "Chicken"},
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_chicken"}]},
        )
        assert db.query(TournamentMembershipLunch).count() == 1

        res = client.delete(f"/forms/{form.id}/fields/{field.id}/")
        assert res.status_code == 204
        assert db.query(TournamentMembershipLunch).count() == 1

    def test_event_preference_write_through_is_kept(self, client, db, td_user, td_tournament):
        event = _make_event(db, td_tournament)
        db.commit()
        form = _make_form(db, td_user, td_tournament, status="published")
        target = _make_field(
            db,
            form,
            field_key=f"event_preference_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_e1", "value": [event.id], "label": "Anatomy"}],
            },
        )
        other_track_id = _second_track(db, td_tournament).id
        # A preference question may only offer events that run on its track,
        # so the shared event has to be linked to both.
        from app.models.models import TournamentEventTrack

        db.add_all(
            [
                TournamentEventTrack(
                    tournament_event_id=event.id, track_id=primary_track_id(db, td_tournament.id)
                ),
                TournamentEventTrack(tournament_event_id=event.id, track_id=other_track_id),
            ]
        )
        db.flush()
        other = _make_field(
            db,
            form,
            order=2,
            field_key=f"event_preference_{other_track_id}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_e1", "value": [event.id], "label": "Anatomy"}],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        client.post(
            f"/forms/{form.id}/responses/",
            json={
                "answers": [
                    {"field_id": target.id, "value": ["opt_e1"]},
                    {"field_id": other.id, "value": ["opt_e1"]},
                ]
            },
        )
        membership_id = self._membership_id(db, td_user, td_tournament)
        assert (
            db.query(TournamentMembershipEventPreference)
            .filter(TournamentMembershipEventPreference.membership_id == membership_id)
            .count()
            == 2
        )

        res = client.delete(f"/forms/{form.id}/fields/{target.id}/")
        assert res.status_code == 204, res.json()

        assert (
            db.query(TournamentMembershipEventPreference)
            .filter(TournamentMembershipEventPreference.membership_id == membership_id)
            .count()
            == 2
        )

    def _membership_id(self, db, user, tournament):
        return (
            db.query(TournamentMembership)
            .filter(
                TournamentMembership.user_id == user.id,
                TournamentMembership.tournament_id == tournament.id,
            )
            .first()
            .id
        )

    def test_availability_write_through_is_left_alone(self, client, db, td_user, td_tournament):
        """Availability rows are shared with whatever else covers that day, so
        this field's contribution can't be separated out after the fact."""
        shift = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Morning",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        db.add(shift)
        db.flush()
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"availability_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_morning", "value": [shift.id], "label": "Morning"},
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_morning"]}]},
        )
        assert db.query(TournamentMembershipAvailability).count() == 1

        res = client.delete(f"/forms/{form.id}/fields/{field.id}/")
        assert res.status_code == 204
        assert db.query(TournamentMembershipAvailability).count() == 1

    def test_rejected_when_a_live_option_branches_to_it(self, client, db, td_user, td_tournament):
        """Deleting the row would leave a dangling next_field_id and make the
        form unpublishable, with nothing on screen explaining why."""
        form = _make_form(db, td_user, td_tournament, status="published")
        target = _make_field(
            db,
            form,
            order=2,
            field_key="target",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        _make_field(
            db,
            form,
            order=1,
            field_key="chooser",
            question_type="single_select_radio",
            config={
                "required": False,
                "options": [
                    {
                        "option_id": "opt_yes",
                        "value": "yes",
                        "label": "Yes",
                        "next_field_id": target.id,
                    },
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.delete(f"/forms/{form.id}/fields/{target.id}/")
        assert res.status_code == 409
        assert db.query(FormField).filter(FormField.id == target.id).first() is not None

    def test_unknown_field_is_404(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        db.commit()
        login(client, "td@test.com", "tdpass")
        assert client.delete(f"/forms/{form.id}/fields/nonexistent1/").status_code == 404

    def test_requires_manage_access(self, client, db, td_user, td_tournament, other_user):
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(db, form, field_key="color")
        db.commit()
        grant_role(db, td_tournament, other_user, "Runner")
        login(client, "other@test.com", "otherpass")
        assert client.delete(f"/forms/{form.id}/fields/{field.id}/").status_code == 403


class TestPatchResponse:
    """PATCH /forms/{id}/responses/me/ — open only on a form with
    allow_response_edits."""

    def _submit(self, client, db, form, field, value):
        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": value}]},
        )
        assert res.status_code == 200, res.json()
        return res.json()["id"]

    def test_rejected_when_edits_are_off(self, client, db, td_user, td_tournament):
        """The lock is server-side: a respondent can't revise an answer just
        because the UI let them see it."""
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(db, form, field_key="color")
        db.commit()
        login(client, "td@test.com", "tdpass")
        response_id = self._submit(client, db, form, field, ["opt_1"])

        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": field.id, "value": ["opt_2"]}]},
        )
        assert res.status_code == 403

        answer = db.query(FormAnswer).filter(FormAnswer.response_id == response_id).one()
        assert answer.value == ["opt_1"]

    def test_unpatched_answers_are_untouched(self, client, db, td_user, td_tournament):
        """A patch carries only the changed fields — it isn't a full replace,
        so nothing else on the response may be disturbed."""
        form = _make_form(db, td_user, td_tournament, status="published", allow_response_edits=True)
        field = _make_field(db, form, field_key="color")
        other = _make_field(db, form, order=2, field_key="shirt")
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.post(
            f"/forms/{form.id}/responses/",
            json={
                "answers": [
                    {"field_id": field.id, "value": ["opt_1"]},
                    {"field_id": other.id, "value": ["opt_2"]},
                ]
            },
        )
        response_id = res.json()["id"]

        client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": field.id, "value": ["opt_2"]}]},
        )

        untouched = (
            db.query(FormAnswer)
            .filter(FormAnswer.response_id == response_id, FormAnswer.field_id == other.id)
            .one()
        )
        assert untouched.value == ["opt_2"]

    def test_filling_out_and_editing_are_audited(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published", allow_response_edits=True)
        text = {"question_type": "short_text", "config": {"required": False, "max_length": 50}}
        color = _make_field(db, form, field_key="color", label="Color", **text)
        size = _make_field(db, form, order=2, field_key="size", label="Size", **text)
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._submit(client, db, form, color, "red")

        def patch(**answers):
            fields = {"color": color, "size": size}
            res = client.patch(
                f"/forms/{form.id}/responses/me/",
                json={
                    "answers": [
                        {"field_id": fields[key].id, "value": value}
                        for key, value in answers.items()
                    ]
                },
            )
            assert res.status_code == 200, res.json()

        patch(color="blue", size="M")
        # Nothing changed, so nothing is logged.
        patch(color="blue")

        entries = (
            db.query(AuditLogEntry)
            .filter(AuditLogEntry.action.like("form_response_%"))
            .order_by(AuditLogEntry.id)
            .all()
        )
        named = {"form_id": form.id, "form_name": form.name}
        membership_id = db.query(FormResponse).filter_by(form_id=form.id).one().membership_id
        assert [(e.action, e.extra_data) for e in entries] == [
            ("form_response_submitted", named),
            (
                "form_response_updated",
                {
                    **named,
                    "changes": [
                        {"question": "Color", "old": "red", "new": "blue"},
                        {"question": "Size", "old": None, "new": "M"},
                    ],
                },
            ),
        ]
        assert {(e.actor_id, e.target_type, e.target_id) for e in entries} == {
            (td_user.id, "membership", membership_id)
        }

    def test_an_edit_postgres_cant_cast_keeps_the_log_searchable(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament, status="published", allow_response_edits=True)
        text = {"question_type": "short_text", "config": {"required": False, "max_length": 50}}
        color = _make_field(db, form, field_key="color", label="Color", **text)
        db.commit()
        login(client, "td@test.com", "tdpass")
        self._submit(client, db, form, color, "red")
        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": color.id, "value": "bl\x00ue"}]},
        )
        assert res.status_code == 200

        res = client.get(f"/tournaments/{td_tournament.id}/audit-log/", params={"q": "blue"})
        assert res.status_code == 200
        [entry] = res.json()["items"]
        assert entry["extra_data"]["changes"] == [
            {"question": "Color", "old": "red", "new": "blue"}
        ]

    def test_patch_without_a_response_is_404(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published", allow_response_edits=True)
        field = _make_field(db, form, field_key="color")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": field.id, "value": ["opt_1"]}]},
        )
        assert res.status_code == 404


class TestAllowResponseEdits:
    """allow_response_edits opens every live question to PATCH .../responses/me/,
    with required/branching validated over the merged response."""

    def _branching_form(self, db, td_user, td_tournament):
        # opt_1 ends the form; opt_2 falls through to a required question.
        form = _make_form(db, td_user, td_tournament, status="published", allow_response_edits=True)
        branch = _make_field(
            db,
            form,
            order=1,
            field_key="branch",
            question_type="single_select_radio",
            config={
                "required": True,
                "options": [
                    {
                        "option_id": "opt_1",
                        "value": "opt_1",
                        "label": "Done",
                        "action": "submit_form",
                    },
                    {"option_id": "opt_2", "value": "opt_2", "label": "More"},
                ],
            },
        )
        followup = _make_field(
            db,
            form,
            order=2,
            field_key="followup",
            question_type="short_text",
            config={"required": True, "max_length": 50},
        )
        db.commit()
        return form, branch, followup

    def test_toggle_is_settable_and_returned(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")
        assert client.get(f"/forms/{form.id}/").json()["allow_response_edits"] is False

        res = client.patch(f"/forms/{form.id}/", json={"allow_response_edits": True})
        assert res.status_code == 200
        assert res.json()["allow_response_edits"] is True

    def test_any_live_field_editable_when_on(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published", allow_response_edits=True)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        response_id = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "red"}]},
        ).json()["id"]

        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": field.id, "value": "blue"}]},
        )
        assert res.status_code == 200, res.json()
        assert (
            db.query(FormAnswer).filter(FormAnswer.response_id == response_id).one().value == "blue"
        )

    def test_newly_reachable_required_question_must_be_answered(
        self, client, db, td_user, td_tournament
    ):
        form, branch, followup = self._branching_form(db, td_user, td_tournament)
        login(client, "td@test.com", "tdpass")
        assert (
            client.post(
                f"/forms/{form.id}/responses/",
                json={"answers": [{"field_id": branch.id, "value": "opt_1"}]},
            ).status_code
            == 200
        )

        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": branch.id, "value": "opt_2"}]},
        )
        assert res.status_code == 400
        assert "followup" in res.json()["detail"]

        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={
                "answers": [
                    {"field_id": branch.id, "value": "opt_2"},
                    {"field_id": followup.id, "value": "details"},
                ]
            },
        )
        assert res.status_code == 200, res.json()

    def test_stored_answers_count_toward_required(self, client, db, td_user, td_tournament):
        """The stored select answer is a snapshot dict; it has to be read back
        as its option_id or the branch would look unanswered."""
        form, branch, followup = self._branching_form(db, td_user, td_tournament)
        login(client, "td@test.com", "tdpass")
        assert (
            client.post(
                f"/forms/{form.id}/responses/",
                json={
                    "answers": [
                        {"field_id": branch.id, "value": "opt_2"},
                        {"field_id": followup.id, "value": "first"},
                    ]
                },
            ).status_code
            == 200
        )

        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": followup.id, "value": "second"}]},
        )
        assert res.status_code == 200, res.json()

    def test_completed_onboarding_form_stays_reachable(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament, status="published", allow_response_edits=True)
        field = _make_field(
            db,
            form,
            field_key="color",
            question_type="short_text",
            config={"required": False, "max_length": 50},
        )
        db.add(
            TournamentForm(
                form_id=form.id, tournament_id=td_tournament.id, is_onboarding=True, order=1
            )
        )
        db.commit()
        login(client, "other@test.com", "otherpass")
        assert (
            client.post(
                f"/forms/{form.id}/responses/",
                json={"answers": [{"field_id": field.id, "value": "red"}]},
            ).status_code
            == 200
        )

        # No longer their next step — it used to 403 from here on.
        assert client.get(f"/forms/{form.id}/").status_code == 200
        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": field.id, "value": "blue"}]},
        )
        assert res.status_code == 200, res.json()


class TestSubmitResponse:
    def test_first_submission_creates_response(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(db, form, field_key="color")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_1"]}]},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["form_id"] == form.id
        membership = (
            db.query(TournamentMembership)
            .filter_by(tournament_id=td_tournament.id, user_id=td_user.id)
            .one()
        )
        assert data["membership_id"] == membership.id
        assert data["user_id"] is None
        assert len(data["answers"]) == 1
        assert data["answers"][0]["value"] == ["opt_1"]

    def test_second_submission_rejected(self, client, db, td_user, td_tournament):
        """POST creates; it no longer resubmits. Editing goes through PATCH."""
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(db, form, field_key="color")
        db.commit()
        login(client, "td@test.com", "tdpass")

        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_1"]}]},
        )
        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_2"]}]},
        )

        assert res.status_code == 409
        assert db.query(FormResponse).filter(FormResponse.form_id == form.id).count() == 1
        answer = (
            db.query(FormAnswer).join(FormResponse).filter(FormResponse.form_id == form.id).one()
        )
        assert answer.value == ["opt_1"]

    def test_invalid_field_id_rejected(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": "nonexistent12", "value": "x"}]},
        )
        assert res.status_code == 400

    def test_non_member_forbidden(self, client, db, td_user, td_tournament, other_user):
        form = _make_form(db, td_user, td_tournament, status="published")
        db.commit()
        login(client, "other@test.com", "otherpass")
        res = client.post(f"/forms/{form.id}/responses/", json={"answers": []})
        assert res.status_code == 404

    def test_site_admin_without_membership_cannot_respond(
        self, client, db, td_user, td_tournament, admin_user
    ):
        """An admin can open any form, but a tournament response belongs to a
        membership, so there's nothing to attach theirs to."""
        form = _make_form(db, td_user, td_tournament, status="published")
        form.allow_response_edits = True
        db.commit()
        login(client, "admin@test.com", "adminpass")

        submit = client.post(f"/forms/{form.id}/responses/", json={"answers": []})
        patch = client.patch(f"/forms/{form.id}/responses/me/", json={"answers": []})

        assert submit.status_code == 403
        assert patch.status_code == 403
        assert client.get(f"/forms/{form.id}/responses/me/").status_code == 404
        assert db.query(FormResponse).filter_by(form_id=form.id).count() == 0

    def test_draft_form_rejects_submission(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)  # draft by default
        field = _make_field(db, form, field_key="color")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_1"]}]},
        )
        assert res.status_code == 409

    def test_archived_form_rejects_submission(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="archived")
        field = _make_field(db, form, field_key="color")
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_1"]}]},
        )
        assert res.status_code == 409


def test_pending_member_cant_respond_until_they_accept(
    client, db, td_user, td_tournament, other_user
):
    grant_role(db, td_tournament, other_user, "Runner").accepted_at = None
    form = _make_form(db, td_user, td_tournament, status="published", allow_response_edits=True)
    field = _make_field(db, form, question_type="short_text", config={"required": False})
    answered = _make_form(db, td_user, td_tournament, status="published", allow_response_edits=True)
    answered_field = _make_field(
        db, answered, question_type="short_text", config={"required": False}
    )
    db.add_all(
        TournamentForm(form_id=f.id, tournament_id=td_tournament.id) for f in (form, answered)
    )
    db.add(form_response(db, answered, other_user.id))
    db.commit()
    login(client, "other@test.com", "otherpass")

    submit = partial(
        client.post,
        f"/forms/{form.id}/responses/",
        json={"answers": [{"field_id": field.id, "value": "blue"}]},
    )
    edit = partial(
        client.patch,
        f"/forms/{answered.id}/responses/me/",
        json={"answers": [{"field_id": answered_field.id, "value": "blue"}]},
    )
    for write in (submit, edit):
        res = write()
        assert res.status_code == 403
        assert res.json()["detail"].startswith("Accept your invitation")
    # What they already have stays readable.
    assert client.get(f"/forms/{answered.id}/responses/me/").status_code == 200

    accept = client.post(f"/tournaments/{td_tournament.id}/members/me/accept/", json={})
    assert accept.status_code == 200
    assert (submit().status_code, edit().status_code) == (200, 200)


class TestAnswerSnapshotting:
    """A select-type answer stores a {option_id, value, label} snapshot at
    submission time, not a bare option_id — so a later edit to the option's
    value/label doesn't retroactively change how a past answer displays."""

    def test_multi_select_answer_stores_value_label_snapshot(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(
            db,
            td_user,
            td_tournament,
            status="published",
        )
        field = _make_field(
            db,
            form,
            field_key="topics",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_red", "value": "red", "label": "Red"},
                    {"option_id": "opt_blue", "value": "blue", "label": "Blue"},
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_red"]}]},
        )
        assert res.status_code == 200
        assert res.json()["answers"][0]["value"] == [
            {"option_id": "opt_red", "value": "red", "label": "Red"}
        ]

    def test_snapshot_survives_later_value_rename(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        field = _make_field(
            db,
            form,
            field_key="topics",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_red", "value": "red", "label": "Red"}],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        client.patch(f"/forms/{form.id}/", json={"status": "published"})

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_red"]}]},
        )
        response_id = res.json()["id"]

        client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "label": "Topics",
                        "question_type": "multi_select_checkbox",
                        "config": {
                            "required": False,
                            "options": [
                                {"option_id": "opt_red", "value": "crimson", "label": "Crimson"}
                            ],
                        },
                    },
                ]
            },
        )

        answer = db.query(FormAnswer).filter(FormAnswer.response_id == response_id).one()
        # Old answer still reads "Red" even though the option is now "Crimson".
        assert answer.value == [{"option_id": "opt_red", "value": "red", "label": "Red"}]

    def test_availability_answer_stores_snapshot(self, client, db, td_user, td_tournament):
        track_id = primary_track_id(db, td_tournament.id)
        shift = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=track_id,
            label="Morning",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        db.add(shift)
        db.flush()
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"availability_{track_id}",
            question_type="single_select_radio",
            config={
                "required": False,
                "options": [{"option_id": "opt_morning", "value": [shift.id], "label": "Morning"}],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_morning"}]},
        )
        assert res.status_code == 200, res.json()

        answer = db.query(FormAnswer).filter(FormAnswer.field_id == field.id).one()
        assert answer.value == {"option_id": "opt_morning", "value": [shift.id], "label": "Morning"}
        # Write-through still reads the picked option, not the copy.
        assert db.query(TournamentMembershipAvailability).count() == 1


# ---------------------------------------------------------------------------
# Write-through — availability/lunch reserved-key answers syncing into their
# structural tables (app/core/form/write_through.py), tournament-owned forms
# only. See tests/core/test_form_write_through.py for the diff-sync logic
# itself; this covers the route wiring.
# ---------------------------------------------------------------------------


class TestOtherOption:
    """An is_other option takes the respondent's typed text as the answer."""

    OPTIONS = [
        {"option_id": "opt_red", "value": "red", "label": "Red"},
        {"option_id": "opt_other", "value": "Other", "label": "Other", "is_other": True},
    ]

    def _form(self, db, td_user, td_tournament, question_type="single_select_radio", **config):
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            question_type=question_type,
            config={"required": True, "options": self.OPTIONS, **config},
        )
        db.commit()
        return form, field

    def _submit(self, client, form, field, value):
        return client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": value}]},
        )

    def test_typed_text_is_stored_as_the_answer(self, client, db, td_user, td_tournament):
        form, field = self._form(db, td_user, td_tournament, question_type="multi_select_checkbox")
        login(client, "td@test.com", "tdpass")

        res = self._submit(
            client, form, field, ["opt_red", {"option_id": "opt_other", "text": " Teal "}]
        )
        assert res.status_code == 200, res.json()
        assert res.json()["answers"][0]["value"] == [
            {"option_id": "opt_red", "value": "red", "label": "Red"},
            {"option_id": "opt_other", "value": "Teal", "label": "Other", "text": "Teal"},
        ]

    def test_checkbox_takes_several_other_entries(self, client, db, td_user, td_tournament):
        form, field = self._form(db, td_user, td_tournament, question_type="multi_select_checkbox")
        login(client, "td@test.com", "tdpass")

        res = self._submit(
            client,
            form,
            field,
            [
                {"option_id": "opt_other", "text": "Teal"},
                {"option_id": "opt_other", "text": "Gold"},
            ],
        )
        assert res.status_code == 200, res.json()
        assert [item["text"] for item in res.json()["answers"][0]["value"]] == ["Teal", "Gold"]

    @pytest.mark.parametrize(
        "value",
        [
            {"option_id": "opt_other", "text": "  "},
            "opt_other",
            {"option_id": "opt_red", "text": "Teal"},
        ],
    )
    def test_other_without_text_or_text_on_a_regular_option_rejected(
        self, client, db, td_user, td_tournament, value
    ):
        form, field = self._form(db, td_user, td_tournament)
        login(client, "td@test.com", "tdpass")

        res = self._submit(client, form, field, value)
        assert res.status_code == 400
        assert "Other" in res.json()["detail"]

    def test_other_follows_its_branch(self, client, db, td_user, td_tournament):
        form, field = self._form(db, td_user, td_tournament)
        _make_field(
            db, form, order=2, field_key="skipped", config={**field.config, "required": True}
        )
        last = _make_field(db, form, order=3, field_key="last")
        field.config = {
            "required": True,
            "options": [
                self.OPTIONS[0],
                {**self.OPTIONS[1], "next_field_id": last.id},
            ],
        }
        db.commit()
        login(client, "td@test.com", "tdpass")

        # `skipped` is required, so a 200 means Other's jump took the walk past it.
        res = self._submit(client, form, field, {"option_id": "opt_other", "text": "Teal"})
        assert res.status_code == 200, res.json()
        assert {a["field_id"] for a in res.json()["answers"]} == {field.id}

    def test_patch_replays_a_stored_other_answer(self, client, db, td_user, td_tournament):
        form, field = self._form(db, td_user, td_tournament)
        form.allow_response_edits = True
        second = _make_field(db, form, order=2, field_key="second")
        db.commit()
        login(client, "td@test.com", "tdpass")
        submitted = self._submit(client, form, field, {"option_id": "opt_other", "text": "Teal"})
        assert submitted.status_code == 200, submitted.json()

        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": second.id, "value": "opt_2"}]},
        )
        assert res.status_code == 200, res.json()

    def test_preset_field_cannot_have_other(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")
        track_id = primary_track_id(db, td_tournament.id)

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "label": "Lunch",
                        "field_key": f"lunch_{track_id}_main",
                        "question_type": "single_select_radio",
                        "config": {"required": False, "options": self.OPTIONS},
                    }
                ]
            },
        )
        assert res.status_code == 422
        assert "Other" in res.json()["detail"]


class TestWriteThroughOnSubmit:
    def test_availability_write_through_on_tournament_form(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament, status="published")
        shift = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Saturday",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=8),
        )
        db.add(shift)
        db.flush()
        field = _make_field(
            db,
            form,
            field_key=f"availability_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [
                    {"option_id": f"opt_{shift.id}", "value": [shift.id], "label": shift.label}
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": [f"opt_{shift.id}"]}]},
        )
        assert res.status_code == 200

        membership = (
            db.query(TournamentMembership)
            .filter(
                TournamentMembership.user_id == td_user.id,
                TournamentMembership.tournament_id == td_tournament.id,
            )
            .first()
        )
        rows = (
            db.query(TournamentMembershipAvailability)
            .filter(TournamentMembershipAvailability.membership_id == membership.id)
            .all()
        )
        assert [row.tournament_shift_id for row in rows] == [shift.id]

    def _shift_ids(self, db, membership_id):
        return {
            row.tournament_shift_id
            for row in db.query(TournamentMembershipAvailability)
            .filter(TournamentMembershipAvailability.membership_id == membership_id)
            .all()
        }

    def _membership_id(self, db, user, tournament):
        return (
            db.query(TournamentMembership)
            .filter(
                TournamentMembership.user_id == user.id,
                TournamentMembership.tournament_id == tournament.id,
            )
            .first()
            .id
        )

    def test_grouped_availability_option_writes_one_row_per_shift(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament, status="published")
        morning = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Morning",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        afternoon = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Afternoon",
            start=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=8),
        )
        db.add_all([morning, afternoon])
        db.flush()
        field = _make_field(
            db,
            form,
            field_key=f"availability_{primary_track_id(db, td_tournament.id)}",
            question_type="single_select_radio",
            config={
                "required": False,
                "options": [
                    {
                        "option_id": "opt_all_day",
                        "value": [morning.id, afternoon.id],
                        "label": "All Day",
                    }
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_all_day"}]},
        )
        assert res.status_code == 200

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._shift_ids(db, membership_id) == {morning.id, afternoon.id}

    def test_opted_in_availability_option_still_writes_its_shifts(
        self, client, db, td_user, td_tournament
    ):
        """With track_status_enabled, an availability option's shift ids move
        under a `shift_ids` key instead of being `value` itself. Reading them
        off `value` directly iterated the dict's keys and fed the strings
        "shift_ids"/"track_statuses" into the shift set."""
        form = _make_form(db, td_user, td_tournament, status="published")
        shift = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Morning",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        db.add(shift)
        db.flush()
        track_id = primary_track_id(db, td_tournament.id)
        field = _make_field(
            db,
            form,
            field_key=f"availability_{track_id}",
            question_type="single_select_radio",
            config={
                "required": False,
                "track_status_enabled": True,
                "options": [
                    {
                        "option_id": "opt_morning",
                        "label": "Morning",
                        "value": {
                            "shift_ids": [shift.id],
                            "track_statuses": [{"id": track_id, "status": "confirmed"}],
                        },
                    }
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_morning"}]},
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._shift_ids(db, membership_id) == {shift.id}

    def test_overlapping_selected_options_dedupe_shared_shift(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament, status="published")
        morning = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Morning",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        afternoon = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Afternoon",
            start=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=8),
        )
        db.add_all([morning, afternoon])
        db.flush()
        field = _make_field(
            db,
            form,
            field_key=f"availability_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_morning", "value": [morning.id], "label": "Morning"},
                    {
                        "option_id": "opt_all_day",
                        "value": [morning.id, afternoon.id],
                        "label": "All Day",
                    },
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_morning", "opt_all_day"]}]},
        )
        assert res.status_code == 200

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._shift_ids(db, membership_id) == {morning.id, afternoon.id}

    def _track(self, db, tournament, name="Test Writing"):
        track = TournamentTrack(tournament_id=tournament.id, name=name)
        db.add(track)
        db.flush()
        return track

    def _track_status(self, db, membership_id, track_id):
        row = (
            db.query(TournamentMembershipTrackStatus)
            .filter(
                TournamentMembershipTrackStatus.membership_id == membership_id,
                TournamentMembershipTrackStatus.track_id == track_id,
            )
            .one_or_none()
        )
        return row.status if row else None

    def _track_field(
        self, db, form, track, *, order=1, field_key="track_status_interest", statuses=None
    ):
        """A track_status_* question: "Yes" assigns the given statuses, "No"
        assigns nothing."""
        return _make_field(
            db,
            form,
            order=order,
            field_key=field_key,
            question_type="single_select_radio",
            config={
                "required": True,
                "options": [
                    {
                        "option_id": "opt_yes",
                        "label": "Yes",
                        "value": statuses
                        if statuses is not None
                        else [{"id": track.id, "status": "interested"}],
                    },
                    {"option_id": "opt_no", "label": "No", "value": []},
                ],
            },
        )

    def test_track_status_write_through_on_submit(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        track = self._track(db, td_tournament)
        field = self._track_field(
            db, form, track, statuses=[{"id": track.id, "status": "confirmed"}]
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_yes"}]},
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._track_status(db, membership_id, track.id) == "confirmed"

    def test_selecting_an_option_with_no_assignments_writes_nothing(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament, status="published")
        track = self._track(db, td_tournament)
        field = self._track_field(db, form, track)
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_no"}]},
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._track_status(db, membership_id, track.id) is None

    def test_later_field_wins_when_two_name_the_same_track(
        self, client, db, td_user, td_tournament
    ):
        """Document order decides intent — the second question's answer is the
        one the respondent gave last."""
        form = _make_form(db, td_user, td_tournament, status="published")
        track = self._track(db, td_tournament)
        first = self._track_field(
            db,
            form,
            track,
            order=1,
            field_key="track_status_first",
            statuses=[{"id": track.id, "status": "declined"}],
        )
        second = self._track_field(
            db,
            form,
            track,
            order=2,
            field_key="track_status_second",
            statuses=[{"id": track.id, "status": "confirmed"}],
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={
                "answers": [
                    {"field_id": first.id, "value": "opt_yes"},
                    {"field_id": second.id, "value": "opt_yes"},
                ]
            },
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._track_status(db, membership_id, track.id) == "confirmed"

    def test_patch_does_not_refire_an_unpatched_field(self, client, db, td_user, td_tournament):
        """Track status is last-write-wins with no idempotent diff, so a PATCH
        must only write for the fields it actually carried. The unpatched
        field here would re-assert `confirmed` over the patched `declined`."""
        form = _make_form(db, td_user, td_tournament, status="published")
        track = self._track(db, td_tournament)
        stale = self._track_field(
            db,
            form,
            track,
            order=1,
            field_key="track_status_stale",
            statuses=[{"id": track.id, "status": "confirmed"}],
        )
        patched = self._track_field(
            db,
            form,
            track,
            order=2,
            field_key="track_status_patched",
            statuses=[{"id": track.id, "status": "declined"}],
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        client.post(
            f"/forms/{form.id}/responses/",
            json={
                "answers": [
                    {"field_id": stale.id, "value": "opt_yes"},
                    {"field_id": patched.id, "value": "opt_no"},
                ]
            },
        )
        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._track_status(db, membership_id, track.id) == "confirmed"

        self._allow_edits(db, form)
        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": patched.id, "value": "opt_yes"}]},
        )
        assert res.status_code == 200, res.json()

        assert self._track_status(db, membership_id, track.id) == "declined"

    def test_opted_in_availability_writes_shifts_and_statuses(
        self, client, db, td_user, td_tournament
    ):
        """One field, both targets — the track opt-in doesn't displace the
        availability write-through."""
        form = _make_form(db, td_user, td_tournament, status="published")
        shift = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Morning",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        db.add(shift)
        db.flush()
        # An option can move tracks besides the one in its own key.
        track_id = primary_track_id(db, td_tournament.id)
        other = self._track(db, td_tournament)
        field = _make_field(
            db,
            form,
            field_key=f"availability_{track_id}",
            question_type="single_select_radio",
            config={
                "required": False,
                "track_status_enabled": True,
                "options": [
                    {
                        "option_id": "opt_morning",
                        "label": "Morning",
                        "value": {
                            "shift_ids": [shift.id],
                            "track_statuses": [
                                {"id": track_id, "status": "confirmed"},
                                {"id": other.id, "status": "interested"},
                            ],
                        },
                    }
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_morning"}]},
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._shift_ids(db, membership_id) == {shift.id}
        assert self._track_status(db, membership_id, track_id) == "confirmed"
        assert self._track_status(db, membership_id, other.id) == "interested"

    def _allow_edits(self, db, form):
        form.allow_response_edits = True
        db.commit()

    def test_deselecting_option_keeps_shift_still_covered_by_another(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament, status="published")
        morning = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Morning",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        afternoon = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Afternoon",
            start=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=8),
        )
        db.add_all([morning, afternoon])
        db.flush()
        field = _make_field(
            db,
            form,
            field_key=f"availability_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_morning", "value": [morning.id], "label": "Morning"},
                    {
                        "option_id": "opt_all_day",
                        "value": [morning.id, afternoon.id],
                        "label": "All Day",
                    },
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_morning", "opt_all_day"]}]},
        )
        # Deselect "All Day" — "Morning" alone still covers the morning shift.
        self._allow_edits(db, form)
        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": field.id, "value": ["opt_morning"]}]},
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._shift_ids(db, membership_id) == {morning.id}

    def test_availability_across_two_forms_both_persist(self, client, db, td_user, td_tournament):
        """Every availability question feeds one shared pool, so answering a
        Sunday form must not disturb the Saturday availability a different
        form collected. Write-through is bounded by the days a submission
        actually asked about."""
        track_one = primary_track_id(db, td_tournament.id)
        track_two = _second_track(db, td_tournament).id
        saturday = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=track_one,
            label="Saturday",
            start=datetime(2026, 3, 14, tzinfo=UTC),
            end=datetime(2026, 3, 14, tzinfo=UTC) + timedelta(hours=4),
        )
        sunday = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=track_two,
            label="Sunday",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        db.add_all([saturday, sunday])
        db.flush()

        form_sat = _make_form(db, td_user, td_tournament, name="Saturday form", status="published")
        field_sat = _make_field(
            db,
            form_sat,
            field_key=f"availability_{track_one}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_sat", "value": [saturday.id], "label": "Saturday"}],
            },
        )
        form_sun = _make_form(db, td_user, td_tournament, name="Sunday form", status="published")
        field_sun = _make_field(
            db,
            form_sun,
            field_key=f"availability_{track_two}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_sun", "value": [sunday.id], "label": "Sunday"}],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form_sat.id}/responses/",
            json={"answers": [{"field_id": field_sat.id, "value": ["opt_sat"]}]},
        )
        assert res.status_code == 200, res.json()
        res = client.post(
            f"/forms/{form_sun.id}/responses/",
            json={"answers": [{"field_id": field_sun.id, "value": ["opt_sun"]}]},
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._shift_ids(db, membership_id) == {saturday.id, sunday.id}

    def test_regrouping_an_option_still_releases_its_old_shift(
        self, client, db, td_user, td_tournament
    ):
        """The TD drops a shift out of an option. A member who re-answers must
        actually lose it — if ownership came from the options' current
        contents, that shift would belong to nothing and linger forever."""
        one = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Early",
            start=datetime(2026, 3, 15, 8, tzinfo=UTC),
            end=datetime(2026, 3, 15, 10, tzinfo=UTC),
        )
        two = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Mid",
            start=datetime(2026, 3, 15, 10, tzinfo=UTC),
            end=datetime(2026, 3, 15, 12, tzinfo=UTC),
        )
        db.add_all([one, two])
        db.flush()
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"availability_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_morning", "value": [one.id, two.id], "label": "Morning"},
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_morning"]}]},
        )
        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._shift_ids(db, membership_id) == {one.id, two.id}

        # Morning now covers only the later shift.
        field.config = {
            "required": False,
            "options": [
                {"option_id": "opt_morning", "value": [two.id], "label": "Morning"},
            ],
        }
        flag_modified(field, "config")
        self._allow_edits(db, form)

        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": field.id, "value": ["opt_morning"]}]},
        )
        assert res.status_code == 200, res.json()
        assert self._shift_ids(db, membership_id) == {two.id}

    def test_two_availability_fields_disjoint_selections_both_persist(
        self, client, db, td_user, td_tournament
    ):
        saturday = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=_second_track(db, td_tournament).id,
            label="Saturday",
            start=datetime(2026, 3, 14, tzinfo=UTC),
            end=datetime(2026, 3, 14, tzinfo=UTC) + timedelta(hours=4),
        )
        sunday = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Sunday",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        db.add_all([saturday, sunday])
        db.flush()
        form = _make_form(db, td_user, td_tournament, status="published")
        field_sat = _make_field(
            db,
            form,
            field_key=f"availability_{saturday.track_id}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_sat", "value": [saturday.id], "label": "Saturday"}],
            },
        )
        field_sun = _make_field(
            db,
            form,
            field_key=f"availability_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_sun", "value": [sunday.id], "label": "Sunday"}],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={
                "answers": [
                    {"field_id": field_sat.id, "value": ["opt_sat"]},
                    {"field_id": field_sun.id, "value": ["opt_sun"]},
                ]
            },
        )
        assert res.status_code == 200

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._shift_ids(db, membership_id) == {saturday.id, sunday.id}

    def test_two_availability_fields_overlapping_selections_dedupe(
        self, client, db, td_user, td_tournament
    ):
        shared = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Shared",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        db.add(shared)
        db.flush()
        form = _make_form(db, td_user, td_tournament, status="published")
        # Two questions covering the same track — which is what the optional
        # suffix is for, since field_key is unique per tournament.
        field_a = _make_field(
            db,
            form,
            field_key=f"availability_{shared.track_id}_judges",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_a", "value": [shared.id], "label": "Shared"}],
            },
        )
        field_b = _make_field(
            db,
            form,
            field_key=f"availability_{shared.track_id}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_b", "value": [shared.id], "label": "Shared"}],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={
                "answers": [
                    {"field_id": field_a.id, "value": ["opt_a"]},
                    {"field_id": field_b.id, "value": ["opt_b"]},
                ]
            },
        )
        assert res.status_code == 200

        membership_id = self._membership_id(db, td_user, td_tournament)
        rows = (
            db.query(TournamentMembershipAvailability)
            .filter(TournamentMembershipAvailability.membership_id == membership_id)
            .all()
        )
        assert [row.tournament_shift_id for row in rows] == [shared.id]

    def test_blanking_one_of_two_availability_fields_only_clears_its_own_shifts(
        self, client, db, td_user, td_tournament
    ):
        saturday = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=_second_track(db, td_tournament).id,
            label="Saturday",
            start=datetime(2026, 3, 14, tzinfo=UTC),
            end=datetime(2026, 3, 14, tzinfo=UTC) + timedelta(hours=4),
        )
        sunday = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Sunday",
            start=datetime(2026, 3, 15, tzinfo=UTC),
            end=datetime(2026, 3, 15, tzinfo=UTC) + timedelta(hours=4),
        )
        db.add_all([saturday, sunday])
        db.flush()
        form = _make_form(db, td_user, td_tournament, status="published")
        field_sat = _make_field(
            db,
            form,
            field_key=f"availability_{saturday.track_id}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_sat", "value": [saturday.id], "label": "Saturday"}],
            },
        )
        field_sun = _make_field(
            db,
            form,
            field_key=f"availability_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_sun", "value": [sunday.id], "label": "Sunday"}],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        client.post(
            f"/forms/{form.id}/responses/",
            json={
                "answers": [
                    {"field_id": field_sat.id, "value": ["opt_sat"]},
                    {"field_id": field_sun.id, "value": ["opt_sun"]},
                ]
            },
        )
        # Blank the Saturday field — Sunday's shift should survive untouched,
        # even though write-through recomputes the union across both fields.
        self._allow_edits(db, form)
        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={
                "answers": [
                    {"field_id": field_sat.id, "value": []},
                ]
            },
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        assert self._shift_ids(db, membership_id) == {sunday.id}

    def test_lunch_write_through_on_tournament_form(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"lunch_{primary_track_id(db, td_tournament.id)}_protein",
            question_type="single_select_radio",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_chicken", "value": "chicken", "label": "Chicken"},
                    {"option_id": "opt_tofu", "value": "tofu", "label": "Tofu"},
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_chicken"}]},
        )
        assert res.status_code == 200

        membership = (
            db.query(TournamentMembership)
            .filter(
                TournamentMembership.user_id == td_user.id,
                TournamentMembership.tournament_id == td_tournament.id,
            )
            .first()
        )
        rows = (
            db.query(TournamentMembershipLunch)
            .filter(TournamentMembershipLunch.membership_id == membership.id)
            .all()
        )
        assert len(rows) == 1
        assert rows[0].value == "chicken"
        assert rows[0].label == "Chicken"
        assert rows[0].category == "protein"
        assert rows[0].track_id == primary_track_id(db, td_tournament.id)

    def test_key_change_to_lunch_does_not_replay_existing_answers(
        self, client, db, td_user, td_tournament
    ):
        """Write-through only runs forward, lunch included."""
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key="special_requests",
            question_type="short_text",
            config={"required": False},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "Vegan cheese only"}]},
        )

        res = client.put(
            f"/forms/{form.id}/fields/",
            json={
                "fields": [
                    {
                        "id": field.id,
                        "field_key": f"lunch_{primary_track_id(db, td_tournament.id)}_special_requests",
                        "label": "Special requests",
                        "question_type": "short_text",
                        "config": {"required": False, "max_length": 200},
                    }
                ]
            },
        )

        assert res.status_code == 200, res.json()
        assert db.query(TournamentMembershipLunch).count() == 0

    def test_lunch_free_text_write_through_on_tournament_form(
        self, client, db, td_user, td_tournament
    ):
        """A short_text lunch question writes its typed answer through as the
        row's value/label — there's no option to resolve."""
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"lunch_{primary_track_id(db, td_tournament.id)}_special_requests",
            question_type="short_text",
            config={"required": False},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "Vegan cheese only"}]},
        )
        assert res.status_code == 200, res.json()

        membership = (
            db.query(TournamentMembership)
            .filter(
                TournamentMembership.user_id == td_user.id,
                TournamentMembership.tournament_id == td_tournament.id,
            )
            .first()
        )
        rows = (
            db.query(TournamentMembershipLunch)
            .filter(TournamentMembershipLunch.membership_id == membership.id)
            .all()
        )
        assert len(rows) == 1
        assert rows[0].value == "Vegan cheese only"
        assert rows[0].category == "special_requests"
        assert rows[0].track_id == primary_track_id(db, td_tournament.id)

    def test_lunch_free_text_longer_than_the_old_column_limit(
        self, client, db, td_user, td_tournament
    ):
        """value/label are Text, not VARCHAR(64)/(255) — a long_text answer
        that would have blown the old limits stores intact."""
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"lunch_{primary_track_id(db, td_tournament.id)}_notes",
            question_type="long_text",
            config={"required": False},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        answer = "No dairy. " * 40  # 400 chars

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": answer}]},
        )
        assert res.status_code == 200, res.json()

        row = (
            db.query(TournamentMembershipLunch)
            .filter(TournamentMembershipLunch.category == "notes")
            .one()
        )
        assert row.value == answer.strip()

    def test_lunch_free_text_blank_answer_writes_no_row(self, client, db, td_user, td_tournament):
        """A whitespace-only answer stores nothing, so a skipped question
        reads the same as one that was never asked."""
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"lunch_{primary_track_id(db, td_tournament.id)}_special_requests",
            question_type="short_text",
            config={"required": False},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "   "}]},
        )
        assert res.status_code == 200, res.json()

        assert (
            db.query(TournamentMembershipLunch)
            .filter(TournamentMembershipLunch.category == "special_requests")
            .count()
            == 0
        )

    def test_event_preference_write_through_ranked_choice(self, client, db, td_user, td_tournament):
        e1 = _make_event(db, td_tournament, "Anatomy")
        e2 = _make_event(db, td_tournament, "Astronomy")
        db.commit()
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"event_preference_{primary_track_id(db, td_tournament.id)}",
            question_type="ranked_choice",
            config={
                "required": False,
                "ranks": 2,
                "options": [
                    {"option_id": "opt_e1", "value": [e1.id], "label": "Anatomy"},
                    {"option_id": "opt_e2", "value": [e2.id], "label": "Astronomy"},
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": {"1": "opt_e1", "2": "opt_e2"}}]},
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        rows = {
            row.tournament_event_id: row.rank
            for row in db.query(TournamentMembershipEventPreference)
            .filter(TournamentMembershipEventPreference.membership_id == membership_id)
            .all()
        }
        assert rows == {e1.id: 1, e2.id: 2}

    def test_event_preference_write_through_checkbox_grouped_events(
        self, client, db, td_user, td_tournament
    ):
        e1 = _make_event(db, td_tournament, "Anatomy")
        e2 = _make_event(db, td_tournament, "Astronomy")
        db.commit()
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db,
            form,
            field_key=f"event_preference_{_second_track(db, td_tournament).id}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_life", "value": [e1.id, e2.id], "label": "Life Science"}
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_life"]}]},
        )
        assert res.status_code == 200, res.json()

        membership_id = self._membership_id(db, td_user, td_tournament)
        rows = (
            db.query(TournamentMembershipEventPreference)
            .filter(TournamentMembershipEventPreference.membership_id == membership_id)
            .all()
        )
        assert {row.tournament_event_id for row in rows} == {e1.id, e2.id}
        assert all(row.rank is None for row in rows)

    def test_event_preference_patch_clears_selection_and_preserves_other_key(
        self, client, db, td_user, td_tournament
    ):
        e1 = _make_event(db, td_tournament, "Anatomy")
        e2 = _make_event(db, td_tournament, "Astronomy")
        db.commit()
        form = _make_form(db, td_user, td_tournament, status="published")
        morning = _make_field(
            db,
            form,
            field_key=f"event_preference_{primary_track_id(db, td_tournament.id)}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_e1", "value": [e1.id], "label": "Anatomy"}],
            },
        )
        afternoon = _make_field(
            db,
            form,
            order=2,
            field_key=f"event_preference_{_second_track(db, td_tournament).id}",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [{"option_id": "opt_e2", "value": [e2.id], "label": "Astronomy"}],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={
                "answers": [
                    {"field_id": morning.id, "value": ["opt_e1"]},
                    {"field_id": afternoon.id, "value": ["opt_e2"]},
                ]
            },
        )
        assert res.status_code == 200, res.json()
        membership_id = self._membership_id(db, td_user, td_tournament)

        self._allow_edits(db, form)
        res = client.patch(
            f"/forms/{form.id}/responses/me/",
            json={"answers": [{"field_id": morning.id, "value": []}]},
        )
        assert res.status_code == 200, res.json()

        rows = (
            db.query(TournamentMembershipEventPreference)
            .filter(TournamentMembershipEventPreference.membership_id == membership_id)
            .all()
        )
        assert {row.tournament_event_id for row in rows} == {e2.id}

    def test_event_preference_answer_on_chapter_form_saves_but_does_not_write_through(
        self, client, db, td_user, chapter
    ):
        form = _make_chapter_form(db, td_user, chapter, status="published")
        field = _make_field(
            db,
            form,
            field_key="event_preference_1",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_1", "value": ["not_a_real_event_id"], "label": "Whenever"}
                ],
            },
        )
        db.commit()
        _chapter_lead(db, chapter)
        login(client, "chapterlead@test.com", "LeadPass123!")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_1"]}]},
        )
        assert res.status_code == 200
        assert db.query(TournamentMembershipEventPreference).count() == 0

    def test_availability_answer_on_chapter_form_saves_but_does_not_write_through(
        self, client, db, td_user, chapter
    ):
        form = _make_chapter_form(db, td_user, chapter, status="published")
        field = _make_field(
            db,
            form,
            field_key="availability_1",
            question_type="multi_select_checkbox",
            config={
                "required": False,
                "options": [
                    {"option_id": "opt_1", "value": "not_a_real_shift_id", "label": "Whenever"}
                ],
            },
        )
        db.commit()
        _chapter_lead(db, chapter)
        login(client, "chapterlead@test.com", "LeadPass123!")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": ["opt_1"]}]},
        )
        assert res.status_code == 200
        assert res.json()["answers"][0]["value"] == [
            {"option_id": "opt_1", "value": "not_a_real_shift_id", "label": "Whenever"}
        ]
        assert db.query(TournamentMembershipAvailability).count() == 0

    def test_lunch_answer_on_chapter_form_saves_but_does_not_write_through(
        self, client, db, td_user, chapter
    ):
        form = _make_chapter_form(db, td_user, chapter, status="published")
        field = _make_field(
            db,
            form,
            field_key="lunch_1_protein",
            question_type="single_select_radio",
            config={
                "required": False,
                "options": [{"option_id": "opt_chicken", "value": "chicken", "label": "Chicken"}],
            },
        )
        db.commit()
        _chapter_lead(db, chapter)
        login(client, "chapterlead@test.com", "LeadPass123!")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_chicken"}]},
        )
        assert res.status_code == 200
        assert db.query(TournamentMembershipLunch).count() == 0


# ---------------------------------------------------------------------------
# GET /forms/{form_id}/responses/ and /responses/me/
# ---------------------------------------------------------------------------


class TestListAndMyResponses:
    def test_manager_can_list_responses(self, client, db, td_user, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament)
        db.add(form_response(db, form, other_user.id))
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get(f"/forms/{form.id}/responses/")
        assert res.status_code == 200
        assert len(res.json()) == 1

    def test_plain_member_cannot_list_responses(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "other@test.com", "otherpass")
        res = client.get(f"/forms/{form.id}/responses/")
        assert res.status_code == 403

    def test_me_returns_own_response(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        response = form_response(db, form, td_user.id)
        db.add(response)
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get(f"/forms/{form.id}/responses/me/")
        assert res.status_code == 200
        assert res.json()["membership_id"] == response.membership_id
        assert res.json()["user_id"] is None

    def test_me_404_when_no_response(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get(f"/forms/{form.id}/responses/me/")
        assert res.status_code == 404


class TestListResponsesRespondent:
    def test_includes_respondent_identity(self, client, db, td_user, td_tournament, other_user):
        membership = grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament)
        db.add(form_response(db, form, other_user.id))
        db.commit()
        login(client, "td@test.com", "tdpass")

        respondent = client.get(f"/forms/{form.id}/responses/").json()[0]["respondent"]
        assert respondent["user_id"] == other_user.id
        assert respondent["membership_id"] == membership.id
        assert respondent["email"] == other_user.email

    def test_pending_respondent_has_no_user_id(
        self, client, db, td_user, td_tournament, other_user
    ):
        membership = grant_role(db, td_tournament, other_user, "Runner")
        membership.accepted_at = None
        form = _make_form(db, td_user, td_tournament)
        db.add(form_response(db, form, other_user.id))
        db.commit()
        login(client, "td@test.com", "tdpass")

        respondent = client.get(f"/forms/{form.id}/responses/").json()[0]["respondent"]
        assert (respondent["user_id"], respondent["membership_id"]) == (None, membership.id)

    def test_me_has_no_respondent(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.add(form_response(db, form, td_user.id))
        db.commit()
        login(client, "td@test.com", "tdpass")
        assert "respondent" not in client.get(f"/forms/{form.id}/responses/me/").json()


# ---------------------------------------------------------------------------
# DELETE /forms/{form_id}/responses/{response_id}/
# ---------------------------------------------------------------------------


class TestDeleteResponse:
    def _response(self, db, td_user, td_tournament, other_user, **form_overrides):
        grant_role(db, td_tournament, other_user, "Runner")
        form = _make_form(db, td_user, td_tournament, **form_overrides)
        field = _make_field(
            db, form, field_key="color", question_type="short_text", config={"required": False}
        )
        response = form_response(db, form, other_user.id)
        db.add(response)
        db.flush()
        db.add(FormAnswer(response_id=response.id, field_id=field.id, value="blue"))
        db.commit()
        return form, response

    def test_manager_deletes_response_and_answers(
        self, client, db, td_user, td_tournament, other_user
    ):
        form, response = self._response(db, td_user, td_tournament, other_user, status="published")
        login(client, "td@test.com", "tdpass")

        assert client.delete(f"/forms/{form.id}/responses/{response.id}/").status_code == 204
        db.expire_all()
        assert db.query(FormResponse).filter(FormResponse.id == response.id).first() is None
        assert db.query(FormAnswer).filter(FormAnswer.response_id == response.id).count() == 0

    def test_draft_form_allowed(self, client, db, td_user, td_tournament, other_user):
        form, response = self._response(db, td_user, td_tournament, other_user, status="draft")
        login(client, "td@test.com", "tdpass")
        assert client.delete(f"/forms/{form.id}/responses/{response.id}/").status_code == 204

    def test_archived_form_blocked(self, client, db, td_user, td_tournament, other_user):
        form, response = self._response(db, td_user, td_tournament, other_user, status="archived")
        login(client, "td@test.com", "tdpass")
        assert client.delete(f"/forms/{form.id}/responses/{response.id}/").status_code == 409
        assert db.query(FormResponse).filter(FormResponse.id == response.id).first() is not None

    def test_plain_member_forbidden(self, client, db, td_user, td_tournament, other_user):
        form, response = self._response(db, td_user, td_tournament, other_user, status="published")
        login(client, "other@test.com", "otherpass")
        assert client.delete(f"/forms/{form.id}/responses/{response.id}/").status_code == 403

    def test_response_from_another_form_404(self, client, db, td_user, td_tournament, other_user):
        _, response = self._response(db, td_user, td_tournament, other_user, status="published")
        other_form = _make_form(db, td_user, td_tournament, name="Other")
        db.commit()
        login(client, "td@test.com", "tdpass")
        assert client.delete(f"/forms/{other_form.id}/responses/{response.id}/").status_code == 404

    def test_audited(self, client, db, td_user, td_tournament, other_user):
        from app.models.models import AuditLogEntry

        form, response = self._response(db, td_user, td_tournament, other_user, status="published")
        membership = (
            db.query(TournamentMembership)
            .filter(
                TournamentMembership.tournament_id == td_tournament.id,
                TournamentMembership.user_id == other_user.id,
            )
            .one()
        )
        login(client, "td@test.com", "tdpass")
        client.delete(f"/forms/{form.id}/responses/{response.id}/")

        entry = (
            db.query(AuditLogEntry).filter(AuditLogEntry.action == "form_response_deleted").one()
        )
        assert entry.actor_id == td_user.id
        assert entry.target_type == "membership"
        assert entry.target_id == membership.id
        expected_name = (
            f"{other_user.first_name or ''} {other_user.last_name or ''}".strip()
            or other_user.email
        )
        assert entry.extra_data == {
            "form_id": form.id,
            "form_name": form.name,
            "respondent_name": expected_name,
        }

    def test_write_through_kept(self, client, db, td_user, td_tournament, other_user):
        form, response = self._response(db, td_user, td_tournament, other_user, status="published")
        membership = (
            db.query(TournamentMembership)
            .filter(
                TournamentMembership.tournament_id == td_tournament.id,
                TournamentMembership.user_id == other_user.id,
            )
            .one()
        )
        now = datetime.now(UTC)
        shift = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=primary_track_id(db, td_tournament.id),
            label="Morning",
            start=now,
            end=now + timedelta(hours=2),
        )
        db.add(shift)
        db.flush()
        db.add(
            TournamentMembershipAvailability(
                membership_id=membership.id, tournament_shift_id=shift.id
            )
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        assert client.delete(f"/forms/{form.id}/responses/{response.id}/").status_code == 204
        assert (
            db.query(TournamentMembershipAvailability)
            .filter(
                TournamentMembershipAvailability.membership_id == membership.id,
            )
            .count()
            == 1
        )

    def test_onboarding_step_unonboards_member(
        self, client, db, td_user, td_tournament, other_user
    ):
        form, response = self._response(db, td_user, td_tournament, other_user, status="published")
        db.add(
            TournamentForm(
                form_id=form.id, tournament_id=td_tournament.id, is_onboarding=True, order=1
            )
        )
        membership = (
            db.query(TournamentMembership)
            .filter(
                TournamentMembership.tournament_id == td_tournament.id,
                TournamentMembership.user_id == other_user.id,
            )
            .one()
        )
        membership.onboarded_at = utcnow()
        db.commit()
        login(client, "td@test.com", "tdpass")

        assert client.delete(f"/forms/{form.id}/responses/{response.id}/").status_code == 204
        db.expire_all()
        assert (
            db.query(TournamentMembership)
            .filter(TournamentMembership.id == membership.id)
            .one()
            .onboarded_at
            is None
        )


# ---------------------------------------------------------------------------
# Submission-time required enforcement via branching reachability replay
# ---------------------------------------------------------------------------


class TestSubmissionReachabilityEnforcement:
    def test_submission_rejected_when_reachable_required_field_missing(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament, status="published")
        _make_field(
            db,
            form,
            order=1,
            field_key="required_field",
            question_type="short_text",
            config={"required": True, "max_length": 100},
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(f"/forms/{form.id}/responses/", json={"answers": []})
        assert res.status_code == 400

    def test_submission_accepted_when_branch_skips_required_field(
        self, client, db, td_user, td_tournament
    ):
        form = _make_form(db, td_user, td_tournament, status="published")
        _make_field(
            db,
            form,
            order=2,
            field_key="skipped",
            question_type="short_text",
            config={"required": True, "max_length": 100},
        )
        target = _make_field(
            db,
            form,
            order=3,
            field_key="target",
            question_type="short_text",
            config={"required": False, "max_length": 100},
        )
        branch_field = _make_field(
            db,
            form,
            order=1,
            field_key="branch",
            question_type="single_select_radio",
            config={
                "required": True,
                "options": [
                    {
                        "option_id": "opt_yes",
                        "value": "yes",
                        "label": "Yes",
                        "next_field_id": target.id,
                    },
                    {"option_id": "opt_no", "value": "no", "label": "No"},
                ],
            },
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": branch_field.id, "value": "opt_yes"}]},
        )
        assert res.status_code == 200


# ---------------------------------------------------------------------------
# Import forms
# ---------------------------------------------------------------------------


class TestImportForms:
    def _import_form(self, db, user, tournament):
        form = _make_form(db, user, tournament, kind="import", name="Interest form import")
        db.add(TournamentForm(form_id=form.id, tournament_id=tournament.id))
        db.commit()
        return form

    def test_only_imported_members_can_read_it(
        self, client, db, td_user, td_tournament, other_user
    ):
        form = self._import_form(db, td_user, td_tournament)
        membership = grant_role(db, td_tournament, other_user, "Runner")
        bystander = make_user(db, "bystander@test.com", password="MemberPass123!")
        grant_role(db, td_tournament, bystander, "Runner")
        db.add(FormResponse(form_id=form.id, membership_id=membership.id))
        db.commit()

        login(client, "other@test.com", "otherpass")
        assert client.get(f"/forms/{form.id}/").status_code == 200
        rows = {r["id"]: r for r in client.get(f"/tournaments/{td_tournament.id}/forms/me/").json()}
        assert (rows[form.id]["kind"], rows[form.id]["completed"], rows[form.id]["eligible"]) == (
            "import",
            True,
            False,
        )

        login(client, "bystander@test.com", "MemberPass123!")
        assert client.get(f"/forms/{form.id}/").status_code == 404
        assert form.id not in {
            r["id"] for r in client.get(f"/tournaments/{td_tournament.id}/forms/me/").json()
        }

        # Nobody is asked to fill it out, so the member flow preview leaves it out.
        login(client, "td@test.com", "tdpass")
        flow = client.get(
            f"/tournaments/{td_tournament.id}/forms/flow/?membership_id={membership.id}"
        ).json()
        assert form.id not in {step["form_id"] for step in flow["forms"]}

    def test_rejects_submission_publish_onboarding_and_prerequisites(
        self, client, db, td_user, td_tournament
    ):
        form = self._import_form(db, td_user, td_tournament)
        field = _make_field(db, form)
        db.commit()
        login(client, "td@test.com", "tdpass")

        submit = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "opt_1"}]},
        )
        assert submit.status_code == 409
        assert client.patch(f"/forms/{form.id}/", json={"status": "published"}).status_code == 409
        assert (
            client.post(
                f"/tournaments/{td_tournament.id}/onboarding-forms/", json={"form_id": form.id}
            ).status_code
            == 422
        )
        assert (
            client.patch(
                f"/tournaments/{td_tournament.id}/forms/{form.id}/prerequisites/",
                json={"roles": []},
            ).status_code
            == 422
        )
        assert db.query(FormResponse).filter_by(form_id=form.id).count() == 0

    @pytest.mark.parametrize(
        "entry",
        [
            _simple_entry(config={"required": True, "max_length": 100}),
            _simple_entry(
                question_type="single_select_dropdown",
                config={
                    "required": False,
                    "options": [
                        {"option_id": "opt_1", "value": "opt_1", "label": "Red"},
                        {
                            "option_id": "opt_2",
                            "value": "opt_2",
                            "label": "Blue",
                            "action": "submit_form",
                        },
                    ],
                },
            ),
        ],
        ids=["required", "branching"],
    )
    def test_fields_cant_be_required_or_branch(self, client, db, td_user, td_tournament, entry):
        form = self._import_form(db, td_user, td_tournament)
        login(client, "td@test.com", "tdpass")

        res = client.put(f"/forms/{form.id}/fields/", json={"fields": [entry]})
        assert res.status_code == 422
        assert (
            client.put(f"/forms/{form.id}/fields/", json={"fields": [_simple_entry()]}).status_code
            == 200
        )


# ---------------------------------------------------------------------------
# Grid questions
# ---------------------------------------------------------------------------


def _grid_config(**overrides):
    config = {
        "required": True,
        "rows": [
            {"option_id": "row_sat", "value": "sat", "label": "Saturday"},
            {"option_id": "row_sun", "value": "sun", "label": "Sunday"},
            {"option_id": "row_old", "value": "old", "label": "Friday", "is_archived": True},
        ],
        "columns": [
            {"option_id": "col_am", "value": "am", "label": "Morning"},
            {"option_id": "col_pm", "value": "pm", "label": "Afternoon"},
        ],
    }
    config.update(overrides)
    return config


class TestGridQuestion:
    def _submit(self, client, db, td_user, td_tournament, question_type, value, **config):
        form = _make_form(db, td_user, td_tournament, status="published")
        field = _make_field(
            db, form, field_key="days", question_type=question_type, config=_grid_config(**config)
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        return client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": value}]},
        )

    def test_save_assigns_ids_and_validates_shape(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")
        config = {
            "required": False,
            "rows": [{"value": "r", "label": "Row"}],
            "columns": [{"value": "c", "label": "Column"}],
        }
        grid = _simple_entry(question_type="grid_single", config=config)

        res = client.put(f"/forms/{form.id}/fields/", json={"fields": [grid]})
        assert res.status_code == 200
        saved = res.json()[0]["config"]
        assert saved["rows"][0]["option_id"] and saved["columns"][0]["option_id"]

        for bad in (
            _simple_entry(question_type="grid_multiple", config={**config, "one_per_column": True}),
            {**grid, "config": {**config, "rows": [{"value": "r", "label": "A"}] * 2}},
        ):
            assert (
                client.put(f"/forms/{form.id}/fields/", json={"fields": [bad]}).status_code == 422
            )

    def test_single_answer_stores_column_snapshots(self, client, db, td_user, td_tournament):
        res = self._submit(
            client,
            db,
            td_user,
            td_tournament,
            "grid_single",
            {"row_sat": "col_am", "row_sun": "col_am"},
        )
        assert res.status_code == 200
        assert res.json()["answers"][0]["value"] == {
            "row_sat": {"option_id": "col_am", "value": "am", "label": "Morning"},
            "row_sun": {"option_id": "col_am", "value": "am", "label": "Morning"},
        }

    def test_multiple_answer_stores_lists(self, client, db, td_user, td_tournament):
        res = self._submit(
            client,
            db,
            td_user,
            td_tournament,
            "grid_multiple",
            {"row_sat": ["col_am", "col_pm"], "row_sun": ["col_pm"]},
        )
        assert res.status_code == 200
        assert [c["option_id"] for c in res.json()["answers"][0]["value"]["row_sat"]] == [
            "col_am",
            "col_pm",
        ]

    @pytest.mark.parametrize(
        ("question_type", "value", "config"),
        [
            ("grid_single", {"row_sat": "col_am"}, {}),
            ("grid_single", {"row_sat": "col_am", "row_sun": "col_xx"}, {}),
            ("grid_single", {"row_sat": "col_am", "row_sun": "col_am", "row_old": "col_pm"}, {}),
            ("grid_single", {"row_sat": "col_am", "row_sun": "col_am"}, {"one_per_column": True}),
            ("grid_multiple", {"row_sat": ["col_am", "col_am"], "row_sun": ["col_pm"]}, {}),
            ("grid_multiple", {"row_sat": "col_am", "row_sun": "col_pm"}, {}),
        ],
        ids=[
            "required-row-missing",
            "unknown-column",
            "archived-row",
            "column-reused",
            "duplicate-in-row",
            "string-on-multiple",
        ],
    )
    def test_rejects_invalid_answers(
        self, client, db, td_user, td_tournament, question_type, value, config
    ):
        res = self._submit(client, db, td_user, td_tournament, question_type, value, **config)
        assert res.status_code == 400

    def test_edit_keeps_archived_picks_already_in_the_answer(
        self, client, db, td_user, td_tournament
    ):
        config = _grid_config(
            rows=[
                *_grid_config()["rows"][:2],
                {"option_id": "row_fri", "value": "fri", "label": "Friday"},
            ],
            columns=[
                *_grid_config()["columns"],
                {"option_id": "col_eve", "value": "eve", "label": "Evening"},
            ],
        )
        form = _make_form(db, td_user, td_tournament, status="published")
        form.allow_response_edits = True
        field = _make_field(db, form, field_key="days", question_type="grid_single", config=config)
        db.commit()
        login(client, "td@test.com", "tdpass")
        answer = {"row_sat": "col_eve", "row_sun": "col_am", "row_fri": "col_pm"}
        res = client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": answer}]},
        )
        assert res.status_code == 200

        archived = {"row_fri", "col_eve", "col_pm"}
        field.config = {
            **config,
            **{
                key: [{**c, "is_archived": c["option_id"] in archived} for c in config[key]]
                for key in ("rows", "columns")
            },
        }
        db.commit()
        edit_url = f"/forms/{form.id}/responses/me/"

        def patch(value):
            return client.patch(
                edit_url, json={"answers": [{"field_id": field.id, "value": value}]}
            )

        # The answer's own archived row and columns can stay, or move to another row.
        assert patch({**answer, "row_sun": "col_pm"}).status_code == 200
        # col_eve is still on row_sat in the stored answer, so it can move too.
        assert patch({"row_sat": "col_am", "row_sun": "col_eve"}).status_code == 200
        # The stored answer no longer holds col_pm or row_fri, so neither can come back.
        assert patch({"row_sat": "col_pm", "row_sun": "col_am"}).status_code == 400
        assert (
            patch({"row_sat": "col_am", "row_sun": "col_am", "row_fri": "col_am"}).status_code
            == 400
        )


class TestFormAuditLog:
    def _entries(self, db):
        rows = (
            db.query(AuditLogEntry)
            .filter(AuditLogEntry.action.like("form_%"))
            .order_by(AuditLogEntry.id)
        )
        return [(row.action, row.extra_data) for row in rows]

    def test_a_forms_life_is_logged(self, client, db, td_user, td_tournament):
        login(client, "td@test.com", "tdpass")
        tid = td_tournament.id
        runner = _role(db, td_tournament, "Runner")
        form_id = client.post(
            f"/tournaments/{tid}/forms/",
            json={"name": "Interest", "owner_type": "tournament", "tournament_id": tid},
        ).json()["id"]
        conditions = {"roles": [{"ids": [runner.id]}]}
        for _ in range(2):
            client.patch(f"/forms/{form_id}/", json={"title": "Volunteer interest"})
            client.patch(f"/tournaments/{tid}/forms/{form_id}/prerequisites/", json=conditions)
        client.delete(f"/forms/{form_id}/")

        form = {"form_id": form_id, "form_name": "Interest"}
        title = {"field": "title", "old": "Interest", "new": "Volunteer interest"}
        audience = {
            "field": "prerequisites",
            "old": [],
            "new": [{"roles": ["Runner"], "match": "any", "inverse": False}],
        }
        assert self._entries(db) == [
            ("form_created", {**form, "kind": "standard"}),
            ("form_updated", {**form, "changes": [title]}),
            ("form_updated", {**form, "changes": [audience]}),
            ("form_deleted", form),
        ]

    def test_saving_questions_is_one_entry_naming_them(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")

        def save(*entries):
            res = client.put(f"/forms/{form.id}/fields/", json={"fields": list(entries)})
            assert res.status_code == 200
            return [
                {k: f[k] for k in ("id", "field_key", "label", "question_type", "config")}
                for f in res.json()
            ]

        color, size, pet = save(
            _simple_entry(),
            _simple_entry(field_key="size", label="Size"),
            _simple_entry(field_key="pet", label="Pet"),
        )
        save(color, size, pet)
        save(size, {**color, "label": "Best color"}, _simple_entry(field_key="food", label="Food"))

        saves = [extra for _, extra in self._entries(db)]
        diffs = [{k: e[k] for k in ("added", "changed", "removed", "reordered")} for e in saves]
        assert diffs == [
            {
                "added": ["Favorite color", "Size", "Pet"],
                "changed": [],
                "removed": [],
                "reordered": False,
            },
            {"added": ["Food"], "changed": ["Best color"], "removed": ["Pet"], "reordered": True},
        ]

    def test_deleting_a_question_counts_its_answers(self, client, db, td_user, td_tournament):
        form = _make_form(db, td_user, td_tournament, status="published")
        text = {"question_type": "short_text", "config": {"required": False, "max_length": 50}}
        field = _make_field(db, form, field_key="color", **text)
        _make_field(db, form, order=2, field_key="name", **text)
        db.commit()
        login(client, "td@test.com", "tdpass")
        client.post(
            f"/forms/{form.id}/responses/",
            json={"answers": [{"field_id": field.id, "value": "blue"}]},
        )

        client.delete(f"/forms/{form.id}/fields/{field.id}/")

        action, extra = self._entries(db)[-1]
        assert action == "form_question_deleted"
        assert (extra["question"], extra["answers"]) == ("Favorite color", 1)

    def test_chapter_forms_are_not_logged(self, client, db, chapter):
        lead = _chapter_lead(db, chapter)
        form = _make_chapter_form(db, lead, chapter)
        db.commit()
        login(client, "chapterlead@test.com", "LeadPass123!")

        assert client.patch(f"/forms/{form.id}/", json={"name": "Renamed"}).status_code == 200
        assert self._entries(db) == []
