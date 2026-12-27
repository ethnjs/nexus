from __future__ import annotations

import logging
from datetime import UTC, date, datetime

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, selectinload

from app.core.auth import (
    clear_auth_cookie,
    create_undo_token,
    create_verification_token,
    get_current_session,
    get_current_user,
    get_request_client,
    require_admin,
    revoke_all_other_sessions,
    revoke_all_sessions,
    verify_password,
)
from app.core.discord.marks import mark_account_everywhere, mark_if_renamed, mark_user_everywhere
from app.core.email_codes import require_recent_code, start_admin_sign_in_code
from app.core.email_outbox import queue_email
from app.core.email_suppression import blocking_suppression, find_suppression
from app.core.legal import (
    AGE_LOCKED_MESSAGE,
    is_under_minimum_age,
    needs_parent_consent,
    record_terms_acceptance,
    require_parent_consent,
)
from app.core.profile_status import (
    compute_missing_profile_fields,
    is_onboarding_complete,
    is_profile_complete,
)
from app.core.saved_filters import (
    create_saved_filter,
    get_saved_filter_or_404,
    list_saved_filters,
    update_saved_filter,
)
from app.core.security_log import (
    ACCOUNT_DEACTIVATED,
    ACCOUNT_DELETED,
    ACCOUNT_LOCKED,
    DISCORD_DISCONNECTED,
    EMAIL_REMOVED,
    EMAIL_REPLACED,
    EMAIL_UNBLOCKED,
    GOOGLE_DISCONNECTED,
    OTHER_SESSIONS_REVOKED,
    PASSWORD_RESET_SENT,
    PRIMARY_EMAIL_CHANGED,
    ROLE_UPDATED,
    SIGN_IN_CODE_ISSUED,
    STATUS_UPDATED,
    RequestClient,
    erase_security_log,
    log_admin_action,
    log_security_action,
)
from app.core.universities import suggest_university
from app.core.user_emails import (
    close_codes_and_links,
    google_identity,
    lock_emails,
    make_primary,
    own_email,
    set_primary_email,
    users_by_email,
)
from app.core.users import (
    check_if_email_exists,
    find_user_by_id,
    require_not_last_admin,
    tournament_membership_loads,
    user_surface,
    validate_user_display_config,
)
from app.db.session import get_db
from app.models.models import (
    EmailCode,
    Event,
    OAuthIdentity,
    OAuthProvider,
    User,
    UserCompetitionExperience,
    UserEmail,
    UserSession,
    UserVolunteerExperience,
    VerificationToken,
)
from app.schemas.auth import (
    AccountDeactivateRequest,
    AccountDeleteRequest,
    AdminSignInCodeResponse,
    MessageResponse,
    OAuthIdentityResponse,
)
from app.schemas.saved_filter import SavedFilterCreate, SavedFilterRead, SavedFilterUpdate
from app.schemas.session import SessionResponse
from app.schemas.tournament.display_config import DisplayConfigSurface
from app.schemas.university import UniversityResponse
from app.schemas.user import (
    AdminUserEmailsResponse,
    AdminUserFullResponse,
    AdminUserListResponse,
    AdminUserUpdate,
    TermsAcceptanceRequest,
    UserMeFullResponse,
    UserMeSlimResponse,
    UserUpdate,
)
from app.services.email_service import (
    discord_unlinked_notice,
    identity_unlinked_notice,
    password_reset_email,
    remove_from_ses_suppression_list,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["users"])


