import pytest

from app.core.form.import_inference import field_keys, infer_fields, infer_identity
from app.core.form.import_sources import Cell, SourceTable
from app.services.google_import import GoogleForm, GoogleQuestion


def _table(headers, *rows):
    return SourceTable(headers=headers, rows=[[Cell(v) for v in row] for row in rows])


def test_infer_identity():
    identity = infer_identity(["Timestamp", "Email Address", "Name", "Phone number", "Shirt"])
    assert identity is not None
    assert (identity.email, identity.full_name, identity.phone, identity.timestamp) == (
        "Email Address",
        "Name",
        "Phone number",
        "Timestamp",
    )
    assert infer_identity(["Name"]) is None

    profile = infer_identity(
        [
            "Email",
            "Name (First Last)",
            "Pronouns",
            "University/Employer",
            "Year in school",
            "Major",
            "Expected graduation year",
            "T-shirt size",
            "Dietary restrictions",
        ]
    )
    assert profile is not None
    assert profile.model_dump(exclude_none=True) == {
        "email": "Email",
        "full_name": "Name (First Last)",
        "pronouns": "Pronouns",
        "affiliation": "University/Employer",
        "student_status": "Year in school",
        "major": "Major",
        "graduation_year": "Expected graduation year",
        "shirt_size": "T-shirt size",
        "dietary_restriction": "Dietary restrictions",
    }

    # Separate status, year, school and employer columns each get their own destination.
    split = infer_identity(["Email", "Student Status", "Year", "School", "Employer"])
    assert split is not None
    assert split.model_dump(exclude_none=True) == {
        "email": "Email",
        "student_status": "Student Status",
        "year_level": "Year",
        "university": "School",
        "employer": "Employer",
    }


def test_columns_without_a_form():
    # Someone submitted twice: a repeat makes a choice, but never of a per-person column.
    table = _table(
        [
            "Email",
            "First name",
            "University",
            "Shirt size",
            "Events",
            "Notes",
            "Avail [Sat]",
            "Avail [Sun]",
        ],
        ["a@x.com", "Ann", "UCLA", "M", "Anatomy, Forensics", "Happy to help", "AM", "PM"],
        ["a@x.com", "Ann", "UCLA", "m", "Anatomy", "Parking?", "PM", ""],
    )
    inferred = infer_fields(table)
    assert [(f.label, f.question_type) for f in inferred.fields] == [
        ("Email", "short_text"),
        ("First name", "short_text"),
        ("University", "short_text"),
        ("Shirt size", "single_select_dropdown"),
        ("Events", "multi_select_checkbox"),
        ("Notes", "short_text"),
        ("Avail", "grid_single"),
    ]
    *_, shirt, events, _, grid = inferred.fields
    # "M" and "m" are one option, matched the way cells are.
    assert [o["label"] for o in shirt.config["options"]] == ["M"]
    assert [o["label"] for o in events.config["options"]] == ["Anatomy", "Forensics"]
    assert [r["label"] for r in grid.config["rows"]] == ["Sat", "Sun"]
    assert [c["label"] for c in grid.config["columns"]] == ["AM", "PM"]
    assert [c.header for c in grid.import_mapping.columns] == ["Avail [Sat]", "Avail [Sun]"]


def test_form_questions_come_first_and_trim_titles():
    form = GoogleForm(
        title="Interest",
        questions=[
            GoogleQuestion(title="Email (school preferred) ", kind="short_text"),
            GoogleQuestion(
                title="Rank ", kind="grid_radio", options=["1st", "2nd"], rows=["A", "B"]
            ),
            GoogleQuestion(title="Shirt", kind="radio", options=["S", "M"], has_other=True),
            GoogleQuestion(title="Not in the sheet", kind="short_text"),
        ],
    )
    table = _table(
        ["Timestamp", "Email (school preferred)", "Extra", "Shirt", "Rank [A]", "Rank [B]"],
        ["1/1/2026", "a@x.com", "x", "S", "1st", "2nd"],
    )
    inferred = infer_fields(table, form)
    assert inferred.identity is not None and inferred.identity.email == "Email (school preferred)"
    assert [(f.label, f.question_type, f.import_mapping.lands_in) for f in inferred.fields] == [
        ("Email (school preferred)", "short_text", "email"),
        ("Rank", "grid_single", None),
        ("Shirt", "single_select_radio", None),
        ("Timestamp", "short_text", "timestamp"),
        ("Extra", "short_text", None),
    ]
    # The form's own questions are marked, so the builder keeps their wording and options.
    assert [bool(f.import_mapping.from_google_form) for f in inferred.fields] == [
        True,
        True,
        True,
        False,
        False,
    ]
    shirt = inferred.fields[2]
    assert [o["label"] for o in shirt.config["options"]] == ["S", "M", "Other"]
    assert shirt.config["options"][-1]["is_other"] is True


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (
            ["Email", "Event pick", "Event-pick", "!!!"],
            ["account_email", "event_pick", "event_pick_2", "column_d"],
        ),
        # Reserved keys would write through to tracks, even when deduped with a suffix.
        (
            ["Email", "Availability 3", "Availability-3", "Lunch 1 Entree"],
            [
                "account_email",
                "column_availability_3",
                "column_availability_3_2",
                "column_lunch_1_entree",
            ],
        ),
    ],
)
def test_field_keys_are_unique(headers, expected):
    table = _table(headers, ["a@x.com", "", "", ""])
    assert field_keys(infer_fields(table).fields) == expected
