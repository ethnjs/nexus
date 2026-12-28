from datetime import UTC, datetime

from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    HTTPException,
    Response,
    status,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import (
    DUMMY_PASSWORD_HASH,
    RATE_LIMIT_WINDOW,
    clear_auth_cookie,
    consume_verification_token,
    create_session,
    create_undo_token,
    create_verification_token,
    find_undo_token,
    get_active_session,
    get_current_session,
    get_current_user,
    get_request_client,
    hash_password,
    revoke_all_other_sessions,
    revoke_all_sessions,
    revoke_session,
    set_auth_cookie,
    verify_and_update_password,
    verify_password,
)
from app.core.config import get_settings
from app.core.email_codes import (
    require_recent_code,
    resend_challenge,
    start_challenge,
    verify_challenge,
)
from app.core.email_outbox import queue_email
from app.core.legal import AGE_LOCKED_MESSAGE, record_terms_acceptance
from app.core.oauth import AccountInactive, IdentityLinkError, finish_google_sign_up
from app.core.security_log import (
    ACCOUNT_CREATED,
    CHANGE_UNDONE,
    PASSWORD_CHANGED,
    PASSWORD_RESET,
    PASSWORD_SET,
    RequestClient,
    log_security_action,
)
from app.core.tournament.invitations import adds_address, find_invitation
from app.core.user_emails import (
    close_codes_and_links,
    lock_emails,
    mark_email_verified,
    plan_undo,
    undo_email_change,
    users_by_email,
)
from app.core.users import (
    check_if_email_exists,
    claim_user,
    create_user,
    find_claimable_user,
    find_user_by_id,
)
from app.db.session import get_db
from app.models.models import (
    EmailCode,
    User,
    UserSession,
)
from app.schemas.auth import (
    CodeChallengeResponse,
    CodeResendRequest,
    CodeVerifyRequest,
    EmailChangeRevertConfirm,
    EmailChangeRevertLookup,
    EmailChangeRevertPreview,
    EmailChangeRevertResponse,
    LoginRequest,
    LoginResponse,
    MessageResponse,
    PasswordChangeRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    PasswordSetRequest,
    RegisterRequest,
)
from app.schemas.user import AdminUserSlimResponse
from app.services.email_service import (
    Email,
    add_email_code_email,
    google_sign_up_code_email,
    identity_linked_notice,
    invitation_code_email,
    password_changed_notice,
    password_reset_email,
    password_set_notice,
    sign_in_code_email,
    sign_up_code_email,
    step_up_code_email,
)

router = APIRouter(tags=["auth"])

CODE_EMAILS = {
    "sign_in": sign_in_code_email,
    "sign_up": sign_up_code_email,
    "step_up": step_up_code_email,
    "add_email": add_email_code_email,
    "invitation": invitation_code_email,
}

INACTIVE_ACCOUNT = "This account isn't active. Contact support if you think that's a mistake."
GOOGLE_SIGN_UP_ERRORS = {
    "google_link_exists": "Your NEXUS account is already connected to a different Google account.",
    "google_email_taken": "That Google account's email is already on another NEXUS account.",
    "google_changed": "Your account changed while you were signing in. Continue with Google again.",
}


def _code_email(row: EmailCode, code: str) -> Email:
    return google_sign_up_code_email(code) if row.google_sub else CODE_EMAILS[row.purpose](code)


def _challenge_response(raw_token: str, row: EmailCode, sent: bool) -> CodeChallengeResponse:
    now = datetime.now(UTC)
    can_resend_at = row.last_sent_at + RATE_LIMIT_WINDOW
    return CodeChallengeResponse(
        challenge_token=raw_token,
        expires_at=row.expires_at,
        can_resend_at=can_resend_at,
        expires_in=max(0, int((row.expires_at - now).total_seconds())),
        resend_in=max(0, int((can_resend_at - now).total_seconds())),
        email_undeliverable=not sent,
    )


