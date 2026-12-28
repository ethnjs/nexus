"""Scrub contact details, other sensitive fields and passwords from a database restored from prod.

Every user, guest and pending member gets fake or blank sensitive fields, and every
user the same known password. Names and everything else stay, so the copy still reads
like the real tournament. IDs are never touched, which keeps form field keys and JSON
configs valid. docs/anonymize-users.md lists every column changed.

    python -m app.db.anonymize_users
    python -m app.db.anonymize_users --keep <your-email> --password test1234
    python -m app.db.anonymize_users --dry-run

Run from backend/ with the venv active and DATABASE_URL pointing at the copy.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import String, case, cast, func, or_, select, text, update
from sqlalchemy.engine import CursorResult

from app.core.config import get_settings

# Same domain as the dev seed accounts. Unregistered, so mail to it bounces.
# Not .test: EmailStr rejects special-use TLDs, 500ing every read.
EMAIL_DOMAIN = "nexus.dev"
EMAIL_PATTERN = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")

# Filled in rather than cleared, because a blank one makes the profile incomplete.
FAKE_DATE_OF_BIRTH = date(2000, 1, 1)
FAKE_DIETARY_RESTRICTION = "None"

# Member columns that audit log diffs and import answers also copy. Emails are replaced by pattern.
COPIED_FIELDS = ("phone", "pronouns", "dietary_restriction")

# Typed answers: a whole answer is replaced when its question asks for one of these. Matched on
# the question's label or key, lowercased with punctuation and underscores as spaces.
BIRTHDAY_QUESTION = re.compile(r"\b(birth\w*|dob)\b")
PHONE_QUESTION = re.compile(r"\b(phone|cell|mobile)\b")
NAME_QUESTION = re.compile(
    r"\b(full|first|last|middle|legal|preferred|your|contact|parent|guardian|partner) (s )?names?\b"
    r"|^names?\b(?! of)|\bemergency contact\b"
)
PHONE_PATTERN = re.compile(
    r"(?<![\w-])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-]?)\d{3}[ .-]?\d{4}(?!\w)"
)
FAKE_PHONE = "555-0000000"
FAKE_NAME = "Name removed"
FAKE_NOTE = "Note removed"
FAKE_REASON = "Reason removed"


def fake_answer(label: str, key: str) -> str | None:
    """What replaces a whole typed answer to this question, or None to keep the answer."""
    questions = [re.sub(r"[\W_]+", " ", text).strip().lower() for text in (label, key)]
    for pattern, fake in (
        (BIRTHDAY_QUESTION, FAKE_DATE_OF_BIRTH.isoformat()),
        (PHONE_QUESTION, FAKE_PHONE),
        (NAME_QUESTION, FAKE_NAME),
    ):
        if any(pattern.search(question) for question in questions):
            return fake
    return None


def scrub_typed(value: Any, scrub: Callable[[str], str]) -> Any:
    """A copy of an answer with `scrub` applied to what the respondent typed: a text answer, or
    an Other pick. Picked options are left alone."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [scrub_typed(item, scrub) if isinstance(item, dict) else item for item in value]
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        typed = scrub(value["text"])
        return {**value, "value": typed, "text": typed}
    return value


