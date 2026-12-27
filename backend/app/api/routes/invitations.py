from fastapi import APIRouter, Cookie, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.routes.auth import _challenge_response
from app.api.routes.user_emails import _require_addable, add_proven_email
from app.core.auth import (
    get_active_session,
    get_current_session,
    get_current_user,
    get_request_client,
)
from app.core.email_codes import start_challenge, verify_challenge
from app.core.email_outbox import queue_email
from app.core.security_log import RequestClient
from app.core.tournament import tournament_display_name
from app.core.tournament.invitations import (
    adds_address,
    approved_by_sign_in,
    find_invitation,
    is_claimed,
)
from app.core.user_emails import lock_emails
from app.db.session import get_db
from app.models.models import Tournament, User, UserSession, VerificationToken
from app.schemas.auth import (
    CodeChallengeResponse,
    InvitationAdd,
    InvitationResponse,
    InvitationToken,
    MessageResponse,
)
from app.services.email_service import invitation_code_email

router = APIRouter(prefix="/invitations", tags=["auth"])

GONE = "This invitation link no longer works."


def _require_invitation(db: Session, raw_token: str) -> VerificationToken:
    invitation = find_invitation(db, raw_token)
    if invitation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, GONE)
    return invitation


def _require_adds_address(invitation: VerificationToken) -> None:
    if not adds_address(invitation):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This invitation link has expired or was already used.",
        )


# A POST, so the token stays out of request logs.
@router.post(
    "/lookup/",
    response_model=InvitationResponse,
    responses={404: {"description": "Not a link we sent, or the invitation is gone"}},
)
def look_up_invitation(
    body: InvitationToken,
    access_token: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
):
    """
    Who an invitation email's link is for, and what the signed-in user, if any, has to do to
    accept it. Looking it up doesn't use it.
    """
    invitation = _require_invitation(db, body.token)
    session = get_active_session(db, access_token) if access_token else None
    tournament = db.get(Tournament, invitation.tournament_id)
    assert tournament is not None and invitation.new_email is not None
    return InvitationResponse(
        email=invitation.new_email,
        tournament_id=tournament.id,
        tournament_name=tournament_display_name(tournament),
        claimed=is_claimed(invitation),
        yours=session is not None and session.user_id == invitation.user_id,
        expired=not is_claimed(invitation) and not adds_address(invitation),
        needs_code=session is None or not approved_by_sign_in(session, invitation),
    )


@router.post(
    "/code/",
    response_model=CodeChallengeResponse,
    responses={
        400: {"description": "The link expired or was used, or the account is at its email limit"},
        404: {"description": "Not a link we sent, or the invitation is gone"},
        429: {"description": "Code sent too recently"},
    },
)
def send_invitation_code(
    body: InvitationToken,
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
):
    """
    Emails the signed-in user's primary address a code that allows adding the invited address.
    Send it to POST /invitations/add/.
    """
    invitation = _require_invitation(db, body.token)
    _require_adds_address(invitation)
    assert invitation.new_email is not None
    _require_addable(db, user, invitation.new_email)
    raw_token, code, row = start_challenge(
        db,
        "invitation",
        user=user,
        session=session,
        email=user.email,
        invitation_id=invitation.id,
    )
    sent = queue_email(db, user.email, invitation_code_email(code), email_code=row)
    db.commit()
    return _challenge_response(raw_token, row, sent)


@router.post(
    "/add/",
    response_model=MessageResponse,
    responses={
        400: {"description": "Incorrect code, an expired or used link, or over the email limit"},
        403: {"description": "A code is needed first (detail.code step_up_required)"},
        404: {"description": "Not a link we sent, or the invitation is gone"},
        409: {"description": "Email used by another account"},
    },
)
def add_invited_email(
    body: InvitationAdd,
    client: RequestClient = Depends(get_request_client),
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
):
    """
    Adds the invited address to the signed-in user's account, verified, and moves its invitations
    there. The link stands in for a code to that address. Needs the code from
    POST /invitations/code/, unless the user just signed in from this link with a code sent to
    their primary address. The primary address is emailed a link that undoes it.
    """
    invitation = _require_invitation(db, body.token)
    _require_adds_address(invitation)
    invitation_id = invitation.id
    if body.challenge_token is not None and body.code is not None:
        challenge, _ = verify_challenge(
            db,
            body.challenge_token,
            body.code,
            purposes=("invitation",),
            session_id=session.id,
        )
        if challenge.invitation_id != invitation_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "That code is for another invitation.")
    elif not approved_by_sign_in(session, invitation):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "step_up_required", "message": "Enter the code we emailed you to continue."},
        )

    lock_emails(db, user)
    # Read again under a lock, so the link can't be used twice at once.
    invitation = find_invitation(db, body.token, lock=True)
    if invitation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, GONE)
    _require_adds_address(invitation)
    assert invitation.new_email is not None
    _require_addable(db, user, invitation.new_email)
    add_proven_email(db, user, invitation.new_email, client, session)
    return {"detail": "Added"}
