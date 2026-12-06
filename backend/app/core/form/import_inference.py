"""Proposes an import form's questions from a source table, and from the Google Form behind it
when there is one. The TD then adjusts them in the form builder."""

import re
import secrets
from dataclasses import dataclass
from typing import Any

from app.core.form import slugify
from app.core.form.import_mapping import DESTINATION_QUESTION_TYPES, PICK_SEPARATOR, normalize
from app.core.form.import_sources import SourceTable, column_letter
from app.core.form.validation import TOURNAMENT_PRESET_FIELD_KEY_PATTERNS
from app.schemas.form_import import ImportColumn, ImportIdentity, ImportMapping
from app.services.google_import import GoogleForm, GoogleQuestion

# A column with this many distinct answers or fewer, some repeated, reads as a choice.
MAX_INFERRED_OPTIONS = 12
LONG_TEXT_LENGTH = 200
DEFAULT_MAX_LENGTH = 500
OTHER_LABEL = "Other"

_GRID_HEADER = re.compile(r"^(.*\S)\s*\[(.+)\]$")

# Identity columns whose answers differ per person. A repeat in an early sheet would make them a
# dropdown that every later re-import's new answers miss.
FREE_TEXT_DESTINATIONS = (
    "email",
    "first_name",
    "last_name",
    "full_name",
    "phone",
    "timestamp",
    "affiliation",
    "university",
    "employer",
    "major",
    "dietary_restriction",
)


@dataclass
class InferredField:
    label: str
    question_type: str
    config: dict[str, Any]
    import_mapping: ImportMapping
    description: str | None = None


@dataclass
class InferredImport:
    """`identity` is None when no column looks like an email; the TD then picks one."""

    identity: ImportIdentity | None
    fields: list[InferredField]


def _choice(label: str, **extra: Any) -> dict[str, Any]:
    return {"option_id": secrets.token_hex(5), "value": label, "label": label, **extra}


def _choices(labels: list[str]) -> list[dict[str, Any]]:
    return [_choice(label) for label in dict.fromkeys(labels)]


def infer_identity(headers: list[str], email: str | None = None) -> ImportIdentity | None:
    """`email` names the email column when the TD has picked one."""

    def find(test) -> str | None:
        return next((h for h in headers if test(normalize(h))), None)

    email = email or find(lambda h: "email" in h)
    if email is None:
        return None
    first = find(lambda h: "first name" in h)
    last = find(lambda h: "last name" in h)
    graduation = find(lambda h: "graduat" in h and "year" in h)

    def names(h: str, words: tuple[str, ...]) -> bool:
        # "Email (school preferred)" is the email column, not a school.
        return "email" not in h and any(w in h for w in words)

    school_words = ("university", "college", "school")
    employer_words = ("employer", "company", "workplace")
    # A column naming only a school or only an employer is that one; a column naming both
    # (or "affiliation") is decided per row by the student status.
    university = find(
        lambda h: names(h, school_words) and not names(h, employer_words) and "year" not in h
    )
    employer = find(lambda h: names(h, employer_words) and not names(h, school_words))
    return ImportIdentity(
        email=email,
        first_name=first,
        last_name=last,
        full_name=None
        if first or last
        else find(
            lambda h: (
                h in ("name", "full name", "your name", "first and last name")
                or h.startswith(("name (", "full name ("))
            )
        ),
        phone=find(lambda h: "phone" in h),
        timestamp=find(lambda h: h == "timestamp"),
        pronouns=find(lambda h: "pronoun" in h),
        affiliation=None
        if university or employer
        else find(
            lambda h: any(
                w in h for w in ("affiliation", "university", "employer", "college", "organization")
            )
        ),
        university=university,
        employer=employer,
        student_status=find(
            lambda h: any(w in h for w in ("year in school", "student status", "class standing"))
        ),
        year_level=find(lambda h: h in ("year", "year level", "year of study", "school year")),
        major=find(lambda h: "major" in h),
        graduation_year=graduation,
        shirt_size=find(lambda h: "shirt size" in h or "t-shirt" in h),
        dietary_restriction=find(lambda h: "dietary" in h or "allerg" in h),
    )


