"""Site admins' read-only view of every server lobot is in or is linked to."""

import asyncio
import logging
from typing import Any

import anyio
import discord
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session, joinedload

from app.api.routes.discord.guilds import READ_TIMEOUT_SECONDS
from app.core.auth import require_admin
from app.core.discord.build import build_running, sync_running
from app.core.discord.deps import discord_is_enabled
from app.core.discord.links import user_label
from app.db.session import get_db
from app.models.discord import DiscordGuildLink
from app.models.models import User
from app.schemas.discord import (
    AdminDiscordLink,
    AdminDiscordServer,
    AdminDiscordServers,
    DiscordLinkResponse,
)
from app.services.discord import rest as discord_rest

log = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/discord", tags=["discord"])


def _admin_link(link: DiscordGuildLink) -> AdminDiscordLink:
    base = DiscordLinkResponse.model_validate(link)
    base.installed_by_name = user_label(link.installed_by) if link.installed_by else None
    return AdminDiscordLink(
        **base.model_dump(),
        tournament_id=link.tournament_id,
        tournament_name=link.tournament.name,
        tournament_year=link.tournament.season_year,
        track_id=link.track_id,
        track_name=link.track.name,
        build_running=build_running(link),
        sync_running=sync_running(link),
    )


def _icon_url(guild: dict[str, Any]) -> str | None:
    icon = guild.get("icon")
    return f"https://cdn.discordapp.com/icons/{guild['id']}/{icon}.png" if icon else None


def _lobot_guilds() -> list[dict[str, Any]] | None:
    """lobot's servers, or None when Discord doesn't answer in time."""
    try:
        return anyio.from_thread.run(
            lambda: asyncio.wait_for(discord_rest.get_rest().guilds(), READ_TIMEOUT_SECONDS)
        )
    except (TimeoutError, OSError, discord.HTTPException, discord_rest.DiscordWaitTooLong):
        discord_rest.log_failure(log, "Listing lobot's servers failed")
        return None


@router.get("/servers/", response_model=AdminDiscordServers)
def list_discord_servers(
    db: Session = Depends(get_db),
    enabled: bool = Depends(discord_is_enabled),
    _: User = Depends(require_admin),
):
    """Every server lobot is in, and every server linked to a track, linked ones first. Admin only."""
    links = (
        db.query(DiscordGuildLink)
        .options(
            joinedload(DiscordGuildLink.tournament),
            joinedload(DiscordGuildLink.track),
            joinedload(DiscordGuildLink.installed_by),
        )
        .all()
    )
    links.sort(key=lambda link: (link.tournament.name.lower(), link.track.name.lower()))
    guilds = _lobot_guilds() if enabled else None
    live = {int(guild["id"]): guild for guild in guilds or []}

    servers = [
        AdminDiscordServer(
            guild_id=link.guild_id,
            name=live[link.guild_id]["name"] if link.guild_id in live else link.guild_name,
            icon_url=_icon_url(live[link.guild_id]) if link.guild_id in live else None,
            in_server=None if guilds is None else link.guild_id in live,
            link=_admin_link(link),
        )
        for link in links
    ]
    linked = {link.guild_id for link in links}
    servers += [
        AdminDiscordServer(
            guild_id=guild_id,
            name=guild["name"],
            icon_url=_icon_url(guild),
            in_server=True,
            link=None,
        )
        for guild_id, guild in sorted(live.items(), key=lambda item: item[1]["name"].lower())
        if guild_id not in linked
    ]
    return AdminDiscordServers(
        discord_enabled=enabled,
        discord_unreachable=enabled and guilds is None,
        servers=servers,
    )
