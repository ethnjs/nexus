from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.routes.auth import _challenge_response
from app.core.auth import (
    create_undo_token,
    get_current_session,
    get_current_user,
    get_request_client,
)
from app.core.email_codes import require_recent_code, start_challenge, verify_challenge
from app.core.email_outbox import queue_email
from app.core.email_suppression import blocking_suppression
from app.core.security_log import (
    EMAIL_ADDED,
    EMAIL_REMOVED,
    EMAIL_VERIFIED,
    GOOGLE_DISCONNECTED,
    PRIMARY_EMAIL_CHANGED,
    RequestClient,
    log_security_action,
)
from app.core.tournament.guests import absorb_invited_account
from app.core.user_emails import (
    MAX_EMAILS,
    clear_label,
    close_codes_and_links,
    google_identity,
    is_unclaimed,
    lock_emails,
    make_primary,
    own_email,
)
from app.db.session import get_db
from app.models.models import EmailLabel, User, UserEmail, UserSession, utcnow
from app.schemas.auth import CodeChallengeResponse
from app.schemas.user import (
    UserEmailAdd,
    UserEmailResponse,
    UserEmailUpdate,
    UserEmailVerify,
)
from app.services.email_service import (
    add_email_code_email,
    email_added_notice,
    email_removed_notice,
    primary_email_changed_notice,
)

router = APIRouter(prefix="/users/me/emails", tags=["users"])

STEP_UP_NEEDED = {"description": "A fresh code is needed first (detail.code step_up_required)"}


def _responses(db: Session, user: User) -> list[UserEmailResponse]:
    google = google_identity(db, user)
    return [
        UserEmailResponse(
            id=row.id,
            email=row.email,
            label=row.label,
            is_primary=row.is_primary,
            verified=row.verified_at is not None,
            undeliverable=row.suppression is not None and row.suppression.reason == "bounce",
            google=google is not None and google.email_at_provider == row.email,
        )
        for row in user.emails
    ]


def _require_addable(db: Session, user: User, email: str) -> None:
    """`email` is a new address, one that only an unclaimed invited account has, or one of the
    user's own that isn't verified yet."""
    row = db.query(UserEmail).filter(UserEmail.email == email).first()
    if row is None or (row.user_id != user.id and is_unclaimed(row)):
        if len(user.emails) >= MAX_EMAILS:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"You can have up to {MAX_EMAILS} emails. Remove one to add another.",
            )
    elif row.user_id != user.id:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "That email is already used by another NEXUS account."
        )
    elif row.verified_at is not None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "That email is already verified on your account."
        )


def add_proven_email(
    db: Session,
    user: User,
    email: str,
    client: RequestClient,
    session: UserSession,
    label: EmailLabel | None = None,
) -> None:
    """Puts an address whose inbox was proven on the account, moving any invitations waiting for
    it, emails the primary an undo link, and commits. The account must be locked and the address
    addable (`_require_addable`)."""
    row = next((row for row in user.emails if row.email == email), None)
    added = row is None
    if row is None:
        absorb_invited_account(db, user, email)
        row = UserEmail(email=email, label=label or clear_label(email))
        user.emails.append(row)
    row.verified_at = utcnow()
    if not row.is_primary:
        token = create_undo_token(db, user, "added", email)
        queue_email(db, user.email, email_added_notice(email, token), link_token=token)
    try:
        log_security_action(
            db,
            user,
            EMAIL_ADDED if added else EMAIL_VERIFIED,
            client=client,
            session=session,
            extra_data={"email": email},
        )
        db.commit()
    except IntegrityError:
        # Another account took the address between the check and the insert.
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "That email is already used by another NEXUS account."
        ) from None


@router.get("/", response_model=list[UserEmailResponse])
def list_my_emails(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The current user's addresses, the primary first."""
    return _responses(db, user)


@router.post(
    "/",
    response_model=CodeChallengeResponse,
    responses={
        400: {"description": "Already verified, over the limit, or the address has bounced"},
        403: STEP_UP_NEEDED,
        409: {"description": "Email used by another account"},
        429: {"description": "Code sent too recently"},
    },
)
def start_adding_email(
    body: UserEmailAdd,
    user: User = Depends(get_current_user),
    session: UserSession = Depends(require_recent_code),
    db: Session = Depends(get_db),
):
    """
    Emails a 6-digit code to a new address, or to one of the account's own that isn't verified.
    Finish with POST /users/me/emails/verify/. A new address isn't on the account until then.
    """
    email = body.email.lower()
    _require_addable(db, user, email)
    if blocking_suppression(db, email):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Email to {email} has bounced, so a code can't reach it. Use a different address.",
        )
    raw_token, code, row = start_challenge(db, "add_email", user=user, session=session, email=email)
    sent = queue_email(db, email, add_email_code_email(code), email_code=row)
    db.commit()
    return _challenge_response(raw_token, row, sent)


