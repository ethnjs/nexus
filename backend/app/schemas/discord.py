from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, PlainSerializer

from app.models.discord import CategoryGrouping

# Discord ids pass 2^53, so they'd lose precision as JSON numbers in the browser.
Snowflake = Annotated[int, PlainSerializer(str, return_type=str)]


class DiscordLinkResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    guild_id: Snowflake
    guild_name: str | None
    merge_divisions: bool
    category_grouping: CategoryGrouping
    installed_by_name: str | None = None
    built_at: datetime | None
    bot_removed_at: datetime | None
    last_build_at: datetime | None
    last_build_status: str | None
    last_build_error: str | None
    last_sync_error: str | None
    last_sync_warning: str | None
    created_at: datetime


class DiscordTrackStatus(BaseModel):
    track_id: int
    # Null when no server is linked to the track.
    link: DiscordLinkResponse | None


class DiscordLinkUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    merge_divisions: bool | None = None
    category_grouping: CategoryGrouping | None = None


class DiscordBuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reset: bool = False
    # True asks for the preview; False runs the build, and needs the preview's token.
    dry_run: bool = True
    preview_token: str | None = None


class DiscordPreviewGroup(BaseModel):
    title: str
    items: list[str]


class DiscordBuildPreview(BaseModel):
    groups: list[DiscordPreviewGroup]
    warnings: list[str]
    # Anything here means the build can't run; the token is then null.
    blockers: list[str]
    # Confirms this preview for 10 minutes. Null when there's nothing to do or it's blocked.
    preview_token: str | None


class AdminDiscordLink(DiscordLinkResponse):
    tournament_id: int
    tournament_name: str
    tournament_year: int | None
    track_id: int
    track_name: str
    build_running: bool
    sync_running: bool


class AdminDiscordServer(BaseModel):
    guild_id: Snowflake
    # Discord's current name, or the last one stored on the link when Discord wasn't asked.
    name: str | None
    icon_url: str | None
    # Whether lobot is in the server; null when Discord is off or couldn't be reached.
    in_server: bool | None
    link: AdminDiscordLink | None


class AdminDiscordServers(BaseModel):
    discord_enabled: bool
    # Discord was asked for lobot's servers and didn't answer, so only linked ones are listed.
    discord_unreachable: bool
    servers: list[AdminDiscordServer]
