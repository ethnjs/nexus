"""The bot's gateway connection. It keeps the bot online and receives server events; slash
commands and buttons arrive over HTTP instead (routes/discord/interactions.py)."""

import asyncio
import logging
from datetime import datetime
from typing import Protocol

import discord

from app.services.discord.commands import sync_commands
from app.services.discord.rest import log_failure

log = logging.getLogger(__name__)

# The bot never joins voice, so discord.py's warnings about missing voice libraries are noise.
discord.VoiceClient.warn_nacl = False
discord.VoiceClient.warn_dave = False

MISSING_ACCESS = 50001
FIRST_RETRY_SECONDS = 5.0
MAX_RETRY_SECONDS = 300.0


class GatewayEvents(Protocol):
    """NEXUS-side reactions to gateway events. Called off the event loop, so they may block."""

    def guild_removed(self, guild_id: int) -> None: ...
    def guild_renamed(self, guild_id: int, name: str) -> None: ...
    def member_joined(self, guild_id: int, user_id: int) -> None: ...
    def member_left(self, guild_id: int, user_id: int) -> None: ...
    def role_deleted(self, guild_id: int, role_id: int) -> None: ...
    def role_moved(self, guild_id: int) -> None: ...
    def channel_deleted(self, guild_id: int, channel_id: int) -> None: ...
    def channel_created(self, guild_id: int) -> None: ...
    def role_overwrites_removed(self, guild_id: int, role_ids: set[int]) -> None: ...
    def help_post_changed(self, guild_id: int, post_id: int) -> None: ...


class _Client(discord.Client):
    def __init__(
        self, *, dev_guild_id: int | None, events: GatewayEvents, help_guide_title: str
    ) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.members = True
        intents.guild_messages = True
        super().__init__(
            intents=intents,
            max_messages=None,
            member_cache_flags=discord.MemberCacheFlags.none(),
            chunk_guilds_at_startup=False,
            status=discord.Status.online,
            activity=None,
        )
        self._dev_guild_id = dev_guild_id
        self._events = events
        self._help_guide_title = help_guide_title
        self.was_ready = False

    async def setup_hook(self) -> None:
        await self._register_commands()

    async def on_guild_join(self, guild: discord.Guild) -> None:
        if guild.id == self._dev_guild_id:
            await self._register_commands()

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        await asyncio.to_thread(self._events.guild_removed, guild.id)

    async def on_guild_update(self, before: discord.Guild, after: discord.Guild) -> None:
        if before.name != after.name:
            await asyncio.to_thread(self._events.guild_renamed, after.id, after.name)

    async def on_member_join(self, member: discord.Member) -> None:
        if not member.bot:
            await asyncio.to_thread(self._events.member_joined, member.guild.id, member.id)

    # The raw event, since on_member_remove fires only for cached members and nothing is cached.
    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent) -> None:
        if not payload.user.bot:
            await asyncio.to_thread(self._events.member_left, payload.guild_id, payload.user.id)

    async def on_guild_role_delete(self, role: discord.Role) -> None:
        await asyncio.to_thread(self._events.role_deleted, role.guild.id, role.id)

    async def on_guild_role_update(self, before: discord.Role, after: discord.Role) -> None:
        if before.position != after.position:
            await asyncio.to_thread(self._events.role_moved, after.guild.id)

    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await asyncio.to_thread(self._events.channel_deleted, channel.guild.id, channel.id)

    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        await asyncio.to_thread(self._events.channel_created, channel.guild.id)

    async def on_guild_channel_update(
        self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel
    ) -> None:
        removed = _role_targets(before) - _role_targets(after)
        if removed:
            await asyncio.to_thread(self._events.role_overwrites_removed, after.guild.id, removed)

    async def on_message(self, message: discord.Message) -> None:
        """Deletes what anyone else sends in #help's guide post, which has to stay free of
        messages. Read from the thread cache alone: the guide post's title is reserved."""
        post = message.channel
        assert self.user is not None
        if (
            not isinstance(post, discord.Thread)
            or post.owner_id != self.user.id
            or post.name != self._help_guide_title
            or message.author.id == self.user.id
        ):
            return
        try:
            await message.delete()
        except discord.NotFound:
            return
        except discord.HTTPException:
            log_failure(log, "Couldn't delete a message in the #help guide post")

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        # Only a post's first message has the post's id.
        if payload.guild_id and payload.message_id == payload.channel_id:
            await self._help_post_changed(payload.guild_id, payload.channel_id)

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id and payload.channel_id in payload.message_ids:
            await self._help_post_changed(payload.guild_id, payload.channel_id)

    async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent) -> None:
        await self._help_post_changed(payload.guild_id, payload.thread_id)

    async def _help_post_changed(self, guild_id: int, post_id: int) -> None:
        await asyncio.to_thread(self._events.help_post_changed, guild_id, post_id)

    async def _register_commands(self) -> None:
        assert self.application_id is not None
        scope = f"server {self._dev_guild_id}" if self._dev_guild_id else "global"
        try:
            if await sync_commands(self.http, self.application_id, self._dev_guild_id):
                log.info("Registered slash commands (%s)", scope)
        except discord.HTTPException as exc:
            if self._dev_guild_id and exc.code == MISSING_ACCESS:
                log.warning(
                    "Couldn't register slash commands: the bot isn't in DISCORD_DEV_GUILD_ID %s "
                    "yet. They register when it joins.",
                    self._dev_guild_id,
                )
            else:
                log.exception("Couldn't register slash commands (%s)", scope)

    async def on_ready(self) -> None:
        assert self.user is not None
        self.was_ready = True
        log.info("Connected to Discord as %s, in %d servers", self.user, len(self.guilds))