# Every route is plain `def`, so FastAPI runs it in its threadpool: Argon2
# (~50 ms per hash) and the DB calls would otherwise stall the event loop.


# ---------------------------------------------------------------------------
# Login / Logout
# ---------------------------------------------------------------------------


@router.post(
    "/auth/login/",
    response_model=LoginResponse,
    responses={403: {"description": "Correct password, but the account is locked as under 13"}},
)
def login(
    body: LoginRequest,
    response: Response,
    client: RequestClient = Depends(get_request_client),
    db: Session = Depends(get_db),
):
    """
    Checks the email and password, then emails a 6-digit code to that address and returns a
    challenge. Any verified address on the account works. Finish signing in with POST /auth/code/verify/. No cookie is set here.

    While codes are switched off for an email outage, code_required is false and this sets the
    session cookie and returns the user directly.

    An account locked for an under-13 date of birth gets a 403 (detail.code
    "under_minimum_age") once the password is correct.
    """
    user = users_by_email(db, body.email).first()
    age_locked = user is not None and user.status == "locked" and user.age_locked_at is not None
    if user is not None and user.status != "active" and not age_locked:
        user = None

    # Same error and the same hashing work whether the email or the password is
    # wrong, so neither the response nor its timing reveals which accounts exist.
    if not user or not user.hashed_password:
        verify_password(body.password, DUMMY_PASSWORD_HASH)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    valid, upgraded_hash = verify_and_update_password(body.password, user.hashed_password)
    if not valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    if age_locked:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "under_minimum_age", "message": AGE_LOCKED_MESSAGE},
        )
    if upgraded_hash:
        user.hashed_password = upgraded_hash
        db.commit()

    if not get_settings().login_codes_required:
        raw_token = create_session(db, user.id, client, email=body.email.lower())
        set_auth_cookie(response, raw_token)
        return LoginResponse(code_required=False, user=AdminUserSlimResponse.model_validate(user))

    email = body.email.lower()
    invitation = find_invitation(db, body.invitation_token) if body.invitation_token else None
    raw_token, code, row = start_challenge(
        db,
        "sign_in",
        user=user,
        email=email,
        invitation_id=invitation.id if invitation and adds_address(invitation) else None,
    )
    sent = queue_email(db, email, sign_in_code_email(code), email_code=row)
    db.commit()
    return LoginResponse(code_required=True, challenge=_challenge_response(raw_token, row, sent))


