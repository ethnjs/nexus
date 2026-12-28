"""Tests for /universities and /admin/universities endpoints."""

import uuid

import pytest

from app.core.universities import university_for_email
from app.models.models import AlumniChapter, TournamentTrack, University
from tests.conftest import add_email, login


def _university(db, **kwargs):
    defaults = {
        "name": f"Test University {uuid.uuid4()}",
        "abbreviation": "TU",
        "location": "Test City",
    }
    defaults.update(kwargs)
    university = University(**defaults)
    db.add(university)
    db.commit()
    db.refresh(university)
    return university


# ---------------------------------------------------------------------------
# GET /universities/ — public
# ---------------------------------------------------------------------------


def test_get_universities_returns_created_university(client, db):
    university = _university(db)
    res = client.get("/universities/")
    assert res.status_code == 200
    assert any(item["name"] == university.name for item in res.json())


# ---------------------------------------------------------------------------
# POST /admin/universities/ — admin only
# ---------------------------------------------------------------------------


def test_create_university_creates_record(client, admin_user, db):
    login(client, "admin@test.com", "adminpass")
    unique_name = f"New University {uuid.uuid4()}"
    res = client.post(
        "/admin/universities/",
        json={
            "name": unique_name,
            "abbreviation": "NU",
            "location": "Nowhere",
        },
    )
    assert res.status_code == 201
    data = res.json()
    assert data["name"] == unique_name
    assert data["abbreviation"] == "NU"
    assert data["location"] == "Nowhere"

    fetched = db.query(University).filter_by(id=data["id"]).first()
    assert fetched is not None
    assert fetched.name == unique_name


def test_create_university_rejects_duplicate_name(client, admin_user, db):
    login(client, "admin@test.com", "adminpass")
    unique_name = f"Duplicate University {uuid.uuid4()}"
    body = {"name": unique_name, "abbreviation": "DU", "location": "City"}

    assert client.post("/admin/universities/", json=body).status_code == 201
    assert client.post("/admin/universities/", json=body).status_code == 409


def test_create_university_non_admin_forbidden(client, td_user):
    login(client, "td@test.com", "tdpass")
    res = client.post("/admin/universities/", json={"name": "Sneaky U"})
    assert res.status_code == 403


def test_create_university_unauthenticated(client):
    res = client.post("/admin/universities/", json={"name": "Sneaky U"})
    assert res.status_code == 401


# ---------------------------------------------------------------------------
# PATCH /admin/universities/{university_id}/ — admin only
# ---------------------------------------------------------------------------


