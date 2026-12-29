from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class AdminEmailRead(BaseModel):
    """An email NEXUS sent or tried to send, as admins see it. Its text isn't included: it can
    hold codes and links."""

    id: int
    email: str
    # The recipient's name as staff or an import entered it, for a member invitation.
    name: str | None = None
    subject: str
    # What it was for, as in EmailKind. Null on emails queued before this was recorded.
    kind: str | None
    # "sent" means the email provider accepted it. "skipped" means it was never sent, such as to
    # an address that bounced before or with a code that was replaced; `error` says why.
    status: Literal["queued", "sent", "failed", "skipped", "bounced", "complained"]
    error: str | None
    created_at: datetime
    # When it was sent, failed, or was skipped. Null while it waits.
    finished_at: datetime | None
    # Null for a test of an announcement.
    announcement_id: int | None
    # The tournament that sent it, or that NEXUS's own email is about. Null for an account email.
    tournament_id: int | None
    tournament_name: str | None
    # Whether the tournament's staff sent it, rather than NEXUS.
    from_tournament: bool
    # Who sent the invite or announcement. Null when NEXUS sent it, as are the invite and form, and
    # once the sender's account is deleted.
    sender_id: int | None
    sender_name: str | None
    join_code: str | None = None
    join_code_label: str | None = None
    form_id: str | None = None
    form_name: str | None = None


class AdminEmailUsageRead(BaseModel):
    """How much of the Amazon SES account's daily quota NEXUS has used."""

    limit: int
    # Sent in the last 24 hours, or waiting to be.
    used: int
    # When the oldest of those stop counting, and how many do.
    next_freed_at: datetime | None
    next_freed_count: int


class BlockedEmailAccount(BaseModel):
    id: int
    name: str | None


class BlockedEmailRead(BaseModel):
    """An address SES reported. A bounce stops every email to it; a complaint stops all but
    those about the account's security."""

    id: int
    email: str
    reason: Literal["bounce", "complaint"]
    # SES's bounce subtype or complaint feedback type.
    detail: str | None
    created_at: datetime
    # The account that has the address, if one does.
    account: BlockedEmailAccount | None


class BlockedEmailPage(BaseModel):
    items: list[BlockedEmailRead]
    # Pass back as ?before_id= to fetch the next page. None means no more results.
    next_before_id: int | None = None


class AdminEmailPage(BaseModel):
    items: list[AdminEmailRead]
    # Pass back as ?before_id= to fetch the next page. None means no more results.
    next_before_id: int | None = None