@router.post(
    "/auth/code/verify/",
    response_model=AdminUserSlimResponse,
    responses={
        400: {"description": "Incorrect or expired code, or an inactive account"},
        409: {"description": "The sign-up's account or Google account changed in the meantime"},
    },
)
def verify_code(
    body: CodeVerifyRequest,
    response: Response,
    client: RequestClient = Depends(get_request_client),
    db: Session = Depends(get_db),
):
    """
    Finishes a sign-in or sign-up with the emailed code. A sign-up creates the account here, or
    takes over an existing account that has no password yet, such as one a tournament imported.
    A Google sign-up does the same, and also connects Google to an account that has a password.
    Sets an httpOnly session cookie on success and marks the email verified, unless the code
    came from an admin. Five wrong guesses at one code end the challenge.
    """
    row, via_admin_code = verify_challenge(
        db, body.challenge_token, body.code, purposes=("sign_in", "sign_up")
    )

    if row.google_sub is not None:
        try:
            user, took_over = finish_google_sign_up(db, row, client)
        except AccountInactive:
            raise HTTPException(400, INACTIVE_ACCOUNT) from None
        except IdentityLinkError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, GOOGLE_SIGN_UP_ERRORS[exc.code]) from None
        if took_over:
            token = create_undo_token(db, user, "google_connected", row.email)
            queue_email(db, user.email, identity_linked_notice(row.email, token), link_token=token)
            revoke_all_sessions(db, user.id)
    elif row.purpose == "sign_up":
        claimable = find_claimable_user(db, row.email)
        if claimable is not None:
            assert row.hashed_password is not None
            # As with Forgot password: an account already in use, such as a Google-only one, has
            # its owner told and its other devices signed out. An invite has neither.
            in_use = claimable.status == "active"
            if in_use:
                queue_email(db, claimable.email, password_set_notice())
            claim_user(claimable, row.hashed_password, row.email)
            log_security_action(
                db, claimable, PASSWORD_SET if in_use else ACCOUNT_CREATED, client=client
            )
            revoke_all_sessions(db, claimable.id)
            user = claimable
        else:
            check_if_email_exists(db, row.email)
            try:
                user = create_user(db, row.email, hashed_password=row.hashed_password)
            except IntegrityError:
                # Another pending sign-up for this email finished between the check and the insert.
                db.rollback()
                raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered") from None
            log_security_action(db, user, ACCOUNT_CREATED, client=client)
        record_terms_acceptance(user)
    else:
        found = db.query(User).filter(User.id == row.user_id, User.status == "active").first()
        if found is None:
            raise HTTPException(400, "This code has expired. Start again to get a new one.")
        user = found
    if not via_admin_code:
        mark_email_verified(user, row.email)

    to_primary = not via_admin_code and row.email == user.email
    raw_token = create_session(
        db,
        user.id,
        client,
        invitation_id=row.invitation_id if to_primary else None,
        email=row.email,
        admin_code=via_admin_code,
    )
    set_auth_cookie(response, raw_token)
    db.refresh(user)
    return user


@router.post(
    "/auth/code/resend/",
    response_model=CodeChallengeResponse,
    responses={
        400: {"description": "Expired challenge"},
        429: {"description": "Code sent too recently"},
    },
)
def resend_code(
    body: CodeResendRequest,
    db: Session = Depends(get_db),
):
    """Emails a new code for a challenge. The old code stops working; the expiry doesn't move."""
    code, row = resend_challenge(db, body.challenge_token)
    sent = queue_email(db, row.email, _code_email(row, code), email_code=row)
    db.commit()
    return _challenge_response(body.challenge_token, row, sent)


@router.post("/auth/logout/", status_code=status.HTTP_200_OK)
def logout(
    response: Response,
    access_token: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
):
    """
    Revokes the current session (if the cookie still resolves to a valid
    one) and clears the cookie either way — logout should never error just
    because the session was already gone.
    """
    if access_token:
        session_row = get_active_session(db, access_token)
        if session_row is not None:
            revoke_session(db, session_row)
    clear_auth_cookie(response)
    return {"detail": "Logged out"}


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


@router.post(
    "/auth/register/",
    response_model=CodeChallengeResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"description": "Email already registered"},
        429: {"description": "Sign-up code sent too recently"},
    },
)
def register(body: RegisterRequest, db: Session = Depends(get_db)):
    """
    Starts a sign-up: emails a 6-digit code to the address and returns a challenge. The account
    is created, verified, and signed in by POST /auth/code/verify/. Until then nothing reserves
    the email, and signing up again replaces the pending sign-up.
    """
    if find_claimable_user(db, body.email) is None:
        check_if_email_exists(db, body.email)

    email = body.email.lower()
    raw_token, code, row = start_challenge(
        db, "sign_up", email=email, hashed_password=hash_password(body.password)
    )
    sent = queue_email(db, email, sign_up_code_email(code), email_code=row)
    db.commit()
    return _challenge_response(raw_token, row, sent)


# ---------------------------------------------------------------------------
# Step-up: a fresh code before a sensitive action
# ---------------------------------------------------------------------------


@router.get(
    "/auth/step-up/",
    response_model=MessageResponse,
    responses={
        403: {"description": "A fresh code is needed first (detail.code step_up_required)"},
    },
)
def check_step_up(_: UserSession = Depends(require_recent_code)):
    """Whether this session can make sensitive requests now, to ask for a code before a form that
    ends in one rather than after."""
    return {"detail": "Confirmed"}


