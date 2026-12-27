from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel


class MySecurityLogEntry(BaseModel):
    """An entry as its own user sees it: who an admin is, and their IP address and browser, are
    withheld."""

    id: int
    action: str
    extra_data: dict[str, Any] | None = None
    by_admin: bool
    # Always None for an admin's action.
    ip_address: str | None = None
    user_agent: str | None = None
    # Whether it was done from the session making this request.
    is_current: bool
    created_at: datetime


class MySecurityLogPage(BaseModel):
    items: list[MySecurityLogEntry]
    # Pass back as ?before_id= to fetch the next page. None means no more results.
    next_before_id: int | None = None


class AdminSecurityLogEntry(BaseModel):
    """An entry as admins see it. Only an admin's action has its IP address and browser: the
    privacy policy promises that staff don't see a user's."""

    id: int
    action: str
    extra_data: dict[str, Any] | None = None
    # Null once the account is deleted. Names are the current ones while it exists.
    user_id: int | None
    user_name: str | None
    # As it was when the entry was written.
    user_email: str
    actor_id: int | None
    actor_name: str | None
    actor_email: str
    by_admin: bool
    # The admin's. Always None for what a user did themselves.
    ip_address: str | None = None
    user_agent: str | None = None
    created_at: datetime


class AdminSecurityLogPage(BaseModel):
    items: list[AdminSecurityLogEntry]
    # Pass back as ?before_id= to fetch the next page. None means no more results.
    next_before_id: int | None = None