@router.post(
    "/verify/",
    response_model=list[UserEmailResponse],
    responses={
        400: {"description": "Incorrect or expired code, or over the limit"},
        409: {"description": "Email used by another account"},
    },
)
def verify_email(
    body: UserEmailVerify,
    client: RequestClient = Depends(get_request_client),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
):
    """
    Checks the code from POST /users/me/emails/ and adds the address, or marks the account's own
    verified. Any invitations waiting for the address on an account nobody has signed up for move
    to this one. The primary address is emailed a link that undoes an addition.
    """
    challenge, _ = verify_challenge(
        db, body.challenge_token, body.code, purposes=("add_email",), session_id=session.id
    )
    lock_emails(db, user)
    _require_addable(db, user, challenge.email)
    add_proven_email(db, user, challenge.email, client, session, body.label)
    db.refresh(user)
    return _responses(db, user)


@router.patch(
    "/{email_id}/",
    response_model=list[UserEmailResponse],
    responses={
        400: {"description": "Only a verified email can be the primary"},
        403: STEP_UP_NEEDED,
        404: {"description": "Email not found"},
    },
)
def update_my_email(
    email_id: int,
    body: UserEmailUpdate,
    client: RequestClient = Depends(get_request_client),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
):
    """
    Changes an address's label, or makes it the primary with is_primary: true. Changing the
    primary needs a recent code, and emails the old primary a link that undoes it.
    """
    if body.is_primary:
        require_recent_code(session)
    lock_emails(db, user)
    row = own_email(user, email_id)
    if body.label is not None:
        row.label = body.label
    if body.is_primary and not row.is_primary:
        if row.verified_at is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "Verify this email before making it your primary."
            )
        old = user.email
        token = create_undo_token(db, user, "primary", row.email)
        queue_email(db, old, primary_email_changed_notice(row.email, token), link_token=token)
        make_primary(db, user, row)
        log_security_action(
            db,
            user,
            PRIMARY_EMAIL_CHANGED,
            client=client,
            session=session,
            extra_data={"old": old, "new": row.email},
        )
        # A code still open at the old primary must not approve anything more.
        close_codes_and_links(db, user, email=old)
    db.commit()
    db.refresh(user)
    return _responses(db, user)


@router.delete(
    "/{email_id}/",
    response_model=list[UserEmailResponse],
    responses={
        400: {"description": "It's the primary, or Google's on an account with no password"},
        403: STEP_UP_NEEDED,
        404: {"description": "Email not found"},
    },
)
def remove_my_email(
    email_id: int,
    user: User = Depends(get_current_user),
    session: UserSession = Depends(require_recent_code),
    client: RequestClient = Depends(get_request_client),
    db: Session = Depends(get_db),
):
    """Removes an address, and emails the primary a link that undoes it. Codes and password reset
    links already sent to the address stop working. Removing the connected Google account's address
    also disconnects Google."""
    lock_emails(db, user)
    row = own_email(user, email_id)
    if row.is_primary:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Make another email your primary before removing this one."
        )
    google = google_identity(db, user)
    if google is not None and google.email_at_provider != row.email:
        google = None
    if google is not None and not user.has_password:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Set a password before removing this email, since that also disconnects Google.",
        )
    token = create_undo_token(
        db,
        user,
        "removed",
        row.email,
        label=row.label,
        verified=row.verified_at is not None,
        google_sub=google.provider_account_id if google else None,
    )
    notice = email_removed_notice(row.email, token, google_disconnected=google is not None)
    queue_email(db, user.email, notice, link_token=token)
    log_security_action(
        db, user, EMAIL_REMOVED, client=client, session=session, extra_data={"email": row.email}
    )
    if google is not None:
        log_security_action(
            db,
            user,
            GOOGLE_DISCONNECTED,
            client=client,
            session=session,
            extra_data={"email": row.email},
        )
        db.delete(google)
    close_codes_and_links(db, user, email=row.email)
    user.emails.remove(row)
    db.commit()
    db.refresh(user)
    return _responses(db, user)
