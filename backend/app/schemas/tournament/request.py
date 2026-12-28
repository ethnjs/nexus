from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.core.tournament.email_quota import MAX_DAILY_EMAIL_LIMIT
from app.schemas.tournament import AdminTournamentRead
from app.schemas.user import UserSlimResponse

type RequestKind = Literal["verification", "email_limit"]
type RequestStatus = Literal["pending", "approved", "declined"]
type Explanation = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]
type EmailLimit = Annotated[int, Field(ge=1, le=MAX_DAILY_EMAIL_LIMIT)]


class TournamentRequestCreate(BaseModel):
    kind: RequestKind
    # Markdown, in the subset form descriptions use.
    note: Explanation
    # Emails per 24 hours. Only for email_limit.
    requested_limit: EmailLimit | None = None

    @model_validator(mode="after")
    def validate_limit(self) -> TournamentRequestCreate:
        if (self.kind == "email_limit") != (self.requested_limit is not None):
            raise ValueError("requested_limit is required for email_limit, and only allowed there")
        return self


class TournamentRequestRead(BaseModel):
    id: int
    kind: RequestKind
    status: RequestStatus
    note: str
    requested_limit: int | None
    approved_limit: int | None
    decline_reason: str | None
    created_at: datetime
    reviewed_at: datetime | None

    model_config = {"from_attributes": True}


class SentTournamentRequestRead(TournamentRequestRead):
    # Null once their account is deleted.
    requested_by_name: str | None


class AdminTournamentRequestRead(TournamentRequestRead):
    tournament: AdminTournamentRead
    # Null once their account is deleted.
    requested_by: UserSlimResponse | None
    reviewed_by: UserSlimResponse | None


class RequestApprove(BaseModel):
    # Only for email_limit. Leave out to approve what was asked for.
    daily_email_limit: EmailLimit | None = None


class RequestDecline(BaseModel):
    reason: Explanation


class EmailLimitUpdate(BaseModel):
    # Null returns the tournament to the default.
    daily_email_limit: EmailLimit | None


class EmailLimitRead(BaseModel):
    id: int
    daily_email_limit: int
