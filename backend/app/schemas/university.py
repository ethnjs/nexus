from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel
from pydantic_core import PydanticCustomError

from app.core.user_emails import PERSONAL_DOMAINS

_DOMAIN = re.compile(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}")


def _clean_domains(domains: list[str]) -> list[str]:
    cleaned = [domain.strip().lower().removeprefix("@") for domain in domains]
    for domain in cleaned:
        if not _DOMAIN.fullmatch(domain):
            raise PydanticCustomError(
                "email_domain",
                "{domain} isn't an email domain. Enter one like ucla.edu.",
                {"domain": domain or "A blank entry"},
            )
        if domain in PERSONAL_DOMAINS:
            raise PydanticCustomError(
                "email_domain",
                "{domain} is a personal email provider, not a university's.",
                {"domain": domain},
            )
    return list(dict.fromkeys(cleaned))


type EmailDomains = Annotated[list[str], AfterValidator(_clean_domains)]


# Request Schema
class UniversityCreate(BaseModel):
    name: str
    abbreviation: str | None = None
    location: str | None = None
    # Subdomains are covered: "ucla.edu" also matches g.ucla.edu.
    email_domains: EmailDomains = []


# Request Schema
class UniversityUpdate(BaseModel):
    name: str | None = None
    abbreviation: str | None = None
    location: str | None = None
    # Replaces the whole list; [] clears it.
    email_domains: EmailDomains = []


# Response Schema
class UniversityResponse(BaseModel):
    id: int
    name: str
    abbreviation: str | None = None
    location: str | None = None

    model_config = {"from_attributes": True}


class UniversityDetailResponse(UniversityResponse):
    email_domains: list[str]
