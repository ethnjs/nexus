"""The gateway's restarts and handlers, with discord.py's client stubbed out: nothing connects
to Discord."""

import asyncio
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from app.services.discord import gateway as gateway_module
from app.services.discord.gateway import Gateway, _Client

BOT = 900
GUIDE = "📝 Guide"


@pytest.fixture
def starts(monkeypatch) -> list[_Client]:
    """Each client the gateway starts. The first start fails like a Discord outage at login;
    later ones stay connected until closed."""
    started: list[_Client] = []

    async def start(self, token):
        started.append(self)
        if len(started) == 1:
            raise discord.DiscordServerError(Mock(status=503, reason="Service Unavailable"), "")
        await asyncio.Event().wait()

    async def close(self):
        return None

    monkeypatch.setattr(_Client, "start", start)
    monkeypatch.setattr(_Client, "close", close)
    monkeypatch.setattr(gateway_module, "FIRST_RETRY_SECONDS", 0.0)
    return started


async def _wait_for(predicate, timeout: float = 2.0) -> None:
    async def poll():
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout)


async def test_a_failed_start_is_retried_with_a_new_client(starts):
    gateway = Gateway("token", dev_guild_id=None, events=Mock(), help_guide_title=GUIDE)
    await gateway.start()
    await _wait_for(lambda: len(starts) == 2)
    assert starts[0] is not starts[1]
    await gateway.stop()


async def test_a_rejected_token_isnt_retried(starts, monkeypatch):
    async def rejected(self, token):
        starts.append(self)
        raise discord.LoginFailure("Improper token has been passed.")

    monkeypatch.setattr(_Client, "start", rejected)
    gateway = Gateway("token", dev_guild_id=None, events=Mock(), help_guide_title=GUIDE)
    await gateway.start()
    await _wait_for(lambda: len(starts) == 1)
    await asyncio.sleep(0.05)
    assert len(starts) == 1
    await gateway.stop()


async def test_stopping_ends_the_retries(starts, monkeypatch):
    monkeypatch.setattr(gateway_module, "FIRST_RETRY_SECONDS", 3600.0)
    gateway = Gateway("token", dev_guild_id=None, events=Mock(), help_guide_title=GUIDE)
    await gateway.start()
    await _wait_for(lambda: len(starts) == 1)
    await asyncio.wait_for(gateway.stop(), 1.0)


async def test_the_retry_delay_starts_over_after_a_connection(monkeypatch):
    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        delays.append(seconds)
        await real_sleep(0)

    attempts = 0

    async def start(self, token):
        nonlocal attempts
        attempts += 1
        if attempts == 5:
            await asyncio.Event().wait()
        self.was_ready = attempts == 3
        raise discord.DiscordServerError(Mock(status=503, reason="Service Unavailable"), "")

    async def close(self):
        return None

    monkeypatch.setattr(_Client, "start", start)
    monkeypatch.setattr(_Client, "close", close)
    monkeypatch.setattr(gateway_module.asyncio, "sleep", sleep)
    gateway = Gateway("token", dev_guild_id=None, events=Mock(), help_guide_title=GUIDE)
    await gateway.start()
    while attempts < 5:
        await real_sleep(0.01)
    assert delays == [5.0, 10.0, 5.0, 10.0]
    await gateway.stop()


def _client() -> _Client:
    client = _Client(dev_guild_id=None, events=Mock(), help_guide_title=GUIDE)
    client._connection.user = Mock(id=BOT)
    return client


def _message(author: int = 7, owner: int = BOT, name: str = GUIDE, thread: bool = True) -> Mock:
    channel = Mock(spec=discord.Thread if thread else discord.TextChannel)
    channel.owner_id, channel.name = owner, name
    return Mock(channel=channel, author=Mock(id=author), delete=AsyncMock())


@pytest.mark.parametrize(
    ("message", "deleted"),
    [
        (_message(), True),
        (_message(author=BOT), False),
        (_message(name="[Anatomy C] Need tape"), False),
        (_message(owner=7), False),
        (_message(thread=False), False),
    ],
)
async def test_only_others_messages_in_the_guide_post_are_deleted(message, deleted):
    await _client().on_message(message)
    assert message.delete.await_count == deleted


async def test_a_message_already_deleted_is_ignored():
    message = _message()
    message.delete.side_effect = discord.NotFound(Mock(status=404, reason="Not Found"), "")
    await _client().on_message(message)


async def test_deleting_a_posts_first_message_or_the_post_reports_it():
    events = Mock()
    client = _Client(dev_guild_id=None, events=events, help_guide_title=GUIDE)
    changed = events.help_post_changed
    await client.on_raw_message_delete(Mock(guild_id=1, channel_id=5, message_id=6))
    await client.on_raw_bulk_message_delete(Mock(guild_id=1, channel_id=5, message_ids={6, 7}))
    assert changed.call_count == 0
    await client.on_raw_message_delete(Mock(guild_id=1, channel_id=5, message_id=5))
    await client.on_raw_bulk_message_delete(Mock(guild_id=1, channel_id=5, message_ids={5, 7}))
    await client.on_raw_thread_delete(Mock(guild_id=1, thread_id=5))
    assert [c.args for c in changed.call_args_list] == [(1, 5)] * 3