# ---------------------------------------------------------------------------
# GET /admin/users/ — admin only (global unscoped list)
# ---------------------------------------------------------------------------
@router.get("/admin/users/", response_model=list[AdminUserListResponse])
def list_users(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Global user list, with each user's affiliation, year level and whether
    their profile is complete. Admin only."""
    users = (
        db.query(User)
        .options(
            selectinload(User.university),
            selectinload(User.memberships),
            # Loaded so the completeness check reads them rather than querying per user.
            selectinload(User.competition_experience),
            selectinload(User.volunteer_experience),
            selectinload(User.oauth_identities),
            selectinload(User.emails).selectinload(UserEmail.suppression),
        )
        .order_by(User.last_name, User.first_name)
        .all()
    )
    responses = []
    for user in users:
        response = AdminUserListResponse.model_validate(user)
        response.is_profile_complete = is_profile_complete(user)
        responses.append(response)
    return responses


# ---------------------------------------------------------------------------
# GET /admin/users/{user_id}/ — admin only
# ---------------------------------------------------------------------------
@router.get("/admin/users/{user_id}/", response_model=AdminUserFullResponse)
def get_user(
    user_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Get any user by ID. Admin only."""
    user = (
        db.query(User)
        .options(selectinload(User.memberships).options(*tournament_membership_loads()))
        .filter(User.id == user_id)
        .first()
    )
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


# ---------------------------------------------------------------------------
# GET /admin/users/by-email/{email}/ — admin only
# ---------------------------------------------------------------------------
@router.get("/admin/users/by-email/{email}/", response_model=AdminUserFullResponse)
def get_user_by_email(
    email: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Get any user by email. Admin only."""
    user = users_by_email(db, email.strip()).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


# ---------------------------------------------------------------------------
# PATCH /admin/users/{user_id}/ — admin only
# ---------------------------------------------------------------------------
@router.patch(
    "/admin/users/{user_id}/",
    response_model=AdminUserEmailsResponse,
    responses={403: {"description": "A fresh code is needed first (detail.code step_up_required)"}},
)
def admin_update_user(
    user_id: int,
    body: AdminUserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
    session: UserSession = Depends(get_current_session),
    client: RequestClient = Depends(get_request_client),
):
    """
    Admin can update a user's role, status, and email. Changing the role or email needs a code
    entered in the last 10 minutes; see POST /auth/step-up/.

    An email that's already one of the user's others becomes their primary, and the old one stays
    on the account. Any other email replaces the primary, unverified until the user next signs in
    with a code sent to it, which also disconnects Google if the old one was its address. Either
    way, codes and links already sent to the user stop working.

    Reactivating an account locked for an under-13 date of birth also clears the date, so the
    user enters it again at onboarding.

    Moving a user off status="active" revokes every session they hold. Losing
    access is meant to take effect now, not at their next sign-in — login
    already refuses any non-active status, so leaving live sessions alone
    would let a logged-in device keep working indefinitely.

    An admin cannot demote or deactivate themselves through this route. Both
    are irreversible from the caller's side — the demote drops the very
    permission needed to undo it, and the deactivate revokes their session on
    the way out — so a misclick on your own row would need another admin to
    fix. Deliberate self-deactivation still exists at POST
    /users/me/deactivate/, where it is password-confirmed.
    """
    user = find_user_by_id(db, user_id)
    updates = body.model_dump(exclude_unset=True)

    if "role" in updates and updates["role"] != user.role:
        require_recent_code(session)

    email = updates.pop("email", None)
    if email is not None and email.lower() != user.email:
        require_recent_code(session)
        check_if_email_exists(db, email, exclude_user_id=user.id)
        lock_emails(db, user)
        old = user.email
        extra = next((row for row in user.emails if row.email == email.lower()), None)
        if extra is not None:
            make_primary(db, user, extra)
        else:
            _disconnect_google_of(db, user, old, session, client)
            set_primary_email(user, email, verified=False)
        log_admin_action(
            db,
            user,
            EMAIL_REPLACED if extra is None else PRIMARY_EMAIL_CHANGED,
            client=client,
            session=session,
            extra_data={"old": old, "new": user.email},
        )
        # Codes and links already mailed to the old address stop working.
        now = datetime.now(UTC)
        db.query(EmailCode).filter(
            EmailCode.user_id == user.id,
            EmailCode.purpose != "admin_sign_in",
            EmailCode.consumed_at.is_(None),
        ).update({"consumed_at": now}, synchronize_session=False)
        db.query(VerificationToken).filter(
            VerificationToken.user_id == user.id, VerificationToken.used_at.is_(None)
        ).update({"used_at": now}, synchronize_session=False)

    if user.id == current_user.id:
        if updates.get("role") == "user":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="You cannot demote your own account",
            )
        if "status" in updates and updates["status"] != "active":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="You cannot deactivate your own account here — use account settings",
            )

    if updates.get("status") == "active" and user.status == "invited":
        # It has no password yet; its owner activates it by signing up with that email.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An invited account becomes active when its owner signs up",
        )
    if updates.get("status") == "invited" and user.status != "invited":
        # Invited accounts come from imports and guests; one set here could never be activated.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An account can't be set to invited",
        )

    # Deactivated and locked users lose their Discord roles; reactivated ones get them back.
    if "status" in updates and updates["status"] != user.status:
        mark_user_everywhere(db, user.id)

    for field, action in (("role", ROLE_UPDATED), ("status", STATUS_UPDATED)):
        old, new = getattr(user, field), updates.get(field, getattr(user, field))
        if new != old:
            log_admin_action(
                db,
                user,
                action,
                client=client,
                session=session,
                extra_data={"old": old, "new": new},
            )

    for field, value in updates.items():
        setattr(user, field, value)

    if updates.get("status") == "active" and user.age_locked_at is not None:
        user.date_of_birth = None
        user.age_locked_at = None

    if "status" in updates and updates["status"] != "active":
        revoke_all_sessions(db, user.id)

    db.commit()
    db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# DELETE /admin/users/{user_id}/ — admin only
# ---------------------------------------------------------------------------
@router.delete(
    "/admin/users/{user_id}/",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={403: {"description": "A fresh code is needed first (detail.code step_up_required)"}},
)
def admin_delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
    session: UserSession = Depends(require_recent_code),
    client: RequestClient = Depends(get_request_client),
):
    """Delete any user. Admin only. Irreversible, so it needs a code entered in the last 10
    minutes; see POST /auth/step-up/.

    Everything personal goes: profile, experience, sessions, chapter and
    tournament memberships, form responses. Things they made for other people
    stay as history with the credit nulled — tournaments they own (left
    ownerless until an admin transfers them), forms, join codes, audit entries.
    See the SET NULL FKs on those models. Their security log stays too, unless the account is
    locked for an under-13 date of birth.

    Not yourself, though: deleting the account you are acting with is an
    irreversible accident, and the self-service DELETE /users/me/ exists for
    when it is genuinely intended (and asks for a password).
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if user.id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot delete your own account",
        )

    if user.age_locked_at is not None:
        erase_security_log(db, user)
    else:
        log_admin_action(db, user, ACCOUNT_DELETED, client=client, session=session)
    # Before the cascade removes the Discord link that names their account.
    mark_user_everywhere(db, user.id)
    db.delete(user)
    db.commit()


def _disconnect_google_of(
    db: Session, user: User, email: str, session: UserSession, client: RequestClient
) -> None:
    """Disconnects Google if `email` is its address, or whoever holds it could still sign in after
    an admin takes the address off the account."""
    google = google_identity(db, user)
    if google is not None and google.email_at_provider == email:
        db.delete(google)
        log_admin_action(
            db,
            user,
            GOOGLE_DISCONNECTED,
            client=client,
            session=session,
            extra_data={"email": email},
        )


# ---------------------------------------------------------------------------
# DELETE /admin/users/{user_id}/emails/{email_id}/ — admin only
# ---------------------------------------------------------------------------
@router.delete(
    "/admin/users/{user_id}/emails/{email_id}/",
    response_model=AdminUserEmailsResponse,
    responses={
        400: {"description": "The primary email can't be removed"},
        403: {"description": "A fresh code is needed first (detail.code step_up_required)"},
        404: {"description": "User or email not found"},
    },
)
def admin_remove_email(
    user_id: int,
    email_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    session: UserSession = Depends(require_recent_code),
    client: RequestClient = Depends(get_request_client),
):
    """
    Removes one of a user's emails, other than the primary. Codes and links already sent to it stop
    working, and Google is disconnected if it's Google's address, even when the user has no
    password: they can set one with Forgot password. Needs a code entered in the last 10 minutes;
    see POST /auth/step-up/.
    """
    user = find_user_by_id(db, user_id)
    lock_emails(db, user)
    row = own_email(user, email_id)
    if row.is_primary:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Change the primary email instead of removing it."
        )
    log_admin_action(
        db, user, EMAIL_REMOVED, client=client, session=session, extra_data={"email": row.email}
    )
    _disconnect_google_of(db, user, row.email, session, client)
    close_codes_and_links(db, user, email=row.email)
    # Undo links too: one sent here while it was the primary could take the account back.
    db.query(VerificationToken).filter(
        VerificationToken.user_id == user.id,
        VerificationToken.new_email == row.email,
        VerificationToken.used_at.is_(None),
    ).update({"used_at": datetime.now(UTC)}, synchronize_session=False)
    user.emails.remove(row)
    db.commit()
    db.refresh(user)
    logger.warning("Admin %s removed email %s from user %s", admin.id, email_id, user.id)
    return user


