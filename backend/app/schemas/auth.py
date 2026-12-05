from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.schemas.user import AdminUserSlimResponse


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


# The cap applies only where a password is set, never to login or
# current-password fields: passwords set before the cap existed may be longer.
# Mirrored in frontend/lib/auth.ts.
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128

PASSWORD_ERROR_MSG: dict[str, str] = {
    "length": f"Password must be {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters long.\n",
    "upper": "Password must include at least one uppercase letter.\n",
    "lower": "Password must include at least one lowercase letter.\n",
    "number": "Password must include at least one number.\n",
    "symbol": "Password must include at least one special symbol.\n",
    "valid": "Password contains an invalid character.\n",
}


def validate_password_strength(password: str) -> str:
    """
    Shared password strength check — used everywhere a password is set
    (register, change, reset, account setup, email-change revert). Raises
    ValueError listing every failed check.

    Only printable ASCII (33-126) is allowed, so every class below is an
    ASCII range. Validity is checked before classification so a disallowed
    character can never pass by satisfying a class.
    """
    # must be all true to pass
    checks: dict[str, bool] = {
        "length": False,
        "upper": False,
        "lower": False,
        "number": False,
        "symbol": False,
        "valid": True,
    }
    if PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        checks["length"] = True

    for c in password:
        if not 33 <= ord(c) <= 126:
            checks["valid"] = False
        elif "0" <= c <= "9":
            checks["number"] = True
        elif "A" <= c <= "Z":
            checks["upper"] = True
        elif "a" <= c <= "z":
            checks["lower"] = True
        else:
            # Every other printable ASCII character is punctuation or a symbol.
            checks["symbol"] = True

    if any(not value for value in checks.values()):
        msg = ""
        for key, value in checks.items():
            if not value:
                msg += PASSWORD_ERROR_MSG[key]

        raise ValueError(msg)

    return password


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    # role is intentionally excluded — all publicly registered users are "user".
    # name and phone are collected later in the shared /onboarding step.

    @field_validator("password")
    @classmethod
    def check_password(cls, password: str) -> str:
        return validate_password_strength(password)


class MessageResponse(BaseModel):
    detail: str


class AuthorizeUrlResponse(BaseModel):
    url: str


# ---------------------------------------------------------------------------
# Emailed codes — sign-in, sign-up, and step-up
# ---------------------------------------------------------------------------


class CodeChallengeResponse(BaseModel):
    """
    A code was emailed. Send it back with challenge_token to finish. expires_in and resend_in
    are seconds from this response, for clients whose clock may not match the server's.
    """

    challenge_token: str
    expires_at: datetime
    can_resend_at: datetime
    expires_in: int
    resend_in: int


class LoginResponse(BaseModel):
    """
    POST /auth/login. When code_required, challenge is set and user is null; otherwise the
    session cookie is set and user is the signed-in account.
    """

    code_required: bool
    challenge: CodeChallengeResponse | None = None
    user: AdminUserSlimResponse | None = None


class CodeVerifyRequest(BaseModel):
    challenge_token: str
    code: str = Field(max_length=32)


class CodeResendRequest(BaseModel):
    challenge_token: str


class AdminSignInCodeResponse(BaseModel):
    """POST /admin/users/{id}/sign-in-code. The code is shown only in this response."""

    code: str
    expires_at: datetime


# ---------------------------------------------------------------------------
# Account settings — email change, password change, password reset
# ---------------------------------------------------------------------------


class EmailChangeRequest(BaseModel):
    """POST /auth/email/request-change — authenticated."""

    new_email: EmailStr


class EmailPendingChangeResponse(BaseModel):
    """
    GET /auth/email/pending-change — authenticated.
    Also the response shape for POST /auth/email/request-change.

    Both fields null together means no email change is currently pending.
    """

    new_email: str | None = None
    can_resend_at: datetime | None = None


class PasswordChangeRequest(BaseModel):
    """POST /auth/password/change — authenticated."""

    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, password: str) -> str:
        return validate_password_strength(password)

    @model_validator(mode="after")
    def check_new_differs_from_current(self) -> "PasswordChangeRequest":
        if self.current_password == self.new_password:
            raise ValueError("New password must be different from current password.")
        return self


class PasswordResetRequest(BaseModel):
    """POST /auth/password/reset/request — logged out, by email."""

    email: EmailStr


class PasswordResetConfirm(BaseModel):
    """POST /auth/password/reset/confirm — logged out, token + new password."""

    token: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, password: str) -> str:
        return validate_password_strength(password)


class EmailChangeRevertConfirm(BaseModel):
    """
    POST /auth/email/revert — logged out, token + new password.

    Consumes an 'email_change_revert' token — undoes an in-progress or
    completed email change and forces a new password, since reaching this
    route at all means assume account compromise.
    """

    token: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, password: str) -> str:
        return validate_password_strength(password)


class AccountSetupConfirm(BaseModel):
    """
    POST /auth/account-setup/confirm — logged out.

    Consumes an 'account_setup' token and completes the account: sets the
    initial password. Mirrors sign-up's phase-1 fields, minus email (locked to
    the invited address). Phone and any name correction are handled afterward
    in the shared /onboarding step, same as regular sign-up users.

    Dormant: nothing currently mints an 'account_setup' token, so no user can
    reach status="invited". Kept for the invite flow's eventual producer — see
    the note on User.status.
    """

    token: str
    password: str

    @field_validator("password")
    @classmethod
    def check_password(cls, password: str) -> str:
        return validate_password_strength(password)


# ---------------------------------------------------------------------------
# Self-service deactivate / delete
# ---------------------------------------------------------------------------


class AccountDeactivateRequest(BaseModel):
    """
    POST /users/me/deactivate — authenticated.

    Reversible — sets status="deactivated" and revokes every session.
    """

    password: str


class PasswordSetRequest(BaseModel):
    """POST /auth/password/set — signed-in user who has no password yet."""

    new_password: str

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, password: str) -> str:
        return validate_password_strength(password)


class OAuthIdentityResponse(BaseModel):
    provider: str
    email_at_provider: str | None = None
    username_at_provider: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class AccountDeleteRequest(BaseModel):
    """
    DELETE /users/me — authenticated.

    Irreversible hard delete — cascades through TournamentMembership and
    everything else owned by the user.
    """

    password: str