@router.post(
    "/auth/step-up/",
    response_model=CodeChallengeResponse,
    responses={
        429: {"description": "Code sent too recently"},
    },
)
def start_step_up(
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
):
    """
    Emails a code to the signed-in user's primary address, whichever one they signed in with.
    Call this when a request fails with a 403 whose detail.code is "step_up_required", then send
    the code to POST /auth/step-up/verify/.
    """
    raw_token, code, row = start_challenge(
        db, "step_up", user=user, session=session, email=user.email
    )
    sent = queue_email(db, user.email, step_up_code_email(code), email_code=row)
    db.commit()
    return _challenge_response(raw_token, row, sent)


@router.post(
    "/auth/step-up/verify/",
    response_model=MessageResponse,
    responses={400: {"description": "Incorrect or expired code"}},
)
def verify_step_up(
    body: CodeVerifyRequest,
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
):
    """
    Checks a step-up code. On success, this session can make sensitive requests for the next
    10 minutes. The challenge must have been started from this same session.
    """
    verify_challenge(
        db, body.challenge_token, body.code, purposes=("step_up",), session_id=session.id
    )
    session.code_verified_at = datetime.now(UTC)
    db.commit()
    return {"detail": "Confirmed"}


# ---------------------------------------------------------------------------
# Undoing an email or Google change (logged out)
# ---------------------------------------------------------------------------


@router.post(
    "/auth/email/revert/lookup/",
    response_model=EmailChangeRevertPreview,
    responses={400: {"description": "Invalid or expired token"}},
)
def look_up_email_change_revert(
    body: EmailChangeRevertLookup, db: Session = Depends(get_db)
) -> EmailChangeRevertPreview:
    """What POST /auth/email/revert/ would change on the account now. Doesn't use up the link."""
    token_row = find_undo_token(db, body.token)
    if token_row is None or token_row.undo is None:
        raise HTTPException(400, "Invalid or expired token")
    plan = plan_undo(db, token_row.user, token_row)
    return EmailChangeRevertPreview(
        primary=plan.primary,
        removed=plan.removed,
        put_back=[saved["email"] for saved in plan.put_back],
        google_disconnected=plan.google_disconnected is not None,
        google_reconnected=plan.google_reconnected is not None,
    )


@router.post(
    "/auth/email/revert/",
    status_code=status.HTTP_200_OK,
    response_model=EmailChangeRevertResponse,
    responses={400: {"description": "Invalid or expired token"}},
)
def revert_email_change(
    body: EmailChangeRevertConfirm,
    client: RequestClient = Depends(get_request_client),
    db: Session = Depends(get_db),
):
    """
    Restores the account's emails and Google connection to how they were before the change its
    link was sent for, leaving out anything added in the 7 days before that. Also sets a new
    password, signs out every session, and closes every later link, since someone else may have
    made the change. restored is false when another account now has an address or Google account
    to put back; everything else is still restored.
    """
    token_row = consume_verification_token(db, body.token, "email_change_revert")
    if token_row is None or token_row.undo is None:
        raise HTTPException(400, "Invalid or expired token")

    user = find_user_by_id(db, token_row.user_id)
    lock_emails(db, user)
    plan = undo_email_change(db, user, token_row)
    restored = not plan.blocked
    close_codes_and_links(db, user)
    user.hashed_password = hash_password(body.new_password)
    undone = {key: token_row.undo[key] for key in ("change", "email")}
    log_security_action(
        db,
        user,
        CHANGE_UNDONE,
        client=client,
        extra_data={**undone, "restored": restored, **plan.log_details()},
    )
    db.commit()

    revoke_all_sessions(db, user.id)

    return EmailChangeRevertResponse(restored=restored)