# ---------------------------------------------------------------------------
# DELETE /admin/users/{user_id}/emails/{email_id}/suppression/ — admin only
# ---------------------------------------------------------------------------
@router.delete(
    "/admin/users/{user_id}/emails/{email_id}/suppression/",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={502: {"description": "SES couldn't remove the address from its suppression list"}},
)
def admin_clear_email_suppression(
    user_id: int,
    email_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    session: UserSession = Depends(get_current_session),
    client: RequestClient = Depends(get_request_client),
):
    """
    Lets email reach one of a user's addresses again after a bounce or complaint, once they
    confirm it works. Also removes the address from the SES account suppression list, which would
    otherwise keep dropping it. A bounced address stays unverified until a code sent to it is
    entered. Does nothing if the address isn't suppressed.
    """
    user = find_user_by_id(db, user_id)
    email = own_email(user, email_id).email
    suppression = find_suppression(db, email)
    if suppression is None:
        return

    try:
        remove_from_ses_suppression_list(email)
    except (BotoCoreError, ClientError) as e:
        logger.exception("Couldn't remove %s from the SES suppression list", email)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "SES couldn't remove the address. Try again."
        ) from e

    db.delete(suppression)
    log_admin_action(
        db, user, EMAIL_UNBLOCKED, client=client, session=session, extra_data={"email": email}
    )
    db.commit()
    logger.warning("Admin %s cleared the email suppression for user %s", admin.id, user.id)


