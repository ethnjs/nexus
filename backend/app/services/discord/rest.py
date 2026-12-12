"""Discord's REST API as the bot, through discord.py's HTTP client, which waits out rate limits
and retries. Every call NEXUS makes goes through one DiscordRest, from get_rest(), so tests
replace that one function with an in-memory server."""

import asyncio
import logging
import sys
from collections.abc import Awaitable
from typing import Any

import discord
import httpx2
from discord.http import HTTPClient, Route

from app.core.config import get_settings

GUILD_TEXT = 0
GUILD_CATEGORY = 4
GUILD_FORUM = 15
PINNED_THREAD = 1 << 1
ROLE_OVERWRITE = 0
MEMBER_OVERWRITE = 1
UNKNOWN_GUILD = 10004
MAX_PINNED_THREADS = 30047
# Covers waiting out one full role-create window (Discord reports 691 seconds) with room to spare.
REQUEST_DEADLINE = 15 * 60.0
# Discord allows two renames of a channel per 10 minutes. A rename it would hold longer than this
# is refused at once instead (discord.py's smallest max_ratelimit_timeout), so it can't stall a sync.
RENAME_WAIT = 30.0
GUILDS_PAGE = 200


class DiscordWaitTooLong(Exception):
    def __init__(self) -> None:
        minutes = round(REQUEST_DEADLINE / 60)
        super().__init__(
            f"Discord kept lobot waiting over {minutes} minutes, most likely a rate limit. "
            "Try again later."
        )


def unknown_guild(exc: BaseException) -> bool:
    """Whether Discord says the server doesn't exist for the bot, as it does once the server is
    deleted or the bot removed from it."""
    return isinstance(exc, discord.NotFound) and exc.code == UNKNOWN_GUILD


def refused(exc: BaseException) -> bool:
    """Whether Discord answered no (a 4xx other than Unknown Guild) rather than failing."""
    return (
        isinstance(exc, discord.HTTPException)
        and 400 <= exc.status < 500
        and not unknown_guild(exc)
    )


def log_failure(logger: logging.Logger, message: str, *args: object) -> None:
    """Logs the exception being handled: one line when Discord couldn't be reached at all (DNS,
    refused connections, socket timeouts), which an outage repeats on every retry; otherwise a
    traceback."""
    if isinstance(sys.exc_info()[1], OSError):
        logger.warning(f"{message}: couldn't reach Discord (%s)", *args, sys.exc_info()[1])
    else:
        logger.exception(message, *args)


log = logging.getLogger(__name__)

# Shown with their values. Every other field is named only, so nicknames, message text and
# permission bits stay out of the logs.
_SHOWN_FIELDS = ("name", "parent_id")


def log_call(route: Route, body: Any, error: discord.HTTPException | None = None) -> None:
    """One line per change lobot makes in Discord, and per refused call except a 404, which
    callers expect for members not in a server and objects already gone. Reads aren't logged."""
    path = route.url.removeprefix(Route.BASE)
    if error is not None:
        if error.status != 404:
            log.warning("Discord refused %s %s: %s", route.method, path, error)
        return
    if route.method == "GET":
        return
    if isinstance(body, list):
        summary = f" ({len(body)} position{'' if len(body) == 1 else 's'})"
    elif isinstance(body, dict):
        shown = "".join(f" {k}={body[k]!r}" for k in _SHOWN_FIELDS if k in body)
        named = sorted(k for k in body if k not in _SHOWN_FIELDS)
        summary = shown + (f" ({', '.join(named)})" if named else "")
    else:
        summary = ""
    log.info("%s %s%s", route.method, path, summary)


async def _within_deadline[T](request: Awaitable[T]) -> T:
    deadline = asyncio.timeout(REQUEST_DEADLINE)
    try:
        async with deadline:
            return await request
    except TimeoutError:
        # aiohttp's own socket timeouts are TimeoutErrors too, and aren't waits.
        if deadline.expired():
            raise DiscordWaitTooLong() from None
        raise