def _role_targets(channel: discord.abc.GuildChannel) -> set[int]:
    return {target.id for target in channel.overwrites if isinstance(target, discord.Role)}


class Gateway:
    """Runs the client as a background task, starting a new one after a failure until a stop():
    a closed discord.py client can't be restarted."""

    def __init__(
        self,
        token: str,
        *,
        dev_guild_id: int | None,
        events: GatewayEvents,
        help_guide_title: str,
    ) -> None:
        self._token = token
        self._dev_guild_id = dev_guild_id
        self._events = events
        # Passed in, since services can't import the help module, which uses the models.
        self._help_guide_title = help_guide_title
        self._client: _Client | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        delay = FIRST_RETRY_SECONDS
        while True:
            client = _Client(
                dev_guild_id=self._dev_guild_id,
                events=self._events,
                help_guide_title=self._help_guide_title,
            )
            self._client = client
            try:
                await client.start(self._token)
                return
            except discord.LoginFailure:
                log.error("Discord rejected DISCORD_BOT_TOKEN; the bot stays offline")
                return
            except discord.PrivilegedIntentsRequired:
                log.error(
                    "Turn on the Server Members intent in the Discord developer portal; "
                    "the bot stays offline"
                )
                return
            except Exception:
                # discord.py retries a dropped connection itself, but not a failed login.
                if client.was_ready:
                    delay = FIRST_RETRY_SECONDS
                log_failure(log, "The Discord gateway stopped; starting again in %.0f s", delay)
            finally:
                await client.close()
            await asyncio.sleep(delay)
            delay = min(delay * 2, MAX_RETRY_SECONDS)

    async def stop(self) -> None:
        if self._client is not None:
            # Closes with code 1000, which shows the bot offline right away.
            await self._client.close()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._client = None
        self._task = None

    def guilds(self) -> list[tuple[int, datetime | None]]:
        """Every server the bot is in, with when the bot joined it."""
        if self._client is None:
            return []
        return [(g.id, g.me.joined_at if g.me else None) for g in self._client.guilds]

    async def leave_guild(self, guild_id: int) -> None:
        if self._client is None:
            return
        try:
            await self._client.http.leave_guild(guild_id)
        except discord.NotFound:
            return
        except discord.HTTPException:
            log.exception("Couldn't leave server %s", guild_id)
            return
        log.info("Left server %s", guild_id)