# ---------------------------------------------------------------------------
# Password change (authenticated) / reset (logged out)
# ---------------------------------------------------------------------------


@router.post(
    "/auth/password/change/",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    responses={
        401: {"description": "Current password is incorrect"},
        422: {"description": "New password is the same as the current one"},
    },
)
def change_password(
    body: PasswordChangeRequest,
    client: RequestClient = Depends(get_request_client),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
):
    """Authenticated password change — requires current_password to match before setting new_password."""
    if not user.hashed_password or not verify_password(body.current_password, user.hashed_password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Current password is incorrect")
    if body.new_password == body.current_password:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "New password must be different from your current password.",
        )

    user.hashed_password = hash_password(body.new_password)
    log_security_action(db, user, PASSWORD_CHANGED, client=client, session=session)
    queue_email(db, user.email, password_changed_notice())
    db.commit()

    revoke_all_other_sessions(db, user.id, session.id)

    return {"detail": "Password successfully changed"}


@router.post(
    "/auth/password/set/",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    responses={
        400: {"description": "A password is already set"},
        403: {"description": "A fresh code is needed first (detail.code step_up_required)"},
    },
)
def set_password(
    body: PasswordSetRequest,
    client: RequestClient = Depends(get_request_client),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(require_recent_code),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """
    Sets the first password on an account that signed up with Google, and signs out its other
    sessions. There's no current password to confirm, so it needs a recent code.
    """
    if user.has_password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A password is already set")

    user.hashed_password = hash_password(body.new_password)
    log_security_action(db, user, PASSWORD_SET, client=client, session=session)
    queue_email(db, user.email, password_set_notice())
    db.commit()

    revoke_all_other_sessions(db, user.id, session.id)
    return {"detail": "Password successfully set"}


@router.post(
    "/auth/password/reset/request/", status_code=status.HTTP_200_OK, response_model=MessageResponse
)
def request_password_reset(
    body: PasswordResetRequest,
    db: Session = Depends(get_db),
):
    """
    Always returns the same generic response regardless of whether the
    email matches an account — avoids account enumeration. An invited account
    or one with no password gets the same link, and setting a password claims it.
    """
    user = users_by_email(db, body.email).filter(User.status.in_(("active", "invited"))).first()

    if user:
        email = body.email.lower()
        try:
            token = create_verification_token(db, user.id, "password_reset", new_email=email)
        except HTTPException as e:
            # A 429 instead of the generic 200 would reveal that the account exists.
            if e.status_code != status.HTTP_429_TOO_MANY_REQUESTS:
                raise
        else:
            queue_email(db, email, password_reset_email(token), link_token=token)
            db.commit()

    return {"detail": "If an account exists for this email, a reset link has been sent."}


@router.post(
    "/auth/password/reset/confirm/",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    responses={
        400: {"description": "Invalid or expired token"},
    },
)
def confirm_password_reset(
    body: PasswordResetConfirm,
    client: RequestClient = Depends(get_request_client),
    db: Session = Depends(get_db),
):
    """Logged-out password reset — consumes a password_reset token and sets new_password."""
    token_row = consume_verification_token(db, body.token, "password_reset")
    if token_row is None:
        raise HTTPException(400, "Invalid or expired token")

    user = find_user_by_id(db, token_row.user_id)
    notice = password_changed_notice() if user.has_password else password_set_notice()
    if user.has_password:
        action = PASSWORD_RESET
    else:
        action = ACCOUNT_CREATED if user.status == "invited" else PASSWORD_SET
    hashed = hash_password(body.new_password)
    if user.hashed_password is None:
        # Links sent before the address was stored all went to the primary.
        claim_user(user, hashed, token_row.new_email or user.email)
    else:
        user.hashed_password = hashed
    log_security_action(db, user, action, client=client)
    queue_email(db, user.email, notice)
    db.commit()

    revoke_all_sessions(db, user.id)

    return {"detail": "Password successfully reset"}