class DiscordRest:
    def __init__(self, token: str) -> None:
        self._token = token
        # One client per max_ratelimit_timeout: renames get their own, so their refusals can't
        # touch other calls' rate-limit state.
        self._clients: dict[float | None, HTTPClient] = {}
        self._login: asyncio.Lock | None = None
        self.bot_user_id: int | None = None

    async def _client(self, max_wait: float | None) -> HTTPClient:
        if max_wait not in self._clients:
            if self._login is None:
                self._login = asyncio.Lock()
            async with self._login:
                if max_wait not in self._clients:
                    http = _http_client(max_wait)
                    try:
                        user = await http.static_login(self._token)
                    except BaseException:
                        # static_login opens its session first and leaves it open when it fails.
                        await http.close()
                        raise
                    self.bot_user_id = int(user["id"])
                    self._clients[max_wait] = http
        return self._clients[max_wait]

    async def _request(self, route: Route, *, max_wait: float | None = None, **kwargs: Any) -> Any:
        http = await self._client(max_wait)
        try:
            result = await _within_deadline(http.request(route, **kwargs))
        except discord.HTTPException as exc:
            log_call(route, kwargs.get("json"), exc)
            raise
        log_call(route, kwargs.get("json"))
        return result

    async def close(self) -> None:
        clients, self._clients = self._clients, {}
        for http in clients.values():
            await http.close()

    async def me(self) -> int:
        """The bot's own user id."""
        if self.bot_user_id is None:
            await self._request(Route("GET", "/users/@me"))
        assert self.bot_user_id is not None
        return self.bot_user_id

    async def commands(self) -> list[dict[str, Any]]:
        """lobot's registered slash commands: the dev server's in development, else global."""
        settings = get_settings()
        application_id = settings.discord_application_id
        if settings.discord_dev_guild_id:
            route = Route(
                "GET",
                "/applications/{application_id}/guilds/{guild_id}/commands",
                application_id=application_id,
                guild_id=settings.discord_dev_guild_id,
            )
        else:
            route = Route(
                "GET", "/applications/{application_id}/commands", application_id=application_id
            )
        return await self._request(route)

    async def guilds(self) -> list[dict[str, Any]]:
        """Every server the bot is in, as Discord's partial guild objects."""
        found: list[dict[str, Any]] = []
        while True:
            params: dict[str, Any] = {"limit": GUILDS_PAGE}
            if found:
                params["after"] = found[-1]["id"]
            page = await self._request(Route("GET", "/users/@me/guilds"), params=params)
            found.extend(page)
            if len(page) < GUILDS_PAGE:
                return found

    async def guild(self, guild_id: int) -> dict[str, Any]:
        """Includes `owner_id` and every role."""
        return await self._request(Route("GET", "/guilds/{guild_id}", guild_id=guild_id))

    async def channels(self, guild_id: int) -> list[dict[str, Any]]:
        return await self._request(Route("GET", "/guilds/{guild_id}/channels", guild_id=guild_id))

    async def member(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        route = Route(
            "GET", "/guilds/{guild_id}/members/{user_id}", guild_id=guild_id, user_id=user_id
        )
        try:
            return await self._request(route)
        except discord.NotFound:
            return None

    async def members(
        self, guild_id: int, *, after: int = 0, limit: int = 1000
    ) -> list[dict[str, Any]]:
        """One page of members, in id order after `after`. Needs the Server Members intent."""
        route = Route("GET", "/guilds/{guild_id}/members", guild_id=guild_id)
        return await self._request(route, params={"limit": limit, "after": after})

    async def add_member_role(self, guild_id: int, user_id: int, role_id: int) -> None:
        route = Route(
            "PUT",
            "/guilds/{guild_id}/members/{user_id}/roles/{role_id}",
            guild_id=guild_id,
            user_id=user_id,
            role_id=role_id,
        )
        try:
            await self._request(route)
        except discord.NotFound:
            return

    async def remove_member_role(self, guild_id: int, user_id: int, role_id: int) -> None:
        route = Route(
            "DELETE",
            "/guilds/{guild_id}/members/{user_id}/roles/{role_id}",
            guild_id=guild_id,
            user_id=user_id,
            role_id=role_id,
        )
        try:
            await self._request(route)
        except discord.NotFound:
            return

    async def edit_member_nick(self, guild_id: int, user_id: int, nick: str) -> bool:
        """False if Discord refused the nickname, as its validation or the server's AutoMod can.
        Server errors still raise."""
        route = Route(
            "PATCH", "/guilds/{guild_id}/members/{user_id}", guild_id=guild_id, user_id=user_id
        )
        try:
            await self._request(route, json={"nick": nick})
        except discord.DiscordServerError:
            raise
        except discord.HTTPException:
            return False
        return True

    async def leave_guild(self, guild_id: int) -> None:
        route = Route("DELETE", "/users/@me/guilds/{guild_id}", guild_id=guild_id)
        try:
            await self._request(route)
        except discord.NotFound:
            return

    async def delete_role(self, guild_id: int, role_id: int) -> None:
        route = Route(
            "DELETE", "/guilds/{guild_id}/roles/{role_id}", guild_id=guild_id, role_id=role_id
        )
        try:
            await self._request(route)
        except discord.NotFound:
            return

    async def create_role(
        self, guild_id: int, *, name: str, permissions: int, hoist: bool = False
    ) -> dict[str, Any]:
        route = Route("POST", "/guilds/{guild_id}/roles", guild_id=guild_id)
        body = {"name": name, "permissions": str(permissions), "hoist": hoist}
        return await self._request(route, json=body)

    async def edit_role(self, guild_id: int, role_id: int, **fields: Any) -> dict[str, Any]:
        """`fields`: any of name and permissions."""
        if "permissions" in fields:
            fields["permissions"] = str(fields["permissions"])
        route = Route(
            "PATCH", "/guilds/{guild_id}/roles/{role_id}", guild_id=guild_id, role_id=role_id
        )
        return await self._request(route, json=fields)

    async def move_roles(self, guild_id: int, positions: list[dict[str, Any]]) -> None:
        await self._request(
            Route("PATCH", "/guilds/{guild_id}/roles", guild_id=guild_id), json=positions
        )

    async def create_channel(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        """`fields`: name, type, and optionally parent_id, position and permission_overwrites."""
        route = Route("POST", "/guilds/{guild_id}/channels", guild_id=guild_id)
        return await self._request(route, json=fields)

    async def channel(self, channel_id: int) -> dict[str, Any] | None:
        """A channel or thread, or None if it's gone."""
        route = Route("GET", "/channels/{channel_id}", channel_id=channel_id)
        try:
            return await self._request(route)
        except discord.NotFound:
            return None

    async def active_threads(self, guild_id: int) -> list[dict[str, Any]]:
        route = Route("GET", "/guilds/{guild_id}/threads/active", guild_id=guild_id)
        return (await self._request(route))["threads"]

    async def create_forum_post(self, forum_id: int, **fields: Any) -> dict[str, Any]:
        """`fields`: name, message, and optionally applied_tags and auto_archive_duration. The
        post's first message has the thread's id."""
        route = Route("POST", "/channels/{channel_id}/threads", channel_id=forum_id)
        return await self._request(route, json=fields)

    async def pin_message(self, channel_id: int, message_id: int) -> None:
        route = Route(
            "PUT",
            "/channels/{channel_id}/messages/pins/{message_id}",
            channel_id=channel_id,
            message_id=message_id,
        )
        await self._request(route)

    async def delete_channel(self, channel_id: int) -> None:
        route = Route("DELETE", "/channels/{channel_id}", channel_id=channel_id)
        try:
            await self._request(route)
        except discord.NotFound:
            return

    async def edit_channel(self, channel_id: int, **fields: Any) -> dict[str, Any]:
        """`fields`: any of name, parent_id, and permission_overwrites, which replaces them all; on
        a forum, available_tags and topic (its guidelines); on a thread, applied_tags, archived,
        and flags."""
        route = Route("PATCH", "/channels/{channel_id}", channel_id=channel_id)
        return await self._request(route, json=fields)

    async def rename_channel(self, channel_id: int, name: str) -> float | None:
        """Renames the channel, or, when Discord would hold the rename past RENAME_WAIT, returns
        the seconds until it would allow it, without waiting."""
        route = Route("PATCH", "/channels/{channel_id}", channel_id=channel_id)
        try:
            await self._request(route, max_wait=RENAME_WAIT, json={"name": name})
        except discord.RateLimited as exc:
            return exc.retry_after
        return None

    async def move_channels(self, guild_id: int, positions: list[dict[str, Any]]) -> None:
        """At most one entry per call may change parent_id."""
        route = Route("PATCH", "/guilds/{guild_id}/channels", guild_id=guild_id)
        await self._request(route, json=positions)

    async def put_overwrite(
        self, channel_id: int, target_id: int, *, allow: int, deny: int, type: int
    ) -> None:
        route = Route(
            "PUT",
            "/channels/{channel_id}/permissions/{target_id}",
            channel_id=channel_id,
            target_id=target_id,
        )
        await self._request(route, json={"allow": str(allow), "deny": str(deny), "type": type})

    async def delete_overwrite(self, channel_id: int, target_id: int) -> None:
        route = Route(
            "DELETE",
            "/channels/{channel_id}/permissions/{target_id}",
            channel_id=channel_id,
            target_id=target_id,
        )
        await self._request(route)

    async def message(self, channel_id: int, message_id: int) -> dict[str, Any] | None:
        route = Route(
            "GET",
            "/channels/{channel_id}/messages/{message_id}",
            channel_id=channel_id,
            message_id=message_id,
        )
        try:
            return await self._request(route)
        except (discord.NotFound, discord.Forbidden):
            return None

    async def send_message(self, channel_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        route = Route("POST", "/channels/{channel_id}/messages", channel_id=channel_id)
        return await self._request(route, json=payload)

    async def messages(self, channel_id: int, limit: int = 50) -> list[dict[str, Any]]:
        """The channel's latest messages, newest first."""
        route = Route("GET", "/channels/{channel_id}/messages", channel_id=channel_id)
        return await self._request(route, params={"limit": limit})

    async def edit_message(
        self, channel_id: int, message_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        route = Route(
            "PATCH",
            "/channels/{channel_id}/messages/{message_id}",
            channel_id=channel_id,
            message_id=message_id,
        )
        return await self._request(route, json=payload)

    async def edit_interaction_reply(self, token: str, payload: dict[str, Any]) -> None:
        """Edits the original reply to an interaction. Interaction tokens are bearer secrets for
        15 minutes: never log them, or the URLs that contain them."""
        application_id = get_settings().discord_application_id
        url = f"https://discord.com/api/v10/webhooks/{application_id}/{token}/messages/@original"
        try:
            async with httpx2.AsyncClient(timeout=10) as client:
                response = await client.patch(url, json=payload)
        except httpx2.HTTPError as exc:
            # `from None`: the original exception can carry the URL.
            raise InteractionReplyError(type(exc).__name__) from None
        if response.status_code >= 400:
            raise InteractionReplyError(f"HTTP {response.status_code}")


class InteractionReplyError(Exception):
    """Carries only a short reason, so the token-bearing URL never reaches a log."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"editing the interaction reply failed: {reason}")


def _http_client(max_wait: float | None = None) -> HTTPClient:
    # No max_ratelimit_timeout but for renames: discord.py checks it against a bucket's reset time
    # even with requests left, so Discord's 691-second role-create window would refuse every
    # second role.
    return HTTPClient(asyncio.get_running_loop(), max_ratelimit_timeout=max_wait)


_rest: DiscordRest | None = None


def get_rest() -> DiscordRest:
    global _rest
    if _rest is None:
        _rest = DiscordRest(get_settings().discord_bot_token)
    return _rest


async def close_rest() -> None:
    global _rest
    if _rest is not None:
        await _rest.close()
        _rest = None