# ---------------------------------------------------------------------------
# POST /admin/users/{user_id}/password-reset/ — admin only
# ---------------------------------------------------------------------------
@router.post(
    "/admin/users/{user_id}/password-reset/",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    responses={
        409: {"description": "Email to the user's address has bounced"},
        429: {"description": "Reset requested too recently"},
    },
)
def admin_send_password_reset(
    user_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
    session: UserSession = Depends(get_current_session),
    client: RequestClient = Depends(get_request_client),
):
    """
    Sends the same reset email the public forgot-password flow sends, on an
    admin's behalf. Unlike that route, it reports a 429 instead of a uniform
    200, since an admin already knows the account exists.

    Status isn't checked: a deactivated or locked user still can't log in, so
    resetting their password is harmless, and blocking it would get in the way
    of the reset-then-reactivate sequence.
    """
    user = find_user_by_id(db, user_id)
    if blocking_suppression(db, user.email):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Email to {user.email} has bounced, so no reset email was sent. Choose Allow email "
            "again once they confirm the address works.",
        )
    token = create_verification_token(db, user.id, "password_reset", new_email=user.email)
    queue_email(db, user.email, password_reset_email(token), link_token=token)
    log_admin_action(
        db,
        user,
        PASSWORD_RESET_SENT,
        client=client,
        session=session,
        extra_data={"email": user.email},
    )
    db.commit()

    return {"detail": "Password reset email sent"}