def _land(fields: list[InferredField], identity: ImportIdentity) -> None:
    """Points each person column's question at its destination. A question whose type takes no
    destination keeps none."""
    destination = {header: key for key, header in identity.model_dump().items() if header}
    for f in fields:
        mapping = f.import_mapping
        key = destination.get(mapping.columns[0].header) if mapping.shape == "column" else None
        if key is not None and f.question_type in DESTINATION_QUESTION_TYPES:
            mapping.lands_in = key


# ---------------------------------------------------------------------------
# From a Google Form
# ---------------------------------------------------------------------------

_KIND_TYPES = {
    "short_text": "short_text",
    "long_text": "long_text",
    "date": "short_text",
    "time": "short_text",
    "radio": "single_select_radio",
    "scale": "single_select_radio",
    "dropdown": "single_select_dropdown",
    "checkbox": "multi_select_checkbox",
    "grid_radio": "grid_single",
    "grid_checkbox": "grid_multiple",
}


def _from_question(question: GoogleQuestion, headers: set[str]) -> InferredField | None:
    """None when the sheet has no column for the question."""
    title = question.title.strip()
    question_type = _KIND_TYPES[question.kind]
    if question_type in ("grid_single", "grid_multiple"):
        rows = _choices([r.strip() for r in question.rows])
        columns = [
            ImportColumn(header=f"{title} [{row['label']}]", option_id=row["option_id"])
            for row in rows
            if f"{title} [{row['label']}]" in headers
        ]
        if not columns:
            return None
        return InferredField(
            label=title,
            question_type=question_type,
            description=question.description,
            config={
                "required": False,
                "rows": rows,
                "columns": _choices([c.strip() for c in question.options]),
            },
            import_mapping=ImportMapping(shape="grid", columns=columns, from_google_form=True),
        )

    if title not in headers:
        return None
    config: dict[str, Any] = {"required": False}
    if question_type in ("short_text", "long_text"):
        config["max_length"] = DEFAULT_MAX_LENGTH
    else:
        config["options"] = _choices([o.strip() for o in question.options])
        if question.has_other:
            config["options"].append(_choice(OTHER_LABEL, is_other=True))
    return InferredField(
        label=title,
        question_type=question_type,
        description=question.description,
        config=config,
        import_mapping=ImportMapping(
            shape="column", columns=[ImportColumn(header=title)], from_google_form=True
        ),
    )


# ---------------------------------------------------------------------------
# From the columns alone
# ---------------------------------------------------------------------------


def _distinct(values: list[str]) -> list[str]:
    """First-seen order, matched as cells are: ignoring case and spacing."""
    seen: dict[str, str] = {}
    for value in values:
        seen.setdefault(normalize(value), value)
    return list(seen.values())


def _pieces(values: list[str]) -> list[str]:
    return [p.strip() for v in values for p in v.split(PICK_SEPARATOR) if p.strip()]


def _from_column(header: str, values: list[str], free_text: bool = False) -> InferredField:
    mapping = ImportMapping(shape="column", columns=[ImportColumn(header=header)])
    pieces = _distinct(_pieces(values))
    if (
        not free_text
        and any(PICK_SEPARATOR in v for v in values)
        and len(pieces) <= MAX_INFERRED_OPTIONS
    ):
        return InferredField(
            label=header,
            question_type="multi_select_checkbox",
            config={"required": False, "options": _choices(pieces)},
            import_mapping=mapping,
        )
    distinct = _distinct(values)
    if (
        not free_text
        and values
        and len(distinct) <= MAX_INFERRED_OPTIONS
        and len(distinct) < len(values)
    ):
        return InferredField(
            label=header,
            question_type="single_select_dropdown",
            config={"required": False, "options": _choices(distinct)},
            import_mapping=mapping,
        )
    longest = max((len(v) for v in values), default=0)
    return InferredField(
        label=header,
        question_type="long_text" if longest > LONG_TEXT_LENGTH else "short_text",
        config={"required": False, "max_length": max(DEFAULT_MAX_LENGTH, longest)},
        import_mapping=mapping,
    )


