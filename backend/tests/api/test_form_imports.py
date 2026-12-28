"""Route tests for app/api/routes/form_imports.py. Google is faked through get_google_client."""

import io
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from botocore.exceptions import ClientError
from openpyxl import Workbook
from sqlalchemy import or_

from app.api.routes.form_imports import get_google_client
from app.core.form.import_sources import Cell, ImportSourceError, SourceTable
from app.core.tournament.permissions import MANAGE_FORMS
from app.core.user_emails import new_user
from app.main import app
from app.models.models import (
    AuditLogEntry,
    EmailSuppression,
    Form,
    FormField,
    FormResponse,
    MembershipPerson,
    OAuthIdentity,
    OAuthProvider,
    TournamentForm,
    TournamentMembership,
    TournamentMembershipTrackStatus,
    TournamentRole,
    University,
    User,
)
from app.services.google_import import GoogleForm, GoogleQuestion, SheetTab
from tests.conftest import (
    add_email,
    deliver_emails,
    emailed_code,
    grant_role,
    login,
    primary_track_id,
)

CSV = (
    b"Timestamp,Email Address,Name,Shirt,Avail [Sat],Avail [Sun]\n"
    b"11/13/2026 14:02:33,ann@example.com,Ann Lee,M,AM,PM\n"
    b"11/14/2026 09:00:00,bo@example.com,Bo Park,m,PM,\n"
)


class FakeGoogle:
    def __init__(self):
        self.read_tabs: list[str] = []
        # Each file's share list; unlisted files are shared with the TD.
        self.shared_with: dict[str, set[str]] = {}

    def require_shared_with(self, file_id, accepted, what):
        if self.shared_with.get(file_id, {"td@test.com"}).isdisjoint(accepted):
            raise ImportSourceError(f"That {what} isn't shared with your NEXUS email.")

    def sheet_tabs(self, spreadsheet_id):
        return [SheetTab(gid=0, title="Notes"), SheetTab(gid=77, title="Form Responses 1")]

    def sheet_table(self, spreadsheet_id, tab):
        self.read_tabs.append(tab)
        return SourceTable(
            headers=["Email Address", "Shirt"],
            rows=[[Cell("ann@example.com"), Cell("S")]],
        )

    def form(self, form_id):
        return GoogleForm(
            title="Interest",
            description="Thanks for helping!",
            questions=[GoogleQuestion(title="Shirt", kind="radio", options=["S", "M", "L"])],
        )


@pytest.fixture
def google():
    fake = FakeGoogle()
    app.dependency_overrides[get_google_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_google_client, None)


def _create(client, tournament, **data):
    files = data.pop("files", {"file": ("people.csv", CSV, "text/csv")})
    return client.post(
        f"/tournaments/{tournament.id}/forms/imports/",
        data={"name": "Interest import", **data},
        files=files,
    )