# ---------------------------------------------------------------------------
# POST /admin/users/{user_id}/sign-in-code/ — admin only
# ---------------------------------------------------------------------------
@router.post(
    "/admin/users/{user_id}/sign-in-code/",
    status_code=status.HTTP_201_CREATED,
    response_model=AdminSignInCodeResponse,
    responses={
        400: {"description": "User has no password or Google account to sign in with"},
        403: {"description": "A fresh code is needed first (detail.code step_up_required)"},
    },
)
def admin_create_sign_in_code(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    session: UserSession = Depends(require_recent_code),
    client: RequestClient = Depends(get_request_client),
):
    """
    Issues a one-time sign-in code for a user whose emails aren't arriving. They still sign in
    with their password or Google, then type this code where the emailed one would go. It works once, expires
    in 30 minutes, and replaces any earlier one. The code appears only in this response. Needs a
    code entered in the last 10 minutes; see POST /auth/step-up/.
    """
    user = find_user_by_id(db, user_id)
    has_google = (
        db.query(OAuthIdentity)
        .filter(OAuthIdentity.user_id == user.id, OAuthIdentity.provider == OAuthProvider.google)
        .first()
    )
    if not user.has_password and has_google is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This user has no password or Google account to sign in with.",
        )

    log_admin_action(db, user, SIGN_IN_CODE_ISSUED, client=client, session=session)
    code, row = start_admin_sign_in_code(db, user, admin)
    logger.warning("Admin %s issued a one-time sign-in code for user %s", admin.id, user.id)
    return AdminSignInCodeResponse(code=code, expires_at=row.expires_at)


# ---------------------------------------------------------------------------
# GET /users/me/ — current user's own profile. ?full=true for full response
# with experience lists eagerly loaded.
# ---------------------------------------------------------------------------
@router.get(
    "/users/me/",
    response_model=None,
    responses={
        403: {"description": "date_of_birth under 13: the account was locked (detail.code)"}
    },
)
def get_me(
    full: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    client: RequestClient = Depends(get_request_client),
):
    """A user whose date_of_birth is under 13 is locked and signed out with a 403
    (detail.code "under_minimum_age"), as when PATCH /users/me/ changes it to one."""
    if current_user.date_of_birth is not None and is_under_minimum_age(current_user.date_of_birth):
        return _lock_under_minimum_age(db, session, client, current_user.date_of_birth)
    if full:
        user = (
            db.query(User)
            .options(
                selectinload(User.competition_experience)
                .selectinload(UserCompetitionExperience.event)
                .selectinload(Event.category),
                selectinload(User.volunteer_experience)
                .selectinload(UserVolunteerExperience.event)
                .selectinload(Event.category),
                *Event.load_related_events(
                    selectinload(User.competition_experience).selectinload(
                        UserCompetitionExperience.event
                    )
                ),
                *Event.load_related_events(
                    selectinload(User.volunteer_experience).selectinload(
                        UserVolunteerExperience.event
                    )
                ),
                selectinload(User.memberships).options(*tournament_membership_loads()),
            )
            .filter(User.id == current_user.id)
            .first()
        )
        assert user is not None
        return _me_full(user, db)

    return _me_slim(current_user, db)


def _me_full(user: User, db: Session) -> UserMeFullResponse:
    response = UserMeFullResponse.model_validate(user, from_attributes=True)
    response.missing_profile_fields = compute_missing_profile_fields(user)
    suggested = suggest_university(db, user)
    if suggested is not None:
        response.suggested_university = UniversityResponse.model_validate(suggested)
    return response


def _me_slim(user: User, db: Session) -> UserMeSlimResponse:
    response = UserMeSlimResponse.model_validate(user)
    response.is_profile_complete = is_profile_complete(user, db=db)
    response.is_onboarding_complete = is_onboarding_complete(user, db=db)
    response.needs_parent_consent = needs_parent_consent(user)
    return response


