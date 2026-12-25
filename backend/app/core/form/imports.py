"""Runs an import: each source row becomes a response to the import form, from a pending member
or, when the import adds guests (`ImportSource.as_guests`), a guest. A dry run does every write
and rolls them back, so it reports exactly what the real run would do."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import null
from sqlalchemy.orm import Session, selectinload

from app.core.email_suppression import suppressed_emails
from app.core.form import snapshot_answer_value
from app.core.form.import_mapping import RowPerson, normalize, parse_answer, parse_person
from app.core.form.import_sources import Cell, ImportSourceError, SourceTable
from app.core.form.write_through import write_through_reserved_fields
from app.core.tournament.guests import departed_people, make_pending, set_person
from app.core.tournament.invitations import already_invited
from app.core.user_emails import new_user
from app.models.models import (
    Form,
    FormAnswer,
    FormField,
    FormResponse,
    TournamentMembership,
    University,
    User,
    UserEmail,
    utcnow,
)
from app.schemas.form_import import (
    ImportHeldBack,
    ImportIdentity,
    ImportMapping,
    ImportPerson,
    ImportProblem,
    ImportReport,
    ImportSource,
)
from app.services.email_service import InvitationKind

# An email whose account is in these states can become a pending member; anything else is skipped.
ATTACHABLE_STATUSES = ("active", "invited")
UNDELIVERABLE = "this email bounced or reported an invite as spam, so it can't be invited"


@dataclass
class _Row:
    number: int
    person: RowPerson
    answers: dict[str, Any]


@dataclass
class ImportResult:
    """The report, plus what the real run created, for the audit entries and emails."""

    report: ImportReport
    invited_user_ids: list[int] = field(default_factory=list)
    # By row, for each person `invited`: one whose account is unclaimed is asked to sign up, one
    # with an active account to sign in.
    invite_kind_by_row: dict[int, InvitationKind] = field(default_factory=dict)
    membership_ids: list[int] = field(default_factory=list)
    # Guests who had declined, now pending again.
    reinvited_rows: set[int] = field(default_factory=set)
    response_ids: list[str] = field(default_factory=list)
    overwritten_response_ids: list[str] = field(default_factory=list)
    membership_id_by_row: dict[int, int] = field(default_factory=dict)
    # The accounts the import created, by row.
    user_id_by_row: dict[int, int] = field(default_factory=dict)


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
    as_guests: bool,
) -> tuple[list[_Row], list[ImportProblem]]:
    mappings = {f.id: ImportMapping.model_validate(f.import_mapping) for f in fields}
    rows: list[_Row] = []
    problems: list[ImportProblem] = []
    for index, cells in enumerate(table.rows):
        number = index + 2
        by_header: dict[str, Cell] = dict(zip(table.headers, cells, strict=True))
        person = parse_person(identity, by_header, timezone, universities)
        named = bool(person.first_name or person.last_name)
        if person.email is None and not (as_guests and named):
            # The email problem comes first; nothing else matters for a row that won't import.
            message = person.problems[0] + (" and no name" if as_guests else "")
            problems.append(ImportProblem(row=number, message=message, skipped=True))
            continue
        # A guest needs no email, so a blank one isn't worth reporting; an unreadable one is.
        row_problems = [m for m in person.problems if not (as_guests and m == "no email")]
        problems += [ImportProblem(row=number, email=person.email, message=m) for m in row_problems]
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


def _name_key(first_name: str | None, last_name: str | None) -> tuple[str, str]:
    return normalize(first_name or ""), normalize(last_name or "")


def _full_name(person: RowPerson) -> str:
    return f"{person.first_name or ''} {person.last_name or ''}".strip()


def _held_back_key(person: RowPerson) -> str:
    return person.email if person.email is not None else normalize(_full_name(person))


def _same_person_key(person: RowPerson) -> tuple[str, ...]:
    """Rows with the same email are one person; without one (a guest), the same name."""
    if person.email is not None:
        return ("email", person.email)
    return ("name", *_name_key(person.first_name, person.last_name))


def _latest_per_person(rows: list[_Row]) -> tuple[list[_Row], list[ImportProblem]]:
    """The newest row for each person by timestamp, a missing one counting as oldest; among
    equals, the later row."""

    def newness(row: _Row):
        stamp = row.person.submitted_at
        return (stamp is not None, stamp or datetime.min.replace(tzinfo=UTC), row.number)

    kept: dict[tuple[str, ...], _Row] = {}
    for row in rows:
        key = _same_person_key(row.person)
        current = kept.get(key)
        if current is None or newness(row) > newness(current):
            kept[key] = row
    winners = {id(r) for r in kept.values()}
    problems = []
    for row in rows:
        if id(row) in winners:
            continue
        key = _same_person_key(row.person)
        problems.append(
            ImportProblem(
                row=row.number,
                email=row.person.email,
                message=f"row {kept[key].number} has the same {key[0]} and is newer",
                skipped=True,
            )
        )
    return list(kept.values()), problems


def run_import(
    db: Session,
    form: Form,
    table: SourceTable,
    timezone: str,
    dry_run: bool,
    add_back: set[str],
) -> ImportResult:
    """Writes every row's person, membership, response and write-through. Doesn't commit or
    roll back; the caller does one or the other by `dry_run`. Doesn't queue the invitations
    either, only says who gets one. `add_back` holds the keys (`_held_back_key`) of people to add
    or invite though they declined, left or were removed."""
    assert form.import_source is not None and form.tournament_id is not None
    as_guests = ImportSource.model_validate(form.import_source).as_guests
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
    parsed, row_problems = _parse_rows(
        table, identity, present, timezone, _universities(db), as_guests
    )
    rows, duplicate_problems = _latest_per_person(parsed)
    problems += row_problems + duplicate_problems

    emails = [r.person.email for r in rows if r.person.email is not None]
    accounts = (
        db.query(UserEmail.email, User)
        .join(User, User.id == UserEmail.user_id)
        .filter(UserEmail.email.in_(emails), UserEmail.is_primary)
    )
    users: dict[str, User] = {email: user for email, user in accounts}
    members = (
        db.query(TournamentMembership)
        .options(selectinload(TournamentMembership.person))
        .filter(TournamentMembership.tournament_id == form.tournament_id)
        .all()
    )
    by_user = {m.user_id: m for m in members if m.user_id is not None}
    by_entered_email = {
        m.person.email.lower(): m for m in members if m.person and m.person.email is not None
    }
    unemailed_guests: dict[tuple[str, str], list[TournamentMembership]] = {}
    for m in members:
        if m.is_guest and m.person is not None and m.person.email is None:
            key = _name_key(m.person.first_name, m.person.last_name)
            unemailed_guests.setdefault(key, []).append(m)

    suppressed = suppressed_emails(db, emails)
    already = already_invited(db, form.tournament_id, emails)
    departed = {
        email.lower() if email is not None else normalize(name): reason
        for email, name, reason in departed_people(db, form.tournament_id)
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
        user = users.get(person.email) if person.email is not None else None
        if person.email is not None:
            membership = (
                by_user.get(user.id) if user is not None else None
            ) or by_entered_email.get(person.email)
        else:
            matches = unemailed_guests.get(_name_key(person.first_name, person.last_name), [])
            if len(matches) > 1:
                problems.append(
                    ImportProblem(
                        row=row.number,
                        message=f"{len(matches)} guests without an email have this name",
                        skipped=True,
                    )
                )
                continue
            membership = matches[0] if matches else None

        new_member = membership is None
        new_account = False
        reinvite_kind: InvitationKind | None = None
        key = _held_back_key(person)
        if membership is None and not as_guests:
            assert person.email is not None
            if user is not None and user.status not in ATTACHABLE_STATUSES:
                problems.append(
                    ImportProblem(
                        row=row.number,
                        email=person.email,
                        message="this email can't be added",
                        skipped=True,
                    )
                )
                continue
            if person.email in suppressed:
                problems.append(
                    ImportProblem(
                        row=row.number, email=person.email, message=UNDELIVERABLE, skipped=True
                    )
                )
                continue
        if membership is None and key in departed:
            added = key in add_back
            report.held_back.append(
                ImportHeldBack(
                    key=key,
                    row=row.number,
                    email=person.email,
                    name=_full_name(person),
                    reason=departed[key],
                    added=added,
                )
            )
            if not added:
                problems.append(
                    ImportProblem(
                        row=row.number,
                        email=person.email,
                        message="left this tournament"
                        if departed[key] == "left"
                        else "was removed from this tournament",
                        skipped=True,
                    )
                )
                continue
        if membership is None and not as_guests:
            if user is None:
                assert person.email is not None
                user = new_user(
                    email=person.email,
                    first_name=person.first_name,
                    last_name=person.last_name,
                    phone=person.phone,
                    status="invited",
                    **person.profile,
                )
                db.add(user)
                db.flush()
                new_account = True
                report.invited_users += 1
                result.invited_user_ids.append(user.id)
                result.user_id_by_row[row.number] = user.id
            # Linked now, but staff see only the entered details until its owner accepts.
            # null(), not None, which accepted_at's default would replace.
            membership = TournamentMembership(
                user_id=user.id,
                tournament_id=form.tournament_id,
                source="import",
                accepted_at=null(),
            )
        elif membership is None:
            membership = TournamentMembership(
                tournament_id=form.tournament_id, source="import", is_guest=True, accepted_at=null()
            )
        elif membership.is_declined and not as_guests:
            assert person.email is not None
            reinvite = key in add_back
            blocked = None
            if user is not None and user.status not in ATTACHABLE_STATUSES:
                blocked = "this email can't be invited"
            elif person.email in suppressed:
                blocked = UNDELIVERABLE
            if reinvite and blocked is not None:
                problems.append(ImportProblem(row=row.number, email=person.email, message=blocked))
                reinvite = False
            report.held_back.append(
                ImportHeldBack(
                    key=key,
                    row=row.number,
                    email=person.email,
                    name=_full_name(person),
                    reason="declined",
                    added=reinvite,
                )
            )
            if reinvite:
                reinvite_kind = make_pending(db, membership)
                result.reinvited_rows.add(row.number)
                if user is None:
                    # Their account was deleted since they declined, so this made a new one.
                    assert membership.user_id is not None
                    new_account = True
                    report.invited_users += 1
                    result.invited_user_ids.append(membership.user_id)
                    result.user_id_by_row[row.number] = membership.user_id
        if user is not None and not new_account and not membership.is_guest:
            report.existing_users += 1
        if new_member:
            db.add(membership)
            db.flush()
            report.new_memberships += 1
            result.membership_ids.append(membership.id)

        # Only what was entered for a pending member or guest follows the sheet; an accepted
        # member's own account is never touched.
        if membership.accepted_at is None:
            problems += [
                ImportProblem(row=row.number, email=person.email, message=m)
                for m in person.profile_problems
            ]
            set_person(
                db,
                membership,
                {
                    "first_name": person.first_name,
                    "last_name": person.last_name,
                    "email": person.email,
                    "phone": person.phone,
                    **person.profile,
                },
            )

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
        result.membership_id_by_row[row.number] = membership.id
        imported = ImportPerson(
            row=row.number,
            email=person.email,
            name=_full_name(person),
            new_account=new_account,
            new_member=new_member,
            guest=membership.is_guest,
            replaces_response=existing is not None,
        )
        report.people.append(imported)
        # Someone already pending counts too if they were never sent an invitation, such as by an
        # import before imports emailed everyone.
        if (
            membership.is_pending
            and not as_guests
            and (new_member or reinvite_kind is not None or person.email not in already)
        ):
            if person.email in suppressed:
                problems.append(
                    ImportProblem(row=row.number, email=person.email, message=UNDELIVERABLE)
                )
            else:
                imported.invited = True
                result.invite_kind_by_row[row.number] = reinvite_kind or (
                    "sign_up" if membership.is_invited else "sign_in"
                )
        report.imported += 1

    db.flush()
    kinds = list(result.invite_kind_by_row.values())
    report.sign_up_emails = kinds.count("sign_up")
    report.sign_in_emails = kinds.count("sign_in")
    report.problems = sorted(problems, key=lambda p: (p.row or 0, p.skipped is False))
    return result