def scrub_json(value: Any, fake_email: Callable[[str], str]) -> Any:
    """A copy of `value` with every email replaced and sensitive old/new diffs blanked."""
    if isinstance(value, str):
        return EMAIL_PATTERN.sub(lambda match: fake_email(match.group()), value)
    if isinstance(value, list):
        return [scrub_json(item, fake_email) for item in value]
    if isinstance(value, dict):
        scrubbed = {key: scrub_json(item, fake_email) for key, item in value.items()}
        # An edited form response keeps old and new answers under its `question`.
        if "question" in value or value.get("field") in COPIED_FIELDS:
            scrubbed.update({key: None for key in ("old", "new") if key in value})
        return scrubbed
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--password", default="test1234", help="password every scrubbed user gets")
    parser.add_argument(
        "--keep",
        action="append",
        default=[],
        metavar="EMAIL",
        help="leave these accounts untouched (repeatable or comma-separated) - e.g. your own admin login",
    )
    parser.add_argument("--dry-run", action="store_true", help="report counts, then roll back")
    parser.add_argument(
        "--force", action="store_true", help="run even if APP_ENV isn't development/preview"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    settings = get_settings()
    if settings.app_env not in ("development", "preview") and not args.force:
        print(f"refusing to anonymize with APP_ENV={settings.app_env!r} - pass --force to override")
        return 1

    from app.core.auth import hash_password
    from app.core.tournament.audit import (
        TOURNAMENT_REQUEST_CREATED,
        TOURNAMENT_REQUEST_DECLINED,
    )
    from app.db.session import SessionLocal
    from app.models.models import (
        AuditLogEntry,
        FormAnswer,
        FormField,
        FormResponse,
        MembershipPerson,
        TournamentMembership,
        TournamentRequest,
        User,
        UserEmail,
    )

    # "--keep a,b --keep c" and "--keep a --keep b,c" both mean [a, b, c].
    keep = [
        email.strip().lower() for value in args.keep for email in value.split(",") if email.strip()
    ]
    # Hashed once: Argon2 is deliberately slow, and one shared hash is fine
    # when every account has the same throwaway password anyway.
    hashed = hash_password(args.password)

    db = SessionLocal()
    try:
        # Looked up before the update, so a typo'd --keep shows up here rather
        # than as a kept account that was quietly scrubbed.
        found = (
            dict(db.query(UserEmail.email, UserEmail.user_id).filter(UserEmail.email.in_(keep)))
            if keep
            else {}
        )
        for email in keep:
            if email in found:
                print(f"kept           : {email} (id {found[email]})")
            else:
                print(f"not found      : {email} - no account matches, nothing kept")

        kept_ids = set(found.values())
        fake_emails = {
            row.email: row.email
            if row.user_id in kept_ids
            else f"user{row.user_id}{'' if row.is_primary else f'-{row.id}'}@{EMAIL_DOMAIN}"
            for row in db.query(UserEmail)
        }

        def fake_email(email: str) -> str:
            return fake_emails.get(email.lower(), f"unknown@{EMAIL_DOMAIN}")

        # Before the users update, while a person's email still matches their account's.
        people = (
            db.query(MembershipPerson)
            .join(TournamentMembership, TournamentMembership.id == MembershipPerson.membership_id)
            .filter(
                or_(
                    TournamentMembership.user_id.is_(None),
                    TournamentMembership.user_id.notin_(kept_ids),
                )
            )
            .order_by(MembershipPerson.id)
            .all()
        )
        for person in people:
            if person.email is not None:
                person.email = fake_emails.setdefault(
                    person.email.lower(), f"guest{person.id}@{EMAIL_DOMAIN}"
                )
            if person.phone is not None:
                person.phone = f"556-{person.id:07d}"
            person.pronouns = None
            if person.dietary_restriction is not None:
                person.dietary_restriction = FAKE_DIETARY_RESTRICTION
        db.flush()
        print(f"guests/pending : {len(people)}")

        result = db.execute(
            update(TournamentMembership)
            .where(TournamentMembership.notes.is_not(None))
            .values(notes=None)
            .execution_options(synchronize_session=False)
        )
        assert isinstance(result, CursorResult)
        print(f"staff notes    : {result.rowcount}")

        result = db.execute(
            update(TournamentRequest)
            .values(
                note=FAKE_NOTE,
                decline_reason=case(
                    (TournamentRequest.decline_reason.is_(None), None), else_=FAKE_REASON
                ),
            )
            .execution_options(synchronize_session=False)
        )
        assert isinstance(result, CursorResult)
        print(f"requests       : {result.rowcount}")

        result = db.execute(
            update(User)
            .where(User.id.notin_(kept_ids))
            .values(
                # NULL stays NULL so "no phone given" still renders as such.
                phone=case(
                    (User.phone.is_(None), None),
                    else_=func.concat("555-", func.lpad(cast(User.id, String), 7, "0")),
                ),
                date_of_birth=case((User.date_of_birth.is_(None), None), else_=FAKE_DATE_OF_BIRTH),
                # Both would still show who is a minor.
                parent_consent_at=None,
                age_locked_at=None,
                pronouns=None,
                dietary_restriction=case(
                    (User.dietary_restriction.is_(None), None), else_=FAKE_DIETARY_RESTRICTION
                ),
                # An invited account with a password can be neither claimed nor signed in to.
                hashed_password=case((User.status == "invited", None), else_=hashed),
            )
            .execution_options(synchronize_session=False)
        )
        assert isinstance(result, CursorResult)
        print(f"users scrubbed : {result.rowcount}")

        db.execute(
            update(UserEmail)
            .where(UserEmail.user_id.notin_(kept_ids))
            .values(
                email=func.concat(
                    "user",
                    UserEmail.user_id,
                    case((UserEmail.is_primary, ""), else_=func.concat("-", UserEmail.id)),
                    "@",
                    EMAIL_DOMAIN,
                )
            )
            .execution_options(synchronize_session=False)
        )

        # The log copies the actor's email; re-copy it from the scrubbed user.
        # Actors whose account is gone get NULL.
        result = db.execute(
            update(AuditLogEntry)
            .values(
                actor_email=select(UserEmail.email)
                .where(UserEmail.user_id == AuditLogEntry.actor_id, UserEmail.is_primary)
                .scalar_subquery()
            )
            .execution_options(synchronize_session=False)
        )
        assert isinstance(result, CursorResult)
        print(f"audit entries  : {result.rowcount}")

        details = 0
        for entry in db.query(AuditLogEntry).filter(AuditLogEntry.extra_data.is_not(None)):
            scrubbed = scrub_json(entry.extra_data, fake_email)
            if entry.action == TOURNAMENT_REQUEST_CREATED:
                scrubbed["note"] = FAKE_NOTE
            elif entry.action == TOURNAMENT_REQUEST_DECLINED:
                scrubbed["reason"] = FAKE_REASON
            if scrubbed != entry.extra_data:
                entry.extra_data = scrubbed
                details += 1
        print(f"audit details  : {details}")

        full_names = {
            rf"{re.escape(first.strip())}\s+{re.escape(last.strip())}"
            for model in (User, MembershipPerson)
            for first, last in db.query(model.first_name, model.last_name)
            if first and first.strip() and last and last.strip()
        }
        name_pattern = (
            re.compile(
                rf"\b(?:{'|'.join(sorted(full_names, key=len, reverse=True))})\b", re.IGNORECASE
            )
            if full_names
            else None
        )

        def scrub_text(value: str) -> str:
            value = PHONE_PATTERN.sub(FAKE_PHONE, value)
            return name_pattern.sub(FAKE_NAME, value) if name_pattern else value

        # An import question's answers repeat the profile column it fills.
        removed = replaced = 0
        answers = (
            db.query(FormAnswer, FormField.import_mapping, FormField.label, FormField.field_key)
            .join(FormField, FormField.id == FormAnswer.field_id)
            .join(FormResponse, FormResponse.id == FormAnswer.response_id)
            .outerjoin(TournamentMembership, TournamentMembership.id == FormResponse.membership_id)
            .filter(
                func.coalesce(FormResponse.user_id, TournamentMembership.user_id, 0).notin_(
                    kept_ids
                )
            )
        )
        for answer, mapping, label, key in answers.all():
            if mapping and mapping.get("lands_in") in COPIED_FIELDS:
                db.delete(answer)
                removed += 1
                continue
            fake = fake_answer(label, key)
            scrubbed = scrub_typed(
                scrub_json(answer.value, fake_email),
                scrub_text if fake is None else lambda _, fake=fake: fake,
            )
            if scrubbed != answer.value:
                answer.value = scrubbed
                replaced += 1
        db.flush()
        print(f"form answers   : {removed} removed, {replaced} scrubbed")

        # Prod sessions and pending codes/tokens mean nothing here, and a live
        # reset token would let someone set a password on the copy. Suppressions and the outbox
        # hold real emails, and the outbox would send its queued ones from the copy.
        db.execute(
            text(
                "TRUNCATE sessions, verification_tokens, email_codes, email_suppressions,"
                " email_outbox, user_audit_entries"
            )
        )
        print(
            "sessions, email codes, verification tokens, suppressions, outbox and security log cleared"
        )

        # Linked accounts carry real Discord ids, usernames and Google emails, and server links
        # point at real Discord servers, which a dev bot running on the copy would try to sync.
        db.execute(text("TRUNCATE oauth_identities, discord_guild_links CASCADE"))
        print("linked accounts and Discord server links cleared")

        if args.dry_run:
            db.rollback()
            print("\ndry run - rolled back")
        else:
            db.commit()
            print(f"\ndone - log in as user<id>@{EMAIL_DOMAIN} / {args.password}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
