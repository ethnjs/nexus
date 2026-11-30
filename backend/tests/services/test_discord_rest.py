import asyncio
import json
import logging
from unittest.mock import Mock

import discord
import httpx2
import pytest
from discord.http import Route
from discord.utils import MISSING

from app.services.discord import rest
from app.services.discord.rest import DiscordRest, DiscordWaitTooLong, InteractionReplyError


def test_changes_are_logged_without_nicknames_or_permissions(caplog):
    caplog.set_level(logging.INFO, logger=rest.__name__)
    member = Route("PATCH", "/guilds/{guild_id}/members/{user_id}", guild_id=1, user_id=2)
    rest.log_call(member, {"nick": "Pat S."})
    roles = Route("POST", "/guilds/{guild_id}/roles", guild_id=1)
    rest.log_call(roles, {"name": "Runner", "permissions": "8", "hoist": False})
    rest.log_call(Route("PATCH", "/guilds/{guild_id}/roles", guild_id=1), [{"id": "3"}] * 2)
    rest.log_call(Route("GET", "/guilds/{guild_id}", guild_id=1), None)
    assert caplog.messages == [
        "PATCH /guilds/1/members/2 (nick)",
        "POST /guilds/1/roles name='Runner' (hoist, permissions)",
        "PATCH /guilds/1/roles (2 positions)",
    ]


def test_refused_calls_are_logged_except_404s(caplog):
    caplog.set_level(logging.INFO, logger=rest.__name__)
    route = Route(
        "PUT",
        "/guilds/{guild_id}/members/{user_id}/roles/{role_id}",
        guild_id=1,
        user_id=2,
        role_id=3,
    )
    gone = discord.NotFound(Mock(status=404, reason="Not Found"), {"code": 10007})
    refused = discord.HTTPException(
        Mock(status=400, reason="Bad Request"), {"code": 50013, "message": "Missing Permissions"}
    )
    rest.log_call(route, None, gone)
    rest.log_call(route, None, refused)
    assert caplog.messages == [
        "Discord refused PUT /guilds/1/members/2/roles/3: "
        "400 Bad Request (error code: 50013): Missing Permissions"
    ]


async def test_adding_a_role_to_a_member_who_left_does_nothing(monkeypatch):
    async def unknown_member(self, route, **kwargs):
        raise discord.NotFound(
            Mock(status=404, reason="Not Found"), {"code": 10007, "message": "Unknown Member"}
        )

    monkeypatch.setattr(DiscordRest, "_request", unknown_member)
    await DiscordRest("token").add_member_role(1, 2, 3)


async def test_tests_cannot_reach_the_real_discord_api():
    with pytest.raises(AssertionError, match="real API: GET /guilds/"):
        await DiscordRest("token").guild(1)


async def test_a_failed_reply_edit_raises_without_the_token(monkeypatch):
    async def time_out(self, url, **kwargs):
        raise httpx2.ReadTimeout(f"timed out reaching {url}")

    monkeypatch.setattr(httpx2.AsyncClient, "patch", time_out)
    with pytest.raises(InteractionReplyError) as caught:
        await DiscordRest("token").edit_interaction_reply("secret-token", {"content": "Hi"})
    assert str(caught.value) == "editing the interaction reply failed: ReadTimeout"
    assert caught.value.__suppress_context__


async def test_rate_limits_with_requests_left_dont_raise():
    http = rest._http_client()
    try:
        assert http.max_ratelimit_timeout is None
    finally:
        await http.close()


async def test_a_request_waiting_past_the_deadline_fails(monkeypatch):
    monkeypatch.setattr(rest, "REQUEST_DEADLINE", 0.01)
    with pytest.raises(DiscordWaitTooLong):
        await rest._within_deadline(asyncio.sleep(5))


async def test_other_timeouts_pass_through():
    async def socket_timeout():
        raise TimeoutError

    with pytest.raises(TimeoutError) as caught:
        await rest._within_deadline(socket_timeout())
    assert not isinstance(caught.value, DiscordWaitTooLong)


class _Response:
    """Enough of an aiohttp response for discord.py's request loop."""

    def __init__(self, status: int, body: dict, headers: dict):
        self.status = status
        self.reason = "Too Many Requests" if status == 429 else "OK"
        self.headers = {"content-type": "application/json", **headers}
        self._body = body

    async def text(self, encoding="utf-8"):
        return json.dumps(self._body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, responses: list[_Response]):
        self.responses = responses
        self.sent = 0

    def request(self, method, url, **kwargs):
        self.sent += 1
        return self.responses.pop(0)


# A channel rename refused the way Discord refuses a third rename within 10 minutes: a 429 from
# a sub-limit, with requests left in the route's bucket.
RENAME_REFUSED = _Response(
    429,
    {"message": "You are being rate limited.", "retry_after": 531.9, "global": False},
    {
        "Via": "1.1 google",
        "X-Ratelimit-Remaining": "4",
        "X-Ratelimit-Limit": "5",
        "X-Ratelimit-Reset-After": "4.0",
        "X-Ratelimit-Bucket": "abc",
    },
)
OK = _Response(
    200,
    {"id": "1"},
    {
        "X-Ratelimit-Remaining": "4",
        "X-Ratelimit-Limit": "5",
        "X-Ratelimit-Reset-After": "4.0",
        "X-Ratelimit-Bucket": "abc",
    },
)


async def test_a_held_rename_is_refused_at_once_and_holds_nothing_up():
    """Runs discord.py's own rate-limit handling: the rename client gives up on a long wait
    instead of sleeping, and the channel's next call goes straight through."""
    http = rest._http_client(rest.RENAME_WAIT)
    session = _Session([RENAME_REFUSED, OK])
    setattr(http, "_HTTPClient__session", session)  # noqa: B010
    # Set by static_login, which would reach Discord.
    http._global_over = asyncio.Event()
    http._global_over.set()
    route = Route("PATCH", "/channels/{channel_id}", channel_id=1)
    try:
        async with asyncio.timeout(2):
            with pytest.raises(discord.RateLimited) as caught:
                await http.request(route, json={"name": "renamed"})
            assert caught.value.retry_after == pytest.approx(531.9)
            assert await http.request(route, json={"parent_id": "2"}) == {"id": "1"}
    finally:
        setattr(http, "_HTTPClient__session", MISSING)  # noqa: B010
    assert session.sent == 2


async def test_rename_channel_returns_the_wait_discord_asks_for(monkeypatch):
    calls = []

    async def held(self, route, *, max_wait=None, **kwargs):
        calls.append((route.path, max_wait, kwargs["json"]))
        raise discord.RateLimited(531.9)

    monkeypatch.setattr(DiscordRest, "_request", held)
    assert await DiscordRest("token").rename_channel(5, "renamed") == pytest.approx(531.9)
    assert calls == [("/channels/{channel_id}", rest.RENAME_WAIT, {"name": "renamed"})]
