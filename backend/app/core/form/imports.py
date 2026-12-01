"""Runs an import: each source row becomes a response to the import form from the person its
email names. A dry run does every write and rolls them back, so it reports exactly what the
real run would do."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import null
from sqlalchemy.orm import Session

from app.core.form import snapshot_answer_value
from app.core.form.import_mapping import RowPerson, normalize, parse_answer, parse_person
from app.core.form.import_sources import Cell, ImportSourceError, SourceTable
from app.core.form.write_through import write_through_reserved_fields
from app.models.models import (
    Form,
    FormAnswer,
    FormField,
    FormResponse,
    TournamentMembership,
    University,
    User,
    utcnow,
)
from app.schemas.form_import import (
    ImportIdentity,
    ImportMapping,
    ImportPerson,
    ImportProblem,
    ImportReport,
)

# An email whose account is in these states attaches; anything else is skipped.
ATTACHABLE_STATUSES = ("active", "invited")


@dataclass
class _Row:
    number: int
    person: RowPerson
    answers: dict[str, Any]


@dataclass
class ImportResult:
    """The report, plus what the real run created, for the audit entry and invite emails."""

    report: ImportReport
    invited_user_ids: list[int] = field(default_factory=list)
    # Who the import added to the tournament: an unclaimed account is asked to sign up, an
    # active one to sign in. People already in the tournament hear nothing.
    sign_up_emails: list[str] = field(default_factory=list)
    sign_in_emails: list[str] = field(default_factory=list)
    membership_ids: list[int] = field(default_factory=list)
    response_ids: list[str] = field(default_factory=list)
    overwritten_response_ids: list[str] = field(default_factory=list)
    membership_id_by_email: dict[str, int] = field(default_factory=dict)
    user_id_by_email: dict[str, int] = field(default_factory=dict)


def identity_of(fields: list[FormField]) -> ImportIdentity:
    """The column each destination reads, from the questions that land in one."""
    columns = {
        f.import_mapping["lands_in"]: f.import_mapping["columns"][0]["header"]
        for f in fields
        if f.import_mapping and f.import_mapping.get("lands_in")
    }
    if "email" not in columns:
        raise ImportSourceError("No question lands in Account email, so rows can't be matched.")
    return ImportIdentity.model_validate(columns)


def _missing_columns(identity: ImportIdentity, fields: list[FormField], headers: set[str]):
    if identity.email not in headers:
        raise ImportSourceError(f"The source has no column named {identity.email!r}.")
    problems = []
    for f in fields:
        assert f.import_mapping is not None
        absent = [c["header"] for c in f.import_mapping["columns"] if c["header"] not in headers]
        if absent:
            problems.append(
                ImportProblem(
                    row=None,
                    message=f"{f.label}: the source has no column {absent[0]!r}, so its answers "
                    "are left out where it would be read",
                )
            )
    return problems


def _universities(db: Session) -> dict[str, int]:
    found: dict[str, int] = {}
    for university in db.query(University).all():
        found[normalize(university.name)] = university.id
        if university.abbreviation:
            found.setdefault(normalize(university.abbreviation), university.id)
    return found


def _parse_rows(
    table: SourceTable,
    identity: ImportIdentity,
    fields: list[FormField],
    timezone: str,
    universities: dict[str, int],
) -> tuple[list[_Row], list[ImportProblem]]:
    mappings = {f.id: ImportMapping.model_validate(f.import_mapping) for f in fields}
    rows: list[_Row] = []
    problems: list[ImportProblem] = []
    for index, cells in enumerate(table.rows):
        number = index + 2
        by_header: dict[str, Cell] = dict(zip(table.headers, cells, strict=True))
        person = parse_person(identity, by_header, timezone, universities)
        if person.email is None:
            # The email problem comes first; nothing else matters for a row that won't import.
            problems.append(ImportProblem(row=number, message=person.problems[0], skipped=True))
            continue
        problems += [
            ImportProblem(row=number, email=person.email, message=m) for m in person.problems
        ]
        answers = {}
        for f in fields:
            parsed = parse_answer(
                f.question_type, f.config or {}, f.label, mappings[f.id], by_header
            )
            problems += [
                ImportProblem(row=number, email=person.email, message=m) for m in parsed.problems
            ]
            if parsed.value is not None:
                answers[f.id] = parsed.value
        rows.append(_Row(number, person, answers))
    return rows, problems


def _latest_per_email(rows: list[_Row]) -> tuple[list[_Row], list[ImportProblem]]:
    """The newest row for each email by timestamp, a missing one counting as oldest; among
    equals, the later row."""

    def newness(row: _Row):
        stamp = row.person.submitted_at
        return (stamp is not None, stamp or datetime.min.replace(tzinfo=UTC), row.number)

    kept: dict[str, _Row] = {}
    for row in rows:
        assert row.person.email is not None
        current = kept.get(row.person.email)
        if current is None or newness(row) > newness(current):
            kept[row.person.email] = row
    winners = {id(r) for r in kept.values()}
    problems = [
        ImportProblem(
            row=row.number,
            email=row.person.email,
            message=f"row {kept[row.person.email].number} has the same email and is newer",
            skipped=True,
        )
        for row in rows
        if id(row) not in winners and row.person.email is not None
    ]
    return list(kept.values()), problems


def run_import(
    db: Session, form: Form, table: SourceTable, timezone: str, dry_run: bool
) -> ImportResult:
    """Writes every row's person, membership, response and write-through. Doesn't commit or
    roll back; the caller does one or the other by `dry_run`."""
    assert form.import_source is not None and form.tournament_id is not None
    fields = (
        db.query(FormField)
        .filter(FormField.form_id == form.id, FormField.is_archived == False)  # noqa: E712
        .order_by(FormField.order)
        .all()
    )
    mapped = [f for f in fields if f.import_mapping]
    identity = identity_of(mapped)
    problems = _missing_columns(identity, mapped, set(table.headers))
    present = [
        f
        for f in mapped
        if f.import_mapping is not None
        and all(c["header"] in table.headers for c in f.import_mapping["columns"])
    ]
    parsed, row_problems = _parse_rows(table, identity, present, timezone, _universities(db))
    rows, duplicate_problems = _latest_per_email(parsed)
    problems += row_problems + duplicate_problems

    users = {
        u.email: u
        for u in db.query(User).filter(User.email.in_([r.person.email for r in rows])).all()
    }
    memberships = {
        m.user_id: m
        for m in db.query(TournamentMembership).filter(
            TournamentMembership.tournament_id == form.tournament_id,
            TournamentMembership.user_id.in_([u.id for u in users.values()]),
        )
    }
    result = ImportResult(
        report=ImportReport(
            dry_run=dry_run,
            rows=len(table.rows),
            imported=0,
            invited_users=0,
            existing_users=0,
            new_memberships=0,
            overwritten_responses=0,
            problems=[],
        )
    )
    report = result.report

    for row in sorted(rows, key=lambda r: r.number):
        person = row.person
        assert person.email is not None
        user = users.get(person.email)
        if user is not None and user.status not in ATTACHABLE_STATUSES:
            problems.append(
                ImportProblem(
                    row=row.number,
                    email=person.email,
                    message=f"the account for this email is {user.status}",
                    skipped=True,
                )
            )
            continue
        new_account = user is None
        if user is None:
            problems += [
                ImportProblem(row=row.number, email=person.email, message=m)
                for m in person.profile_problems
            ]
            user = User(
                email=person.email,
                first_name=person.first_name,
                last_name=person.last_name,
                phone=person.phone,
                status="invited",
                **person.profile,
            )
            db.add(user)
            db.flush()
            report.invited_users += 1
            result.invited_user_ids.append(user.id)
        else:
            report.existing_users += 1

        membership = memberships.get(user.id)
        new_member = membership is None
        if membership is None:
            # An account that existed before this import holds a profile the TD didn't supply, so
            # its owner has to accept before staff see it. A new account's came from this sheet.
            # null(), not None, which the column's default would replace.
            membership = TournamentMembership(
                user_id=user.id,
                tournament_id=form.tournament_id,
                source="import",
                accepted_at=utcnow() if new_account else null(),
            )
            db.add(membership)
            db.flush()
            report.new_memberships += 1
            result.membership_ids.append(membership.id)
            if user.status == "invited":
                result.sign_up_emails.append(user.email)
            else:
                result.sign_in_emails.append(user.email)

        existing = (
            db.query(FormResponse)
            .filter(FormResponse.form_id == form.id, FormResponse.membership_id == membership.id)
            .first()
        )
        if existing is not None:
            result.overwritten_response_ids.append(existing.id)
            db.delete(existing)
            db.flush()
            report.overwritten_responses += 1

        submitted_at = person.submitted_at or utcnow()
        response = FormResponse(
            form_id=form.id,
            membership_id=membership.id,
            submitted_at=submitted_at,
            updated_at=submitted_at,
        )
        db.add(response)
        db.flush()
        by_id = {f.id: f for f in present}
        for field_id, value in row.answers.items():
            f = by_id[field_id]
            db.add(
                FormAnswer(
                    response_id=response.id,
                    field_id=f.id,
                    value=snapshot_answer_value(f, value),
                    question_type=f.question_type,
                    field_key=f.field_key,
                    answered_at=submitted_at,
                )
            )
        write_through_reserved_fields(db, membership, present, row.answers, response)
        result.response_ids.append(response.id)
        result.membership_id_by_email[user.email] = membership.id
        result.user_id_by_email[user.email] = user.id
        report.people.append(
            ImportPerson(
                row=row.number,
                email=user.email,
                name=f"{user.first_name or ''} {user.last_name or ''}".strip(),
                new_account=new_account,
                new_member=new_member,
                replaces_response=existing is not None,
            )
        )
        report.imported += 1

    db.flush()
    report.sign_up_emails = len(result.sign_up_emails)
    report.sign_in_emails = len(result.sign_in_emails)
    report.problems = sorted(problems, key=lambda p: (p.row or 0, p.skipped is False))
    return result