def test_upload_creates_a_draft_import_form(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    res = _create(client, td_tournament)
    assert res.status_code == 201
    form = db.get(Form, res.json()["id"])
    assert (form.kind, form.status) == ("import", "draft")
    assert form.import_source["kind"] == "upload"
    assert form.import_source["headers"] == [
        "Timestamp",
        "Email Address",
        "Name",
        "Shirt",
        "Avail [Sat]",
        "Avail [Sun]",
    ]
    assert db.query(TournamentForm).filter_by(form_id=form.id).one()
    fields = db.query(FormField).filter_by(form_id=form.id).order_by(FormField.order).all()
    # Person columns become questions too, in column order, landing where they belong.
    assert [(f.field_key, f.question_type, f.import_mapping.get("lands_in")) for f in fields] == [
        ("account_timestamp", "short_text", "timestamp"),
        ("account_email", "short_text", "email"),
        ("account_full_name", "short_text", "full_name"),
        ("shirt", "single_select_dropdown", None),
        ("avail", "grid_single", None),
    ]
    assert fields[-1].import_mapping["shape"] == "grid"


def test_needs_both_forms_and_members_permissions(client, db, td_user, td_tournament, other_user):
    login(client, "td@test.com", "tdpass")
    form, fields = _created(client, db, td_tournament)
    grant_role(db, td_tournament, other_user, "Runner")
    db.query(TournamentRole).filter_by(
        tournament_id=td_tournament.id, label="Runner"
    ).one().permissions = [MANAGE_FORMS]
    db.commit()
    login(client, "other@test.com", "otherpass")
    assert _create(client, td_tournament).status_code == 403
    assert (
        client.get(f"/tournaments/{td_tournament.id}/imports/service-account/").status_code == 403
    )
    assert client.get(f"/forms/{form.id}/import/").status_code == 403
    # Saving without the mappings would clear them, so the builder's save is gated too.
    put = client.put(f"/forms/{form.id}/fields/", json={"fields": [_entry(f) for f in fields]})
    assert put.status_code == 403


def test_email_column(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    no_email = {"file": ("people.csv", b"Contact,Shirt\nann@example.com,M\n", "text/csv")}
    res = _create(client, td_tournament, files=no_email)
    assert res.status_code == 422
    assert "email" in res.json()["detail"]
    assert _create(client, td_tournament, files=no_email, email_column="Contact").status_code == 201
    assert _create(client, td_tournament, files=no_email, email_column="Nope").status_code == 422


def test_google_sheet_with_form(client, db, td_user, td_tournament, google):
    login(client, "td@test.com", "tdpass")
    sheet = "https://docs.google.com/spreadsheets/d/abc123/edit#gid=77"
    res = _create(
        client,
        td_tournament,
        files={},
        sheet_url=sheet,
        form_url="https://docs.google.com/forms/d/form9/edit",
    )
    assert res.status_code == 201
    assert google.read_tabs == ["Form Responses 1"]
    form = db.get(Form, res.json()["id"])
    assert form.import_source["spreadsheet_id"] == "abc123"
    assert (form.title, form.description) == ("Interest", "Thanks for helping!")
    assert form.import_source["google_form_id"] == "form9"
    shirt = db.query(FormField).filter_by(form_id=form.id, label="Shirt").one()
    # The form supplies every option, not just the ones answered.
    assert [o["label"] for o in shirt.config["options"]] == ["S", "M", "L"]

    respondent_link = _create(
        client,
        td_tournament,
        files={},
        sheet_url=sheet,
        form_url="https://docs.google.com/forms/d/e/1FAIp/viewform",
    )
    assert respondent_link.status_code == 422
    both = _create(client, td_tournament, sheet_url=sheet)
    assert both.status_code == 422

    # Picking another tab reads its headers.
    google.read_tabs.clear()
    form.import_source = {**form.import_source, "headers": []}
    db.commit()
    res = client.patch(f"/forms/{form.id}/import/", json={"sheet_tab": "Notes"})
    assert google.read_tabs == ["Notes"]
    assert res.json()["source"]["headers"] == ["Email Address", "Shirt"]
    missing = client.patch(f"/forms/{form.id}/import/", json={"sheet_tab": "Gone"})
    assert missing.status_code == 422


def test_google_files_are_read_only_for_people_they_are_shared_with(
    client, db, td_user, td_tournament, other_user, other_tournament, admin_user, google
):
    sheet = "https://docs.google.com/spreadsheets/d/abc123/edit"
    google_form = "https://docs.google.com/forms/d/form9/edit"
    login(client, "td@test.com", "tdpass")
    form = db.get(Form, _create(client, td_tournament, files={}, sheet_url=sheet).json()["id"])

    # Another tournament's TD with the link reads nothing, from the sheet or the form.
    login(client, "other@test.com", "otherpass")
    google.read_tabs.clear()
    refused = _create(client, other_tournament, files={}, sheet_url=sheet)
    assert refused.status_code == 422
    assert "isn't shared with your NEXUS email" in refused.json()["detail"]
    tabs = client.post(
        f"/tournaments/{other_tournament.id}/imports/tabs/", data={"sheet_url": sheet}
    )
    assert tabs.status_code == 422
    assert google.read_tabs == []
    google.shared_with["abc123"] = {"td@test.com", "other@test.com"}
    form_refused = _create(
        client, other_tournament, files={}, sheet_url=sheet, form_url=google_form
    )
    assert form_refused.status_code == 422
    assert "form isn't shared" in form_refused.json()["detail"]

    # Unsharing stops a TD's own import from reading the sheet again.
    login(client, "td@test.com", "tdpass")
    google.shared_with["abc123"] = set()
    google.read_tabs.clear()
    assert client.post(f"/forms/{form.id}/import/", data={"dry_run": "true"}).status_code == 422
    assert client.patch(f"/forms/{form.id}/import/", json={"sheet_tab": "Notes"}).status_code == 422
    assert google.read_tabs == []

    # Any verified address counts, and the connected Google account's, but not an unverified one.
    add_email(db, td_user, "td@school.edu")
    add_email(db, td_user, "unproven@school.edu", verified=False)
    db.add(
        OAuthIdentity(
            user_id=td_user.id,
            provider=OAuthProvider.google,
            provider_account_id="td-sub",
            email_at_provider="td@yahoo.com",
        )
    )
    db.commit()
    for shared_with, status in (
        ("unproven@school.edu", 422),
        ("td@school.edu", 201),
        ("td@yahoo.com", 201),
    ):
        google.shared_with["abc123"] = {shared_with}
        assert _create(client, td_tournament, files={}, sheet_url=sheet).status_code == status

    # Site admins are exempt.
    login(client, "admin@test.com", "adminpass")
    assert _create(client, other_tournament, files={}, sheet_url=sheet).status_code == 201


def test_tabs(client, td_user, td_tournament, google):
    login(client, "td@test.com", "tdpass")
    url = f"/tournaments/{td_tournament.id}/imports/tabs/"
    sheet = client.post(
        url, data={"sheet_url": "https://docs.google.com/spreadsheets/d/x/edit#gid=77"}
    )
    assert sheet.json() == {"tabs": ["Notes", "Form Responses 1"], "selected": "Form Responses 1"}

    workbook = Workbook()
    workbook.active.title = "Responses"
    workbook.create_sheet("Other")
    buffer = io.BytesIO()
    workbook.save(buffer)
    xlsx = client.post(
        url, files={"file": ("people.xlsx", buffer.getvalue(), "application/octet-stream")}
    )
    assert xlsx.json() == {"tabs": ["Responses", "Other"], "selected": "Responses"}


def _created(client, db, tournament):
    """The form and its questions that land nowhere; see `_people` for the rest."""
    form = db.get(Form, _create(client, tournament).json()["id"])
    return form, [f for f in _fields(db, form) if not f.import_mapping.get("lands_in")]


def _fields(db, form):
    return db.query(FormField).filter_by(form_id=form.id).order_by(FormField.order).all()


def _people(db, form):
    """PUT entries for the questions that land in a destination, which an import needs."""
    return [_entry(f) for f in _fields(db, form) if f.import_mapping.get("lands_in")]


def _entry(field, **overrides):
    entry = {
        "id": field.id,
        "label": field.label,
        "question_type": field.question_type,
        "config": field.config,
        "import_mapping": field.import_mapping,
    }
    entry.update(overrides)
    return entry


def test_import_settings_read_and_update(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    form, fields = _created(client, db, td_tournament)

    settings = client.get(f"/forms/{form.id}/import/").json()
    shirt_mapping = settings["mappings"][fields[0].id]
    assert (shirt_mapping["shape"], shirt_mapping["columns"][0]["header"]) == ("column", "Shirt")
    landed = {m["lands_in"] for m in settings["mappings"].values()}
    assert landed == {"email", "timestamp", "full_name", None}

    assert client.patch(f"/forms/{form.id}/import/", json={"sheet_tab": "x"}).status_code == 422

    standard = Form(
        owner_type="tournament", tournament_id=td_tournament.id, name="Plain", created_by=td_user.id
    )
    db.add(standard)
    db.commit()
    assert client.get(f"/forms/{standard.id}/import/").status_code == 404


def test_saving_fields_checks_and_keeps_mappings(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    form, (shirt, grid) = _created(client, db, td_tournament)
    people = _people(db, form)
    url = f"/forms/{form.id}/fields/"

    assert client.put(url, json={"fields": [_entry(shirt), _entry(grid)]}).status_code == 200
    db.expire_all()
    assert db.get(FormField, grid.id).import_mapping["shape"] == "grid"

    unknown_row = {
        **grid.import_mapping,
        "columns": [{"header": "Avail [Sat]", "option_id": "nope"}],
    }
    text_with_grid_mapping = _entry(
        shirt,
        question_type="short_text",
        config={"required": False, "max_length": 50},
        import_mapping=grid.import_mapping,
    )
    grid_landing = {**grid.import_mapping, "lands_in": "major"}
    twice = {"shape": "column", "columns": [{"header": "Shirt"}], "lands_in": "email"}
    # The combined Affiliation can't sit beside the separate University.
    combined = [
        {**p, "import_mapping": {**p["import_mapping"], "lands_in": "affiliation"}}
        if p["import_mapping"]["lands_in"] == "full_name"
        else p
        for p in people
    ]
    as_university = {"shape": "column", "columns": [{"header": "Shirt"}], "lands_in": "university"}
    for bad in (
        [*combined, _entry(shirt, import_mapping=as_university), _entry(grid)],
        [_entry(shirt), _entry(grid, import_mapping=unknown_row)],
        [text_with_grid_mapping, _entry(grid)],
        # Only a column mapping lands, and each destination is one question's.
        [_entry(shirt), _entry(grid, import_mapping=grid_landing)],
        [*people, _entry(shirt, import_mapping=twice), _entry(grid)],
    ):
        assert client.put(url, json={"fields": bad}).status_code == 422

    # The payload is the target state: a question sent without a mapping loses it.
    client.put(url, json={"fields": [_entry(shirt, import_mapping=None), _entry(grid)]})
    db.expire_all()
    assert db.get(FormField, shirt.id).import_mapping is None


def test_standard_forms_take_no_mapping(client, db, td_user, td_tournament):
    form = Form(
        owner_type="tournament", tournament_id=td_tournament.id, name="Plain", created_by=td_user.id
    )
    db.add(form)
    db.commit()
    login(client, "td@test.com", "tdpass")
    entry = {
        "label": "Shirt",
        "question_type": "short_text",
        "config": {"required": False, "max_length": 50},
        "import_mapping": {"shape": "column", "columns": [{"header": "Shirt"}]},
    }
    assert client.put(f"/forms/{form.id}/fields/", json={"fields": [entry]}).status_code == 422


# ---------------------------------------------------------------------------
# POST /forms/{form_id}/import/
# ---------------------------------------------------------------------------

HEADER = "Timestamp,Email Address,Name,Shirt,Avail [Sat],Avail [Sun]\n"


def _run(client, form, rows, dry_run=False, filename="people.csv", **data):
    return client.post(
        f"/forms/{form.id}/import/",
        data={"dry_run": str(dry_run).lower(), **data},
        files={"file": (filename, (HEADER + "".join(rows)).encode(), "text/csv")},
    )


def _member(db, tournament, email):
    """The membership for `email`: on its account, or entered for a pending member or guest."""
    return (
        db.query(TournamentMembership)
        .outerjoin(User, User.id == TournamentMembership.user_id)
        .outerjoin(MembershipPerson, MembershipPerson.membership_id == TournamentMembership.id)
        .filter(
            TournamentMembership.tournament_id == tournament.id,
            or_(User.email == email, MembershipPerson.email == email),
        )
        .one()
    )


def _response(db, form, email):
    membership = _member(db, form.tournament, email)
    return db.query(FormResponse).filter_by(form_id=form.id, membership_id=membership.id).one()


def test_dry_run_reports_and_import_writes(client, db, td_user, td_tournament, other_user):
    login(client, "td@test.com", "tdpass")
    form, (shirt, grid) = _created(client, db, td_tournament)
    rows = [
        "11/13/2026 14:02:33,ann@example.com,Ann Lee,M,AM,PM\n",
        "11/14/2026 09:00:00,other@test.com,Zed Q,Purple,PM,\n",
    ]

    preview = _run(client, form, rows, dry_run=True).json()
    assert (preview["imported"], preview["invited_users"], preview["existing_users"]) == (2, 1, 1)
    assert preview["new_memberships"] == 2
    assert [(p["row"], p["skipped"]) for p in preview["problems"]] == [(3, False)]
    people = {p["row"]: p for p in preview["people"]}
    assert (people[2]["name"], people[2]["new_account"], people[2]["guest"]) == (
        "Ann Lee",
        True,
        False,
    )
    assert (people[3]["new_account"], people[3]["new_member"]) == (False, True)
    # Previews are read before the rollback, so they show what the import writes: everyone is
    # invited and shown as the sheet has them, never as an account that already existed.
    ann_preview = preview["member_previews"]["2"]
    assert (ann_preview["is_invited"], ann_preview["is_pending"]) == (True, True)
    other_preview = preview["member_previews"]["3"]
    assert (other_preview["is_pending"], other_preview["user"]["id"]) == (True, None)
    assert (other_preview["user"]["first_name"], other_preview["user"]["email"]) == (
        "Zed",
        "other@test.com",
    )
    one = _run(client, form, rows, dry_run=True, preview_row="3").json()
    assert set(one["member_previews"]) == {"3"}
    db.expire_all()
    assert db.query(User).filter_by(email="ann@example.com").first() is None

    assert _run(client, form, rows).json() == {**preview, "dry_run": False, "member_previews": {}}
    db.expire_all()
    ann = db.query(User).filter_by(email="ann@example.com").one()
    assert (ann.status, ann.hashed_password, ann.first_name, ann.last_name) == (
        "invited",
        None,
        "Ann",
        "Lee",
    )
    ann_membership = _member(db, td_tournament, "ann@example.com")
    assert (ann_membership.source, ann_membership.user_id, ann_membership.accepted_at) == (
        "import",
        ann.id,
        None,
    )
    response = _response(db, form, "ann@example.com")
    tz = ZoneInfo(td_tournament.timezone)
    assert response.submitted_at == datetime(2026, 11, 13, 14, 2, 33, tzinfo=tz)
    answers = {a.field_id: a.value for a in response.answers}
    assert answers[shirt.id]["label"] == "M"
    # The bad Shirt cell drops only that answer; the grid still imports.
    other_answers = {a.field_id for a in _response(db, form, "other@test.com").answers}
    assert {shirt.id, grid.id} & other_answers == {grid.id}
    # An account that existed is linked but never rewritten.
    other_membership = _member(db, td_tournament, "other@test.com")
    assert (other_membership.user_id, other_membership.person.first_name) == (other_user.id, "Zed")
    assert other_user.first_name != "Zed"
    entry = db.query(AuditLogEntry).filter_by(action="form_imported").one()
    assert entry.extra_data["invited_user_ids"] == [ann.id]
    # Invited marks only the account the import created; both are pending.
    roster = client.post(f"/tournaments/{td_tournament.id}/members/query/", json={}).json()
    assert {m["user"]["email"] for m in roster if m["is_invited"]} == {"ann@example.com"}
    assert {m["user"]["email"] for m in roster if m["is_pending"]} == {
        "ann@example.com",
        "other@test.com",
    }


def test_reimport_replaces_entered_details_until_accepted(client, db, td_user, td_tournament):
    university = University(name="Profile Test University", abbreviation="PTU")
    db.add(university)
    db.commit()
    login(client, "td@test.com", "tdpass")
    header = b"Email,Name,University/Employer,Year in school,T-shirt size\n"
    csv = (
        header
        + b"stu@example.com,Stu Dent,PTU,Sophomore,Large\n"
        + b"td@test.com,Someone Else,Acme,Alumni,Huge\n"
        + b"new@example.com,New Person,,,Huge\n"
    )
    form_id = _create(
        client, td_tournament, files={"file": ("people.csv", csv, "text/csv")}
    ).json()["id"]

    def run(body):
        return client.post(
            f"/forms/{form_id}/import/",
            data={"dry_run": "false"},
            files={"file": ("people.csv", body, "text/csv")},
        ).json()

    report = run(csv)
    assert report["imported"] == 3
    # An unreadable profile cell matters only where it's written: not for td, who accepted.
    assert [p["email"] for p in report["problems"]] == ["new@example.com"]
    db.expire_all()
    stu = _member(db, td_tournament, "stu@example.com")
    assert (stu.person.university_id, stu.person.year_level, stu.person.shirt_size) == (
        university.id,
        2,
        "L",
    )
    assert db.get(User, td_user.id).employer is None
    assert _member(db, td_tournament, "td@test.com").person is None

    run(header + b"stu@example.com,Stu Dent,PTU,Junior,\n")
    db.expire_all()
    stu = _member(db, td_tournament, "stu@example.com")
    # The entered details follow the newest row; the invited account keeps its first profile.
    assert (stu.person.year_level, stu.person.shirt_size) == (3, None)
    assert db.query(User).filter_by(email="stu@example.com").one().year_level == 2


def test_guest_import(client, db, td_user, td_tournament, other_user, mock_send_email):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    client.patch(f"/forms/{form.id}/import/", json={"as_guests": True})
    rows = [",,Pat Parent,M,,\n", ",other@test.com,Zed Q,M,,\n", ",,,M,,\n"]
    report = _run(client, form, rows).json()
    assert [(p["row"], p["email"], p["guest"]) for p in report["people"]] == [
        (2, None, True),
        (3, "other@test.com", True),
    ]
    assert [(p["row"], p["message"]) for p in report["problems"] if p["skipped"]] == [
        (4, "no email and no name")
    ]
    # A guest's email never links them to its account, and guests aren't emailed.
    assert report["existing_users"] == 0
    assert mock_send_email.call_count == 0
    db.expire_all()
    pat = db.query(MembershipPerson).filter_by(first_name="Pat").one().membership
    assert (pat.is_guest, pat.user_id, pat.accepted_at) == (True, None, None)
    added = db.query(AuditLogEntry).filter_by(action="member_added").all()
    assert {e.extra_data["guest"] for e in added} == {True}

    # Re-importing matches a guest without an email by name, ignoring case.
    again = _run(client, form, [",,pat parent,L,,\n"]).json()
    assert (again["new_memberships"], again["overwritten_responses"]) == (0, 1)
    # Two such guests with the name can't be told apart, so the row is skipped.
    client.post(
        f"/tournaments/{td_tournament.id}/members/",
        json={"person": {"first_name": "Pat", "last_name": "Parent"}},
    )
    twice = _run(client, form, [",,Pat Parent,L,,\n"]).json()
    assert [p["message"] for p in twice["problems"] if p["skipped"]] == [
        "2 guests without an email have this name"
    ]


def test_unverified_tournament_imports_only_guests(client, db, td_user, td_tournament):
    td_tournament.is_verified = False
    db.commit()
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    url = f"/forms/{form.id}/import/"
    assert client.get(url).json()["source"]["as_guests"] is True
    assert client.patch(url, json={"as_guests": False}).status_code == 403
    rows = [",ann@example.com,Ann A,M,,\n"]
    assert _run(client, form, rows, dry_run=True).json()["refusal"] is None
    assert _run(client, form, rows).json()["people"][0]["guest"] is True

    # An import set to add members before the tournament stopped being verified.
    form.import_source = {**form.import_source, "as_guests": False}
    db.commit()
    rows = [",bo@example.com,Bo B,M,,\n"]
    assert "only add people as guests" in _run(client, form, rows, dry_run=True).json()["refusal"]
    assert _run(client, form, rows).status_code == 403
    assert db.query(User).filter(User.email == "bo@example.com").count() == 0


def test_import_over_the_email_limit_saves_nothing(
    client, db, td_user, td_tournament, mock_send_email
):
    td_tournament.daily_email_limit = 1
    db.commit()
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    mock_send_email.reset_mock()
    rows = [",ann@example.com,Ann A,M,,\n", ",bo@example.com,Bo B,M,,\n"]
    refusal = _run(client, form, rows, dry_run=True).json()["refusal"]
    assert "send 2 emails, but the tournament has 1 left" in refusal
    response = _run(client, form, rows)
    assert (response.status_code, response.json()["detail"]) == (403, refusal)
    assert db.query(User).filter(User.email == "ann@example.com").count() == 0
    assert mock_send_email.call_count == 0

    assert _run(client, form, rows[:1]).status_code == 200
    assert mock_send_email.call_count == 1
    # Everyone in it was already invited, so running it again needs no emails.
    assert _run(client, form, rows[:1]).status_code == 200


def test_import_skips_new_people_it_cant_email(client, db, td_user, td_tournament, mock_send_email):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    ann = "11/20/2025 9:00:00,ann@example.com,Ann Lee,M,,\n"
    bo = "11/20/2025 9:00:00,bo@example.com,Bo Park,M,,\n"
    _run(client, form, [ann])
    db.add_all(
        [
            EmailSuppression(email="ann@example.com", reason="bounce"),
            EmailSuppression(email="bo@example.com", reason="complaint"),
        ]
    )
    db.commit()
    mock_send_email.reset_mock()

    dry = _run(client, form, [ann, bo], dry_run=True).json()
    # Ann was invited before her address bounced, so her answers still import.
    assert [p["email"] for p in dry["people"]] == ["ann@example.com"]
    assert [(p["email"], p["skipped"]) for p in dry["problems"]] == [("bo@example.com", True)]
    assert "bounced or reported" in dry["problems"][0]["message"]
    _run(client, form, [ann, bo])
    mock_send_email.assert_not_called()
    assert db.query(User).filter_by(email="bo@example.com").first() is None

    # Guests aren't emailed, so the address doesn't matter.
    client.patch(f"/forms/{form.id}/import/", json={"as_guests": True})
    assert _run(client, form, [bo]).json()["new_memberships"] == 1


def test_reimport_emails_only_new_and_never_invited_people(
    client, db, td_user, td_tournament, other_user, mock_send_email
):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    ann, bo = ",ann@example.com,Ann Lee,M,,\n", ",bo@example.com,Bo Park,M,,\n"
    zed = ",other@test.com,Zed Q,M,,\n"
    _run(client, form, [ann, bo])
    # As if Bo's import had been run without emailing anyone.
    entries = db.query(AuditLogEntry).filter_by(action="member_invite_sent").all()
    db.delete(next(e for e in entries if e.extra_data["email"] == "bo@example.com"))
    db.commit()
    mock_send_email.reset_mock()

    dry = _run(client, form, [ann, bo, zed], dry_run=True).json()
    mock_send_email.assert_not_called()
    report = _run(client, form, [ann, bo, zed]).json()
    assert {p["email"] for p in report["people"] if p["invited"]} == {
        "bo@example.com",
        "other@test.com",
    }
    assert (report["sign_up_emails"], report["sign_in_emails"]) == (1, 1)
    assert dry["people"] == report["people"]
    emailed = {call.args[0] for call in mock_send_email.call_args_list}
    assert emailed == {"bo@example.com", "other@test.com"}
    imports = db.query(AuditLogEntry).filter_by(action="form_imported")
    latest = imports.order_by(AuditLogEntry.id.desc()).first()
    assert set(latest.extra_data["emailed"]) == emailed


def test_reimport_reports_pending_people_who_cant_sign_in(
    client, db, td_user, td_tournament, other_user, mock_send_email
):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    rows = ["11/20/2025 9:00:00,other@test.com,Zed Q,M,,\n"]
    _run(client, form, rows)
    # As if that import had been run without emailing anyone.
    db.query(AuditLogEntry).filter_by(action="member_invite_sent").delete()
    db.query(User).filter_by(id=other_user.id).update({"status": "deactivated"})
    db.commit()
    mock_send_email.reset_mock()

    report = _run(client, form, rows).json()
    assert (report["imported"], report["people"][0]["invited"]) == (1, False)
    assert [(p["message"], p["skipped"]) for p in report["problems"]] == [
        ("this email can't be invited", False)
    ]
    mock_send_email.assert_not_called()


def test_import_skips_people_who_left(client, db, td_user, td_tournament, other_user):
    grant_role(db, td_tournament, other_user, "Volunteer")
    db.commit()
    login(client, "other@test.com", "otherpass")
    client.delete(f"/tournaments/{td_tournament.id}/members/me/")

    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    rows = ["11/20/2025 9:00:00,other@test.com,Zed Q,M,,\n"]
    report = _run(client, form, rows).json()
    assert [(h["key"], h["reason"], h["added"]) for h in report["held_back"]] == [
        ("other@test.com", "left", False)
    ]
    assert [(p["message"], p["skipped"]) for p in report["problems"]] == [
        ("left this tournament", True)
    ]
    added = _run(client, form, rows, add_back=["other@test.com"]).json()
    assert [(p["new_member"], p["invited"]) for p in added["people"]] == [(True, True)]

    # The latest departure is the reason given.
    member_id = _member(db, td_tournament, "other@test.com").id
    client.delete(f"/tournaments/{td_tournament.id}/members/{member_id}/")
    assert _run(client, form, rows).json()["held_back"][0]["reason"] == "removed"


def test_import_skips_removed_people_unless_added_back(
    client, db, td_user, td_tournament, mock_send_email
):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    members_url = f"/tournaments/{td_tournament.id}/members/"
    ann = "11/20/2025 9:00:00,ann@example.com,Ann Lee,M,,\n"
    pat = "11/20/2025 9:00:00,,Pat Parent,M,,\n"
    _run(client, form, [ann])
    client.delete(f"{members_url}{_member(db, td_tournament, 'ann@example.com').id}/")
    mock_send_email.reset_mock()

    skipped = _run(client, form, [ann]).json()
    held = {
        "key": "ann@example.com",
        "row": 2,
        "email": "ann@example.com",
        "name": "Ann Lee",
        "reason": "removed",
    }
    assert (skipped["held_back"], skipped["people"]) == ([{**held, "added": False}], [])
    assert [(p["message"], p["skipped"]) for p in skipped["problems"]] == [
        ("was removed from this tournament", True)
    ]
    mock_send_email.assert_not_called()

    # Added back, they're emailed however recently they were invited.
    added = _run(client, form, [ann], add_back=["ann@example.com"]).json()
    assert added["held_back"] == [{**held, "added": True}]
    assert (added["people"][0]["new_member"], added["people"][0]["invited"]) == (True, True)
    mock_send_email.assert_called_once()
    # In the tournament again, they're not held back.
    assert _run(client, form, [ann]).json()["held_back"] == []

    # Guests are held back too, by name when they have no email.
    client.patch(f"/forms/{form.id}/import/", json={"as_guests": True})
    _run(client, form, [pat])
    guest = db.query(MembershipPerson).filter_by(first_name="Pat").one()
    client.delete(f"{members_url}{guest.membership_id}/")
    assert _run(client, form, [pat]).json()["people"] == []
    again = _run(client, form, [pat], add_back=["pat parent"]).json()
    assert [(p["name"], p["new_member"]) for p in again["people"]] == [("Pat Parent", True)]


def test_reimport_leaves_decliners_as_guests_unless_invited_again(
    client, db, td_user, td_tournament, other_user, mock_send_email
):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    _run(client, form, [",other@test.com,Zed Q,M,,\n"])
    login(client, "other@test.com", "otherpass")
    client.delete(f"/tournaments/{td_tournament.id}/members/me/")
    login(client, "td@test.com", "tdpass")
    mock_send_email.reset_mock()

    rows = [",other@test.com,Zed New,M,,\n"]
    listed = {
        "key": "other@test.com",
        "row": 2,
        "email": "other@test.com",
        "name": "Zed New",
        "reason": "declined",
    }
    report = _run(client, form, rows).json()
    assert report["held_back"] == [{**listed, "added": False}]
    # Their details and answers still follow the sheet, as any guest's do.
    assert (report["new_memberships"], report["overwritten_responses"]) == (0, 1)
    mock_send_email.assert_not_called()
    db.expire_all()
    member = _member(db, td_tournament, "other@test.com")
    member_id = member.id
    assert (member.is_declined, member.user_id, member.person.last_name) == (True, None, "New")

    report = _run(client, form, rows, add_back=["other@test.com"]).json()
    assert report["held_back"] == [{**listed, "added": True}]
    assert (report["sign_in_emails"], report["new_memberships"]) == (1, 0)
    mock_send_email.assert_called_once()
    db.expire_all()
    member = _member(db, td_tournament, "other@test.com")
    assert (member.id, member.is_pending, member.is_declined, member.user_id) == (
        member_id,
        True,
        False,
        other_user.id,
    )
    switched = db.query(AuditLogEntry).filter_by(action="member_switched").one()
    assert (switched.target_id, switched.extra_data["to"]) == (member_id, "pending")


def test_import_holds_back_someone_who_left_under_another_email(
    client, db, td_user, td_tournament, other_user
):
    grant_role(db, td_tournament, other_user, "Volunteer")
    add_email(db, other_user, "other@school.edu")
    db.commit()
    login(client, "other@test.com", "otherpass")
    client.delete(f"/tournaments/{td_tournament.id}/members/me/")

    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    rows = [",other@school.edu,Zed Q,M,,\n"]
    report = _run(client, form, rows).json()
    assert [(h["key"], h["reason"]) for h in report["held_back"]] == [("other@school.edu", "left")]
    added = _run(client, form, rows, add_back=["other@school.edu"]).json()
    assert added["people"][0]["new_member"] is True


def test_import_holds_back_someone_who_declined_under_another_email(
    client, db, td_user, td_tournament, other_user, mock_send_email
):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    _run(client, form, [",other@test.com,Zed Q,M,,\n"])
    login(client, "other@test.com", "otherpass")
    client.delete(f"/tournaments/{td_tournament.id}/members/me/")
    add_email(db, other_user, "other@school.edu")
    db.commit()
    declined_id = _member(db, td_tournament, "other@test.com").id

    login(client, "td@test.com", "tdpass")
    mock_send_email.reset_mock()
    rows = [",other@school.edu,Zed Q,M,,\n"]
    report = _run(client, form, rows).json()
    assert [(h["key"], h["reason"], h["added"]) for h in report["held_back"]] == [
        ("other@school.edu", "declined", False)
    ]
    assert report["new_memberships"] == 0
    mock_send_email.assert_not_called()

    added = _run(client, form, rows, add_back=["other@school.edu"]).json()
    assert (added["new_memberships"], added["sign_in_emails"]) == (0, 1)
    assert mock_send_email.call_args.args[0] == "other@school.edu"
    db.expire_all()
    member = db.query(TournamentMembership).filter_by(user_id=other_user.id).one()
    assert (member.id, member.is_pending) == (declined_id, True)


def test_reinviting_someone_already_invited_under_another_email_skips_only_them(
    client, db, td_user, td_tournament, other_user, mock_send_email
):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    _run(client, form, [",other@test.com,Zed Q,M,,\n"])
    login(client, "other@test.com", "otherpass")
    client.delete(f"/tournaments/{td_tournament.id}/members/me/")
    add_email(db, other_user, "other@school.edu")
    db.commit()

    # Staff add them again under the other email, and invite that guest.
    login(client, "td@test.com", "tdpass")
    members_url = f"/tournaments/{td_tournament.id}/members/"
    person = {"first_name": "Zed", "email": "other@school.edu"}
    guest_id = client.post(members_url, json={"person": person}).json()["id"]
    client.patch(f"{members_url}{guest_id}/", json={"is_guest": False})
    mock_send_email.reset_mock()

    rows = [
        "11/20/2025 9:00:00,other@test.com,Zed Q,M,,\n",
        "11/20/2025 9:00:00,ann@example.com,Ann Lee,M,,\n",
    ]
    report = _run(client, form, rows, add_back=["other@test.com"]).json()
    assert report["imported"] == 2
    assert [(h["key"], h["added"]) for h in report["held_back"]] == [("other@test.com", False)]
    assert [(p["row"], p["message"], p["skipped"]) for p in report["problems"]] == [
        (2, "this person is already invited under another email", False)
    ]
    assert [c.args[0] for c in mock_send_email.call_args_list] == ["ann@example.com"]


def test_import_matches_any_verified_email(client, db, td_user, td_tournament, other_user):
    add_email(db, other_user, "other@school.edu")
    add_email(db, other_user, "unproven@school.edu", verified=False)
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    report = _run(
        client,
        form,
        [
            "11/12/2026 10:00:00,other@test.com,Zed Old,M,,\n",
            "11/13/2026 10:00:00,other@school.edu,Zed New,M,,\n",
            "11/13/2026 10:00:00,unproven@school.edu,Who,M,,\n",
        ],
    ).json()
    assert {(p["row"], p["message"]) for p in report["problems"] if p["skipped"]} == {
        (2, "row 3 is the same person under another email and is newer"),
        (4, "this email can't be added"),
    }
    member = db.query(TournamentMembership).filter_by(user_id=other_user.id).one()
    # Staff see, and the invitation goes to, the address in the source.
    assert member.person is not None and member.person.email == "other@school.edu"
    assert db.query(User).filter(User.status == "invited").count() == 0


def test_reimport_by_another_email_keeps_a_queued_invitation(
    client, db, td_user, td_tournament, other_user, hold_emails, mock_send_email
):
    add_email(db, other_user, "zed@school.edu")
    db.commit()
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    hold_emails()
    mock_send_email.reset_mock()
    _run(client, form, [",other@test.com,Zed Q,M,,\n"])
    # The entered email follows the sheet, but nobody is invited twice.
    report = _run(client, form, [",zed@school.edu,Zed Q,M,,\n"]).json()
    assert [(p["new_member"], p["invited"]) for p in report["people"]] == [(False, False)]

    deliver_emails(db)
    assert [call.args[0] for call in mock_send_email.call_args_list] == ["other@test.com"]


def test_guest_import_never_joins_two_emails(client, db, td_user, td_tournament, other_user):
    """Two guests stay two, though one account has both addresses."""
    add_email(db, other_user, "other@school.edu")
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    client.patch(f"/forms/{form.id}/import/", json={"as_guests": True})
    rows = [",other@test.com,Zed A,M,,\n", ",other@school.edu,Zed B,M,,\n"]
    assert _run(client, form, rows).json()["new_memberships"] == 2


def test_adding_an_invited_email_brings_its_invitation(
    client, db, td_user, td_tournament, other_user
):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    rows = ["11/13/2026 10:00:00,zed@school.edu,Zed Q,M,,\n"]
    _run(client, form, rows)
    invited_id = db.query(User).filter_by(status="invited").one().id
    membership_id = _member(db, td_tournament, "zed@school.edu").id
    response_id = _response(db, form, "zed@school.edu").id

    login(client, "other@test.com", "otherpass")
    assert _add_email(client, "zed@school.edu").status_code == 200
    db.expire_all()
    assert db.get(User, invited_id) is None
    membership = db.get(TournamentMembership, membership_id)
    assert membership is not None and membership.user_id == other_user.id
    assert membership.is_pending
    assert db.get(FormResponse, response_id) is not None

    # Re-importing finds the same membership rather than inviting anyone again.
    login(client, "td@test.com", "tdpass")
    report = _run(client, form, rows).json()
    assert [(p["new_member"], p["invited"]) for p in report["people"]] == [(False, False)]

    login(client, "other@test.com", "otherpass")
    accept = client.post(f"/tournaments/{td_tournament.id}/members/me/accept/", json={})
    assert accept.status_code == 200


def test_adding_an_invited_email_when_already_a_member_makes_a_guest(
    client, db, td_user, td_tournament, other_user
):
    grant_role(db, td_tournament, other_user, "Volunteer")
    db.commit()
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    _run(client, form, [",zed@school.edu,Zed Q,M,,\n"])
    guest_id = _member(db, td_tournament, "zed@school.edu").id

    login(client, "other@test.com", "otherpass")
    assert _add_email(client, "zed@school.edu").status_code == 200
    db.expire_all()
    guest = db.get(TournamentMembership, guest_id)
    assert guest is not None and guest.is_guest and guest.user_id is None
    entry = db.query(AuditLogEntry).filter_by(action="member_switched").one()
    assert (entry.actor_id, entry.actor_name, entry.actor_email) == (
        None,
        "Zed Q",
        "zed@school.edu",
    )
    login(client, "td@test.com", "tdpass")
    roster = client.post(f"/tournaments/{td_tournament.id}/members/query/", json={}).json()
    assert [m["id"] for m in roster if m["also_member"]] == [guest_id]


def _add_email(client, email):
    res = client.post("/users/me/emails/", json={"email": email})
    assert res.status_code == 200, res.text
    body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
    return client.post("/users/me/emails/verify/", json=body)


def test_skipped_rows_and_duplicate_emails(client, db, td_user, td_tournament):
    db.add(new_user(email="gone@example.com", status="deactivated"))
    db.commit()
    login(client, "td@test.com", "tdpass")
    form, (shirt, _) = _created(client, db, td_tournament)
    report = _run(
        client,
        form,
        [
            "11/13/2026 10:00:00,ann@example.com,Ann Lee,M,,\n",
            "11/12/2026 10:00:00,ann@example.com,Ann Lee,m,,\n",
            ",not-an-email,Nobody,M,,\n",
            ",gone@example.com,Gone,M,,\n",
        ],
    ).json()
    assert report["imported"] == 1
    skipped = sorted(p["row"] for p in report["problems"] if p["skipped"])
    assert skipped == [3, 4, 5]
    db.expire_all()
    # The newer row wins though it comes first.
    assert _response(db, form, "ann@example.com").submitted_at.day == 13
    assert db.query(User).filter_by(email="gone@example.com").one().status == "deactivated"


def test_reimport_overwrites_people_in_the_file_and_keeps_the_rest(
    client, db, td_user, td_tournament
):
    login(client, "td@test.com", "tdpass")
    form, (shirt, _) = _created(client, db, td_tournament)
    _run(
        client,
        form,
        [",ann@example.com,Ann Lee,M,,\n", ",bo@example.com,Bo Park,M,,\n"],
    )
    report = _run(client, form, [",ann@example.com,Ann Lee,,AM,\n"]).json()
    assert (report["overwritten_responses"], report["new_memberships"]) == (1, 0)
    db.expire_all()
    assert shirt.id not in {a.field_id for a in _response(db, form, "ann@example.com").answers}
    assert shirt.id in {a.field_id for a in _response(db, form, "bo@example.com").answers}


def test_import_writes_through_track_status(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    form, (shirt, grid) = _created(client, db, td_tournament)
    track_id = primary_track_id(db, td_tournament.id)
    attending = {
        "field_key": "track_status_attending",
        "label": "Attending?",
        "question_type": "single_select_radio",
        "config": {
            "required": False,
            "options": [
                {
                    "option_id": "yes",
                    "label": "Yes",
                    "value": [{"id": track_id, "status": "confirmed"}],
                }
            ],
        },
        "import_mapping": {"shape": "column", "columns": [{"header": "Avail [Sun]"}]},
    }
    res = client.put(
        f"/forms/{form.id}/fields/",
        json={"fields": [*_people(db, form), _entry(shirt), _entry(grid), attending]},
    )
    assert res.status_code == 200
    _run(client, form, [",ann@example.com,Ann Lee,M,AM,Yes\n"])
    db.expire_all()
    ann = db.query(User).filter_by(email="ann@example.com").one()
    membership = db.query(TournamentMembership).filter_by(user_id=ann.id).one()
    status = db.query(TournamentMembershipTrackStatus).filter_by(membership_id=membership.id).one()
    assert (status.track_id, status.status) == (track_id, "confirmed")


def test_import_source_rejections(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    form, _ = _created(client, db, td_tournament)
    assert client.post(f"/forms/{form.id}/import/", data={"dry_run": "true"}).status_code == 422
    assert _run(client, form, [], filename="people.xlsx").status_code == 422
    no_email = client.post(
        f"/forms/{form.id}/import/",
        files={"file": ("people.csv", b"Name,Shirt\nAnn,M\n", "text/csv")},
    )
    assert no_email.status_code == 422
    assert "Email Address" in no_email.json()["detail"]
    # The failed run still read the source, so the builder sees its new columns.
    db.expire_all()
    assert db.get(Form, form.id).import_source["headers"] == ["Name", "Shirt"]

    # Without a question landing in Account email, no row can be matched.
    form = db.get(Form, form.id)
    shirt, grid = (f for f in _fields(db, form) if not f.import_mapping.get("lands_in"))
    client.put(f"/forms/{form.id}/fields/", json={"fields": [_entry(shirt), _entry(grid)]})
    unmatched = _run(client, form, [",ann@example.com,Ann Lee,M,AM,PM\n"], dry_run=True)
    assert unmatched.status_code == 422
    assert "Account email" in unmatched.json()["detail"]


def test_imported_answers_show_on_members_and_claim_emails(
    client, db, td_user, td_tournament, other_user, mock_send_email
):
    login(client, "td@test.com", "tdpass")
    form, (shirt, _) = _created(client, db, td_tournament)
    rows = [
        ",ann@example.com,Ann Lee,M,,\n",
        ",other@test.com,Zed Q,M,,\n",
        ",td@test.com,T D,M,,\n",
    ]

    async def fail_for_other(to, *args):
        if to == "other@test.com":
            error = {"Error": {"Code": "MessageRejected", "Message": "Rejected"}}
            raise ClientError(error, "SendEmail")

    mock_send_email.side_effect = fail_for_other
    res = _run(client, form, rows)
    assert (res.json()["sign_up_emails"], res.json()["sign_in_emails"]) == (1, 1)
    # A new account is invited to sign up and an active one to sign in, each linked to the
    # tournament dashboard; td@test.com was already in the tournament, so hears nothing.
    sent = {call.args[0]: call.args[2] for call in mock_send_email.call_args_list}
    assert sent.keys() == {"ann@example.com", "other@test.com"}
    assert "Create account" in sent["ann@example.com"] and "Sign in" in sent["other@test.com"]
    assert (
        f"redirect=%2Fdashboard%2Ftournaments%2F{td_tournament.id}%2Foverview#token="
        in sent["other@test.com"]
    )

    db.expire_all()
    ann = db.query(User).filter_by(email="ann@example.com").one()
    membership = _member(db, td_tournament, "ann@example.com")
    other_membership = _member(db, td_tournament, "other@test.com")
    # Each person gets their own entries: an account only for the one the import created, and
    # each email logged once it's sent or fails for good.
    entries = db.query(AuditLogEntry).filter(AuditLogEntry.action.not_like("form_%")).all()
    logged = {
        (e.action, e.target_type, e.target_id, e.extra_data.get("kind"), e.extra_data.get("status"))
        for e in entries
    }
    assert logged == {
        ("account_created", "user", ann.id, None, None),
        ("member_added", "membership", membership.id, None, None),
        ("member_added", "membership", other_membership.id, None, None),
        ("member_invite_sent", "membership", membership.id, "sign_up", "sent"),
        ("member_invite_sent", "membership", other_membership.id, "sign_in", "failed"),
    }
    custom = client.get(f"/tournaments/{td_tournament.id}/members/{membership.id}/").json()[
        "custom_responses"
    ]
    shirt = next(a for a in custom if a["field_key"] == "shirt")
    assert shirt["value"]["label"] == "M"
    # The email, name and timestamp questions saved to the account, which already shows them.
    assert {a["field_key"] for a in custom} == {"shirt"}