# ---------------------------------------------------------------------------
# POST /users/me/accept-terms/ — accept the current Terms and Privacy Policy
# ---------------------------------------------------------------------------
@router.post(
    "/users/me/accept-terms/",
    response_model=UserMeSlimResponse,
    responses={422: {"description": "Under 18 without parent_consent (detail.code)"}},
)
def accept_terms(
    body: TermsAcceptanceRequest | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Records that the current user accepts the current Terms of Service and Privacy Policy.
    A user under 18 who hasn't yet confirmed parent or guardian consent must send
    parent_consent: true (see needs_parent_consent on GET /users/me/)."""
    require_parent_consent(user, body is not None and body.parent_consent)
    record_terms_acceptance(user)
    db.commit()
    db.refresh(user)
    return _me_slim(user, db)


# ---------------------------------------------------------------------------
# PATCH /users/me/ — authenticated user updates their own profile
# ---------------------------------------------------------------------------
@router.patch(
    "/users/me/",
    response_model=UserMeFullResponse,
    responses={
        403: {
            "description": "date_of_birth under 13: the account was deleted or locked (detail.code)"
        },
        422: {"description": "date_of_birth under 18 without parent_consent (detail.code)"},
    },
)
def update_user_me(
    body: UserUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    client: RequestClient = Depends(get_request_client),
):
    """
    Update the current user's own profile.
    Omitted fields are left unchanged. Explicit null clears a field.
    Emails are changed at /users/me/emails/.

    A date_of_birth under 13 signs the user out with a 403 (detail.code "under_minimum_age").
    A first date of birth deletes the account; changing an existing one locks the account
    until an admin deletes or reactivates it, so a typo can be fixed. A date under 18 needs
    parent_consent: true until the user has confirmed it once (422, detail.code
    "parent_consent_required").
    """
    updates = body.model_dump(exclude_unset=True, exclude={"parent_consent"})
    birth_date = updates.get("date_of_birth")
    if birth_date is not None and is_under_minimum_age(birth_date):
        if user.date_of_birth is None:
            return _delete_under_minimum_age(db, user)
        return _lock_under_minimum_age(db, session, client, birth_date)

    mark_if_renamed(db, user, updates)
    for field, value in updates.items():
        setattr(user, field, value)
    if "date_of_birth" in updates or body.parent_consent:
        require_parent_consent(user, body.parent_consent)
    db.commit()
    db.refresh(user)

    return _me_full(user, db)


def _delete_under_minimum_age(db: Session, user: User) -> JSONResponse:
    require_not_last_admin(db, user)
    erase_security_log(db, user)
    mark_user_everywhere(db, user.id)
    db.delete(user)
    db.commit()
    return _under_minimum_age_response("We can't create an account for you.")


def _lock_under_minimum_age(
    db: Session, session: UserSession, client: RequestClient, birth_date: date
) -> JSONResponse:
    user = session.user
    require_not_last_admin(db, user)
    user.date_of_birth = birth_date
    user.status = "locked"
    user.age_locked_at = datetime.now(UTC)
    log_security_action(db, user, ACCOUNT_LOCKED, client=client, session=session)
    revoke_all_sessions(db, user.id)
    mark_user_everywhere(db, user.id)
    db.commit()
    return _under_minimum_age_response(AGE_LOCKED_MESSAGE)


def _under_minimum_age_response(message: str) -> JSONResponse:
    response = JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"detail": {"code": "under_minimum_age", "message": message}},
    )
    clear_auth_cookie(response)
    return response


# ---------------------------------------------------------------------------
# POST /users/me/deactivate/ — authenticated self-service deactivation
# ---------------------------------------------------------------------------
@router.post(
    "/users/me/deactivate/",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    responses={401: {"description": "Current password is incorrect"}},
)
def deactivate_me(
    body: AccountDeactivateRequest,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    client: RequestClient = Depends(get_request_client),
):
    """
    Reversible self-deactivation. Revokes every session for the user
    (including the one making this request) and clears the cookie on this
    response so the client isn't left holding a dead token.
    """
    if not user.hashed_password or not verify_password(body.password, user.hashed_password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Current password is incorrect")

    require_not_last_admin(db, user)

    user.status = "deactivated"
    log_security_action(db, user, ACCOUNT_DEACTIVATED, client=client, session=session)
    revoke_all_sessions(db, user.id)
    mark_user_everywhere(db, user.id)
    db.commit()

    clear_auth_cookie(response)
    return {"detail": "Account deactivated"}


# ---------------------------------------------------------------------------
# DELETE /users/me/ — authenticated self-service hard delete
# ---------------------------------------------------------------------------
@router.delete(
    "/users/me/",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    responses={401: {"description": "Current password is incorrect"}},
)
def delete_me(
    body: AccountDeleteRequest,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    client: RequestClient = Depends(get_request_client),
):
    """
    Irreversible hard delete — same reach as the admin delete above: personal
    data cascades away, owned tournaments and other credited rows survive
    with the user reference nulled.
    """
    if not user.hashed_password or not verify_password(body.password, user.hashed_password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Current password is incorrect")

    require_not_last_admin(db, user)

    log_security_action(db, user, ACCOUNT_DELETED, client=client)
    mark_user_everywhere(db, user.id)
    db.delete(user)
    db.commit()

    clear_auth_cookie(response)
    return {"detail": "Account successfully deleted"}


# ---------------------------------------------------------------------------
# GET /users/me/identities/ — linked OAuth accounts
# DELETE /users/me/identities/google/ — unlink, unless it's the only way in
# DELETE /users/me/identities/discord/ — unlink; Discord never signs in
# ---------------------------------------------------------------------------


def _identity_response(row: OAuthIdentity) -> OAuthIdentityResponse:
    return OAuthIdentityResponse(
        provider=row.provider.value,
        email_at_provider=row.email_at_provider,
        username_at_provider=row.username_at_provider,
        created_at=row.created_at,
    )


@router.get("/users/me/identities/", response_model=list[OAuthIdentityResponse])
def list_my_identities(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = db.query(OAuthIdentity).filter(OAuthIdentity.user_id == user.id).all()
    return [_identity_response(row) for row in rows]


@router.delete(
    "/users/me/identities/google/",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    responses={
        400: {"description": "No password set, or Google is not connected"},
        403: {"description": "A fresh code is needed first (detail.code step_up_required)"},
    },
)
def unlink_google(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(require_recent_code),
    client: RequestClient = Depends(get_request_client),
):
    """Google's address stays on the account. Emails the owner a link that undoes it."""
    row = google_identity(db, user)
    if row is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Google is not connected")
    if not user.has_password:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Set a password before disconnecting Google"
        )
    email = row.email_at_provider or ""
    token = create_undo_token(
        db, user, "google_disconnected", email, google_sub=row.provider_account_id
    )
    queue_email(db, user.email, identity_unlinked_notice(email, token), link_token=token)
    log_security_action(
        db,
        user,
        GOOGLE_DISCONNECTED,
        client=client,
        session=session,
        extra_data={"email": row.email_at_provider},
    )
    db.delete(row)
    db.commit()
    return {"detail": "Google disconnected"}