def test_update_university_admin_can_change_fields(client, admin_user, db):
    university = _university(db)
    login(client, "admin@test.com", "adminpass")

    res = client.patch(
        f"/admin/universities/{university.id}/",
        json={"abbreviation": "NEW", "location": "Elsewhere"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["abbreviation"] == "NEW"
    assert data["location"] == "Elsewhere"

    refreshed = db.query(University).filter_by(id=university.id).first()
    assert refreshed.abbreviation == "NEW"
    assert refreshed.location == "Elsewhere"


def test_update_university_not_found(client, admin_user):
    login(client, "admin@test.com", "adminpass")
    assert client.patch("/admin/universities/9999/", json={"abbreviation": "X"}).status_code == 404


def test_update_university_non_admin_forbidden(client, td_user, db):
    university = _university(db)
    login(client, "td@test.com", "tdpass")
    assert (
        client.patch(
            f"/admin/universities/{university.id}/", json={"abbreviation": "X"}
        ).status_code
        == 403
    )


def test_update_university_unauthenticated(client, db):
    university = _university(db)
    assert (
        client.patch(
            f"/admin/universities/{university.id}/", json={"abbreviation": "X"}
        ).status_code
        == 401
    )


# ---------------------------------------------------------------------------
# Email domains
# ---------------------------------------------------------------------------


def test_domains_are_cleaned_and_editable(client, admin_user, db):
    login(client, "admin@test.com", "adminpass")
    body = {"name": "Domain U", "email_domains": [" @Domain.edu ", "domain.edu", "du.org"]}
    created = client.post("/admin/universities/", json=body).json()
    assert created["email_domains"] == ["domain.edu", "du.org"]

    url = f"/admin/universities/{created['id']}/"
    assert client.patch(url, json={"location": "Here"}).json()["email_domains"] == [
        "domain.edu",
        "du.org",
    ]
    assert client.patch(url, json={"email_domains": ["du.org"]}).status_code == 200
    assert client.patch(url, json={"email_domains": []}).json()["email_domains"] == []


@pytest.mark.parametrize("domain", ["edu", "jo@ucla.edu", "", "gmail.com"])
def test_bad_domain_rejected(client, admin_user, db, domain):
    login(client, "admin@test.com", "adminpass")
    res = client.post("/admin/universities/", json={"name": "Bad U", "email_domains": [domain]})
    assert res.status_code == 422


def test_domain_of_another_university_refused(client, admin_user, db):
    owner = _university(db, email_domains=["taken.edu"])
    other = _university(db)
    login(client, "admin@test.com", "adminpass")
    res = client.patch(f"/admin/universities/{other.id}/", json={"email_domains": ["Taken.edu"]})
    assert res.status_code == 409
    assert owner.name in res.json()["detail"]
    body = {"name": "New U", "email_domains": ["taken.edu"]}
    assert client.post("/admin/universities/", json=body).status_code == 409


def test_domain_matching():
    parent = University(name="Parent", email_domains=["state.edu"])
    child = University(name="Child", email_domains=["med.state.edu"])
    both = [parent, child]
    assert university_for_email(both, "jo@state.edu") is parent
    assert university_for_email(both, "jo@Alumni.State.edu") is parent
    assert university_for_email(both, "jo@x.med.state.edu") is child
    assert university_for_email(both, "jo@notstate.edu") is None


# ---------------------------------------------------------------------------
# suggested_university on GET /users/me/?full=true
# ---------------------------------------------------------------------------


def _suggested(client) -> str | None:
    suggested = client.get("/users/me/?full=true").json()["suggested_university"]
    return suggested and suggested["name"]


def test_suggests_from_verified_emails(client, td_user, db):
    _university(db, name="A", email_domains=["a.edu"])
    _university(db, name="B", email_domains=["b.edu"])
    login(client, "td@test.com", "tdpass")
    assert _suggested(client) is None

    add_email(db, td_user, "td@b.edu", verified=False)
    assert _suggested(client) is None
    add_email(db, td_user, "td@a.edu")
    assert _suggested(client) == "A"
    add_email(db, td_user, "td2@b.edu")
    assert _suggested(client) is None

    _university(db, name="Primary", email_domains=["test.com"])
    assert _suggested(client) == "Primary"


def test_no_suggestion_once_status_or_university_is_set(client, td_user, db):
    university = _university(db, email_domains=["test.com"])
    login(client, "td@test.com", "tdpass")
    assert _suggested(client) == university.name
    client.patch("/users/me/", json={"student_status": "Non-Student"})
    assert _suggested(client) is None
    client.patch("/users/me/", json={"student_status": None, "university_id": university.id})
    assert _suggested(client) is None


# ---------------------------------------------------------------------------
# DELETE /admin/universities/{university_id}/ — admin only
# ---------------------------------------------------------------------------


def test_delete_university_removes_record(client, admin_user, db):
    university = _university(db)
    login(client, "admin@test.com", "adminpass")

    res = client.delete(f"/admin/universities/{university.id}/")
    assert res.status_code == 204
    assert db.query(University).filter_by(id=university.id).first() is None


def test_delete_university_referenced_by_chapter_conflicts(client, admin_user, db):
    university = _university(db)
    db.add(AlumniChapter(name="Test Chapter", university_id=university.id))
    db.commit()
    login(client, "admin@test.com", "adminpass")

    res = client.delete(f"/admin/universities/{university.id}/")
    assert res.status_code == 409
    assert db.query(University).filter_by(id=university.id).first() is not None


def test_delete_university_referenced_by_user_conflicts(client, admin_user, db, td_user):
    university = _university(db)
    td_user.university_id = university.id
    db.commit()
    login(client, "admin@test.com", "adminpass")

    res = client.delete(f"/admin/universities/{university.id}/")
    assert res.status_code == 409
    assert db.query(University).filter_by(id=university.id).first() is not None


def test_delete_university_referenced_by_track_conflicts(client, admin_user, db, td_tournament):
    """A track is the third referrer. Before this check the delete went
    through, SQLAlchemy nulled the track's university_id, and the track was
    left with neither a university nor a location — which the model's own
    XOR validator rejects, surfacing as a 500."""
    university = _university(db)
    track = db.query(TournamentTrack).filter_by(tournament_id=td_tournament.id).first()
    # A track holds exactly one of university_id/location, never both.
    track.location = None
    track.university_id = university.id
    db.commit()
    login(client, "admin@test.com", "adminpass")

    res = client.delete(f"/admin/universities/{university.id}/")
    assert res.status_code == 409
    assert db.query(University).filter_by(id=university.id).first() is not None


def test_delete_university_not_found(client, admin_user):
    login(client, "admin@test.com", "adminpass")
    assert client.delete("/admin/universities/9999/").status_code == 404


def test_delete_university_non_admin_forbidden(client, td_user, db):
    university = _university(db)
    login(client, "td@test.com", "tdpass")
    assert client.delete(f"/admin/universities/{university.id}/").status_code == 403


def test_delete_university_unauthenticated(client, db):
    university = _university(db)
    assert client.delete(f"/admin/universities/{university.id}/").status_code == 401
