from __future__ import annotations

from datetime import datetime
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import BaseModel, StringConstraints, field_validator, model_validator

type Line = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=255, pattern=r"^[^\r\n]+$"),
]


class AnnouncementContent(BaseModel):
    subject: Line
    heading: Line
    # Markdown, in the subset form descriptions use.
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10_000)]
    button_label: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None
    ) = None
    button_url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2048)] | None = (
        None
    )

    @field_validator("button_url")
    @classmethod
    def validate_button_url(cls, url: str | None) -> str | None:
        if url is None:
            return None
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or any(c.isspace() for c in url)
        ):
            raise ValueError("The button's link must be a full http or https address")
        return url

    @model_validator(mode="after")
    def validate_button(self) -> AnnouncementContent:
        if (self.button_label is None) != (self.button_url is None):
            raise ValueError("A button needs both a label and a link")
        return self


class AnnouncementCreate(AnnouncementContent):
    # Made by the client for each announcement it composes, such as a UUID. Sending the same one
    # again returns the first announcement instead of emailing everyone twice.
    send_key: Annotated[str, StringConstraints(min_length=16, max_length=36)]


class AnnouncementPreview(BaseModel):
    html: str


class AnnouncementAudience(BaseModel):
    # Active users, leaving out addresses that bounced or reported NEXUS as spam.
    recipient_count: int
    # How many more emails NEXUS can send today.
    emails_left: int


class AnnouncementRead(AnnouncementContent):
    id: int
    recipient_count: int
    # Null once the sender's account is deleted.
    sender_id: int | None
    sender_name: str | None
    created_at: datetime


class AnnouncementPage(BaseModel):
    items: list[AnnouncementRead]
    # Pass back as ?before_id= to fetch the next page. None means no more results.
    next_before_id: int | None = None