@router.delete(
    "/users/me/identities/discord/",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    responses={
        400: {"description": "Discord is not connected"},
        403: {"description": "A fresh code is needed first (detail.code step_up_required)"},
    },
)
def unlink_discord(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(require_recent_code),
    client: RequestClient = Depends(get_request_client),
):
    row = (
        db.query(OAuthIdentity)
        .filter(OAuthIdentity.user_id == user.id, OAuthIdentity.provider == OAuthProvider.discord)
        .first()
    )
    if row is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Discord is not connected")
    # The old account's managed roles are stripped; it's no longer linked to anyone.
    mark_account_everywhere(db, user.id, int(row.provider_account_id))
    queue_email(db, user.email, discord_unlinked_notice(row.username_at_provider))
    log_security_action(
        db,
        user,
        DISCORD_DISCONNECTED,
        client=client,
        session=session,
        extra_data={"username": row.username_at_provider},
    )
    db.delete(row)
    db.commit()
    return {"detail": "Discord disconnected"}


# ---------------------------------------------------------------------------
# GET /users/me/sessions/ — list the current user's active sessions
# ---------------------------------------------------------------------------
@router.get("/users/me/sessions/", response_model=list[SessionResponse])
def list_my_sessions(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    current_session: UserSession = Depends(get_current_session),
):
    """Lists active (not revoked, not expired) sessions, most recently active first."""
    now = datetime.now(UTC)
    sessions = (
        db.query(UserSession)
        .filter(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
        .order_by(UserSession.last_active_at.desc())
        .all()
    )

    return [
        SessionResponse(
            id=s.id,
            user_agent=s.user_agent,
            ip_address=s.ip_address,
            created_at=s.created_at,
            last_active_at=s.last_active_at,
            is_current=(s.id == current_session.id),
        )
        for s in sessions
    ]


# ---------------------------------------------------------------------------
# POST /users/me/sessions/logout-others/ — "log out everywhere" except here
# ---------------------------------------------------------------------------
@router.post(
    "/users/me/sessions/logout-others/",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
)
def logout_other_sessions(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    current_session: UserSession = Depends(get_current_session),
    client: RequestClient = Depends(get_request_client),
):
    """Revokes every session for the user except the one making this request."""
    log_security_action(db, user, OTHER_SESSIONS_REVOKED, client=client, session=current_session)
    revoke_all_other_sessions(db, user.id, current_session.id)
    return {"detail": "Logged out of all other sessions"}


# ---------------------------------------------------------------------------
# GET/PUT /users/me/display-config/ — the caller's own UI config for surfaces
# outside any tournament (the admin users table).
# ---------------------------------------------------------------------------
@router.get("/users/me/display-config/", response_model=dict[str, DisplayConfigSurface])
def get_my_display_config(user: User = Depends(get_current_user)):
    return user.display_config or {}


@router.put("/users/me/display-config/", response_model=dict[str, DisplayConfigSurface])
def update_my_display_config(
    payload: dict[str, DisplayConfigSurface],
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Replaces the caller's display config with the surfaces sent."""
    validate_user_display_config(user, payload)
    user.display_config = {surface: config.model_dump() for surface, config in payload.items()}
    db.commit()
    return user.display_config


# ---------------------------------------------------------------------------
# /users/me/saved-filters/ — the caller's named filters on surfaces outside
# any tournament. Tournament tables keep theirs under the tournament.
# ---------------------------------------------------------------------------
@router.get("/users/me/saved-filters/", response_model=list[SavedFilterRead])
def list_my_saved_filters(
    surface: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return list_saved_filters(db, user.id, None, surface)


@router.post(
    "/users/me/saved-filters/",
    response_model=SavedFilterRead,
    status_code=status.HTTP_201_CREATED,
)
def create_my_saved_filter(
    payload: SavedFilterCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    filter_keys, _ = user_surface(user, payload.surface)
    return create_saved_filter(db, user.id, None, payload, filter_keys)


@router.patch("/users/me/saved-filters/{saved_id}/", response_model=SavedFilterRead)
def update_my_saved_filter(
    saved_id: int,
    payload: SavedFilterUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    saved = get_saved_filter_or_404(db, saved_id, user.id, None)
    filter_keys, _ = user_surface(user, saved.surface)
    return update_saved_filter(db, saved, payload, filter_keys)


@router.delete("/users/me/saved-filters/{saved_id}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_my_saved_filter(
    saved_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    db.delete(get_saved_filter_or_404(db, saved_id, user.id, None))
    db.commit()