def _from_grid_columns(
    title: str, columns: list[tuple[str, str]], cells: list[str]
) -> InferredField:
    """`columns` pairs each header with its row label, as Google names a grid's columns."""
    multiple = any(PICK_SEPARATOR in c for c in cells)
    rows = _choices([row for _, row in columns])
    row_ids = {row["label"]: row["option_id"] for row in rows}
    return InferredField(
        label=title,
        question_type="grid_multiple" if multiple else "grid_single",
        config={
            "required": False,
            "rows": rows,
            "columns": _choices(_distinct(_pieces(cells) if multiple else cells)),
        },
        import_mapping=ImportMapping(
            shape="grid",
            columns=[ImportColumn(header=h, option_id=row_ids[row]) for h, row in columns],
        ),
    )


def infer_fields(
    table: SourceTable, form: GoogleForm | None = None, email_column: str | None = None
) -> InferredImport:
    """The Google Form's questions in its order, then any column the form didn't cover, in
    column order. Person columns' questions land in their destinations."""
    identity = infer_identity(table.headers, email_column)
    free_text = (
        {getattr(identity, key) for key in FREE_TEXT_DESTINATIONS}
        if identity is not None
        else set()
    )
    remaining = list(table.headers)
    fields: list[InferredField] = []

    if form is not None:
        available = set(remaining)
        for question in form.questions:
            inferred = _from_question(question, available)
            if inferred is not None:
                fields.append(inferred)
                used = {c.header for c in inferred.import_mapping.columns}
                remaining = [h for h in remaining if h not in used]
                available -= used

    values = {
        h: [row[i].text for row in table.rows if row[i].text] for i, h in enumerate(table.headers)
    }
    grids: dict[str, list[tuple[str, str]]] = {}
    for header in remaining:
        match = _GRID_HEADER.match(header)
        if match:
            grids.setdefault(match.group(1), []).append((header, match.group(2).strip()))

    done: set[str] = set()
    for header in remaining:
        if header in done:
            continue
        match = _GRID_HEADER.match(header)
        title = match.group(1) if match else None
        group = grids[title] if title is not None else []
        if title is not None and len(group) > 1:
            cells = [v for h, _ in group for v in values[h]]
            if len(_distinct(_pieces(cells))) <= MAX_INFERRED_OPTIONS:
                fields.append(_from_grid_columns(title, group, cells))
                done.update(h for h, _ in group)
                continue
        fields.append(_from_column(header, values[header], header in free_text))
        done.add(header)
    for f in fields:
        f.label = f.label[:255]  # FormField.label's length; the mapping keeps the full header
    if identity is not None:
        _land(fields, identity)
    return InferredImport(identity=identity, fields=fields)


def field_keys(fields: list[InferredField]) -> list[str]:
    """A unique key per field, slugified from its label; `account_<destination>` for a question
    saved to the account, whose key shows on no member record."""
    keys: list[str] = []
    for i, f in enumerate(fields):
        lands_in = f.import_mapping.lands_in
        base = (
            f"account_{lands_in}"
            if lands_in
            else slugify(f.label) or f"column_{column_letter(i).lower()}"
        )
        # A reserved key would write through to tracks; an imported column never should.
        if any(p.match(base) for p in TOURNAMENT_PRESET_FIELD_KEY_PATTERNS):
            base = f"column_{base}"[:64]
        key, n = base, 2
        while key in keys:
            suffix = f"_{n}"
            key, n = base[: 64 - len(suffix)] + suffix, n + 1
        keys.append(key)
    return keys
