"""build() against the in-memory Discord server, with real NEXUS data in the test database."""

import asyncio
import threading
from datetime import timedelta
from unittest.mock import Mock

import discord
import pytest

from app.core.discord.build import (
    GATE_NOTICE,
    MOVE_ABOVE_LOBOT,
    PLAN_CHANGED,
    VOLUNTEER_GUIDE_URL,
    Snapshot,
    Target,
    _shows,
    above_bot_message,
    claim_build,
    claim_sync,
    match_event_channels,
    parse_roles,
    prepare,
    ranked_roles,
    release_sync,
    run_build,
    sync_warning,
    verify_message,
)
from app.core.discord.help import GUIDE_COLOR, GUIDE_SLOWMODE_SECONDS, OPEN_BUTTON, guide_post
from app.core.discord.layout import HELP_KEY, ChannelSpec, Layout, slug
from app.models.discord import (
    DiscordGuildLink,
    DiscordManagedChannel,
    DiscordManagedRole,
    DiscordSyncMark,
)
from app.models.models import (
    Event,
    EventCategory,
    TournamentBuilding,
    TournamentBuildingTrack,
    TournamentEvent,
    TournamentEventTrack,
    TournamentRole,
    TournamentRoom,
    utcnow,
)
from app.services.discord.permissions import (
    ADMINISTRATOR,
    CHANGE_NICKNAME,
    POSTING,
    READ_MESSAGE_HISTORY,
    SEND_MESSAGES,
    SEND_MESSAGES_IN_THREADS,
    STAFF_OVERWRITE,
    STAFF_PERMISSIONS,
    VIEW_CHANNEL,
)
from app.services.discord.rest import (
    GUILD_CATEGORY,
    GUILD_FORUM,
    MEMBER_OVERWRITE,
    PINNED_THREAD,
    ROLE_OVERWRITE,
)
from tests.core.conftest import GUILD_ID


async def _preview(link, scope, *, reset=False, target=None):
    plan, _, _ = await prepare(link.id, reset=reset, target=target, session_scope=scope)
    return plan


async def _build(db, link, scope, *, reset=False, target=None):
    assert claim_build(db, link.id)
    error, _ = await run_build(link.id, reset=reset, target=target, session_scope=scope)
    db.refresh(link)
    return error


async def _guild_roles(guild):
    return [dict(r) for r in guild.roles.values()]


def _ow(guild, channel_name: str, target_id: int, type: int | None = None):
    return guild.overwrite(guild.channel(channel_name, type), target_id)


class TestFirstBuild:
    async def test_a_plan_that_changed_since_the_preview_does_nothing(
        self, db, link, guild, scope, mock_discord_rest
    ):
        link.last_build_status, link.last_build_error = "failed", "An earlier failure"
        db.commit()
        previewed = (await _preview(link, scope)).digest()
        guild.add_role("Tournament Owner")
        claim = claim_build(db, link.id)
        assert claim is not None
        error, _ = await run_build(
            link.id, reset=False, target=None, session_scope=scope, previewed=previewed, claim=claim
        )
        assert error == PLAN_CHANGED
        assert mock_discord_rest.writes == []
        db.refresh(link)
        # Nothing ran, so the last build's outcome stays as it was.
        assert link.built_at is None
        assert (link.last_build_status, link.last_build_error) == ("failed", "An earlier failure")

    async def test_creates_roles_channels_and_the_gate(self, db, link, guild, scope):
        plan = await _preview(link, scope)
        groups = dict(plan.groups())
        assert "Role: Tournament Owner" in groups["Create"]
        assert "#verify message" in groups["Create"]
        assert groups["Gate"] == [GATE_NOTICE]

        assert await _build(db, link, scope) is None
        assert link.built_at is not None
        assert link.last_build_status == "succeeded"

        assert guild.roles_top_down() == [
            "NEXUS",
            "Tournament Owner",
            "Tournament Director",
            "Test Coordinator",
            "Volunteer Coordinator",
            *[
                r.label
                for r in sorted(
                    db.query(TournamentRole).filter_by(tournament_id=link.tournament_id),
                    key=lambda r: (r.rank, r.label.casefold()),
                )
                if r.rank > 20
            ],
            "Anatomy C",
            "Circuit Lab B",
            "Circuit Lab C",
            "Verified",
            "@everyone",
        ]
        assert int(guild.role("Tournament Owner")["permissions"]) == ADMINISTRATOR
        assert int(guild.role("Tournament Director")["permissions"]) == ADMINISTRATOR
        assert int(guild.role("Volunteer Coordinator")["permissions"]) == STAFF_PERMISSIONS
        assert int(guild.role("Runner")["permissions"]) == 0
        assert int(guild.role("Verified")["permissions"]) == VIEW_CHANNEL
        assert not int(guild.roles[GUILD_ID]["permissions"]) & (VIEW_CHANNEL | CHANGE_NICKNAME)

        assert guild.category_names() == [
            "Information",
            "Volunteers",
            "Rowland Hall",
            "Other Events",
        ]
        information = guild.channel("Information", GUILD_CATEGORY)
        assert guild.children(information) == ["announcements", "useful-links"]
        volunteers = guild.channel("Volunteers", GUILD_CATEGORY)
        assert guild.children(volunteers) == ["general", "help", "random"]
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        assert guild.children(rowland) == ["rowland-hall", "circuit-lab-b", "circuit-lab-c"]
        assert guild.children(guild.channel("Other Events", GUILD_CATEGORY)) == ["anatomy-c"]
        assert guild.children(None) == ["verify"]

    async def test_event_channel_overwrites(self, db, link, guild, scope):
        await _build(db, link, scope)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        event_role = int(guild.role("Circuit Lab C")["id"])
        other_event_role = int(guild.role("Circuit Lab B")["id"])
        assert _ow(guild, "circuit-lab-c", GUILD_ID) == (0, VIEW_CHANNEL)
        assert _ow(guild, "circuit-lab-c", event_role) == (VIEW_CHANNEL, 0)
        assert _ow(guild, "circuit-lab-c", staff) == (STAFF_OVERWRITE, 0)
        assert _ow(guild, "circuit-lab-c", other_event_role) is None
        assert _ow(guild, "Rowland Hall", staff) == (STAFF_OVERWRITE, 0)
        # Admin roles see everything through Administrator, so they need no overwrite.
        assert _ow(guild, "circuit-lab-c", int(guild.role("Tournament Director")["id"])) is None

    async def test_verify_channel_and_message(self, db, link, guild, scope, mock_discord_rest):
        await _build(db, link, scope)
        verified = int(guild.role("Verified")["id"])
        staff = int(guild.role("Test Coordinator")["id"])
        everyone_allow, everyone_deny = _ow(guild, "verify", GUILD_ID)
        assert everyone_allow == VIEW_CHANNEL | READ_MESSAGE_HISTORY
        assert everyone_deny & SEND_MESSAGES
        assert _ow(guild, "verify", verified) == (0, VIEW_CHANNEL)
        assert _ow(guild, "verify", staff) == (STAFF_OVERWRITE, 0)

        verify_id = int(guild.channel("verify")["id"])
        [message] = mock_discord_rest.posted[verify_id].values()
        [row] = message["components"]
        button, link_button, help_button = row["components"]
        assert button["custom_id"] == f"nexus:verify:{verified}"
        assert link_button["url"] == "http://localhost:3000/connect/discord"
        assert help_button["url"] == VOLUNTEER_GUIDE_URL
        assert link.verify_message_id is not None

    async def test_saves_every_id_and_tier(self, db, link, guild, scope, events):
        await _build(db, link, scope)
        roles = {
            (r.kind, r.nexus_id): r for r in db.query(DiscordManagedRole).filter_by(link_id=link.id)
        }
        coordinator = (
            db.query(TournamentRole)
            .filter_by(tournament_id=link.tournament_id, label="Volunteer Coordinator")
            .one()
        )
        assert roles[("role", coordinator.id)].tier == "staff"
        assert link.owner_role_id == int(guild.role("Tournament Owner")["id"])
        assert link.verified_role_id == int(guild.role("Verified")["id"])
        kinds = {c.key: c.kind for c in db.query(DiscordManagedChannel).filter_by(link_id=link.id)}
        buildings = {k for k in kinds if k.startswith("building:")}
        assert len(buildings) == 1
        assert {k: v for k, v in kinds.items() if k not in buildings} == {
            **{f"event:{e.id}": "event" for e in events.values()},
            f"general:{next(iter(buildings))}": "general",
            "other": "category",
            "information": "category",
            "volunteers": "category",
            "announcements": "channel",
            "useful-links": "channel",
            "general": "channel",
            "help": "channel",
            "random": "channel",
        }

    async def test_marks_the_whole_server_dirty(self, db, link, guild, scope):
        await _build(db, link, scope)
        assert db.query(DiscordSyncMark).filter_by(link_id=link.id, kind="full").count() == 1

    async def test_running_it_again_changes_nothing(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        assert (await _preview(link, scope)).empty
        assert (await _preview(link, scope, reset=True)).empty
        mock_discord_rest.writes.clear()
        await _build(db, link, scope)
        assert mock_discord_rest.writes == []


class TestPlaceGenerals:
    def _general(self, guild, category_name):
        category = guild.channel(category_name, GUILD_CATEGORY)
        [general] = [
            c
            for c in guild.channels.values()
            if c["parent_id"] == category["id"] and c["name"] == slug(category_name)
        ]
        return general

    async def test_each_building_gets_one_seen_by_its_events(self, db, link, guild, scope, events):
        await _build(db, link, scope)
        general = self._general(guild, "Rowland Hall")
        assert guild.overwrite(general, GUILD_ID) == (0, VIEW_CHANNEL)
        for name in ("Circuit Lab B", "Circuit Lab C"):
            assert guild.overwrite(general, int(guild.role(name)["id"])) == (VIEW_CHANNEL, 0)
        assert guild.overwrite(general, int(guild.role("Anatomy C")["id"])) is None
        staff = int(guild.role("Volunteer Coordinator")["id"])
        assert guild.overwrite(general, staff) == (STAFF_OVERWRITE, 0)
        assert "other-events" not in guild.children(guild.channel("Other Events", GUILD_CATEGORY))

    async def test_an_empty_building_gets_a_category_and_general(
        self, db, link, guild, scope, td_tournament, track_id
    ):
        steinhaus = TournamentBuilding(tournament_id=td_tournament.id, name="Steinhaus")
        db.add(steinhaus)
        db.flush()
        db.add(TournamentBuildingTrack(building_id=steinhaus.id, track_id=track_id))
        db.commit()
        await _build(db, link, scope)
        assert guild.children(guild.channel("Steinhaus", GUILD_CATEGORY)) == ["steinhaus"]

    async def test_adding_lobot_back_keeps_archived_last(self, db, link, guild, scope, events):
        await _build(db, link, scope)
        db.delete(events["Anatomy C"])
        db.commit()
        await _build(db, link, scope, reset=True)
        archived = guild.channel("Archived", GUILD_CATEGORY)
        db.delete(link)
        db.commit()
        relinked = DiscordGuildLink(
            tournament_id=link.tournament_id, track_id=link.track_id, guild_id=GUILD_ID
        )
        db.add(relinked)
        db.commit()

        await _build(db, relinked, scope)
        assert relinked.archived_category_id == int(archived["id"])
        assert guild.category_names()[-1] == "Archived"

    async def test_adding_lobot_back_adopts_each_general_in_its_category(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        before = {c["id"] for c in guild.channels.values() if c["name"] == "rowland-hall"}
        db.delete(link)
        db.commit()
        relinked = DiscordGuildLink(
            tournament_id=link.tournament_id, track_id=link.track_id, guild_id=GUILD_ID
        )
        db.add(relinked)
        db.commit()

        mock_discord_rest.writes.clear()
        await _build(db, relinked, scope)
        after = {c["id"] for c in guild.channels.values() if c["name"] == "rowland-hall"}
        assert after == before
        assert len(after) == 1
        # Its old roles and channels are already set up, so adopting them changes nothing.
        edits = ("edit_channel", "edit_role", "edit_message")
        assert [w for w in mock_discord_rest.writes if w[0] in edits] == []


class TestAdoption:
    async def test_adopts_exactly_one_match_by_name(self, db, link, guild, scope):
        volunteer = guild.add_role("Volunteer", 1 << 11)
        guild.add_role("Runner")
        guild.add_role("Runner")
        anatomy = guild.add_channel("anatomy-c")

        plan = await _preview(link, scope)
        groups = dict(plan.groups())
        assert "Role: Volunteer" in groups["Adopt"]
        assert "#anatomy-c" in groups["Adopt"]
        assert "Role: Runner" in groups["Create"]

        await _build(db, link, scope)
        assert int(guild.role("Volunteer")["id"]) == volunteer
        assert int(guild.role("Volunteer")["permissions"]) == 0
        assert len([r for r in guild.roles.values() if r["name"] == "Runner"]) == 3
        assert int(guild.channel("anatomy-c")["id"]) == anatomy
        assert (
            guild.channel("anatomy-c")["parent_id"]
            == guild.channel("Other Events", GUILD_CATEGORY)["id"]
        )

    async def test_adding_lobot_back_reuses_its_verify_message(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        verify_id = int(guild.channel("verify")["id"])
        [old] = mock_discord_rest.posted[verify_id]
        # Written by an older version of lobot, so it's brought up to date.
        mock_discord_rest.posted[verify_id][old]["content"] = "Click Verify."
        db.delete(link)
        db.commit()
        relinked = DiscordGuildLink(
            tournament_id=link.tournament_id, track_id=link.track_id, guild_id=GUILD_ID
        )
        db.add(relinked)
        db.commit()

        await _build(db, relinked, scope)
        assert list(mock_discord_rest.posted[verify_id]) == [old]
        assert relinked.verify_message_id == old
        message = mock_discord_rest.posted[verify_id][old]
        assert message["content"].startswith("**Welcome!**")
        [row] = message["components"]
        verified = int(guild.role("Verified")["id"])
        assert row["components"][0]["custom_id"] == f"nexus:verify:{verified}"

    async def test_a_changed_verify_message_is_edited_in_place(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        verify_id = int(guild.channel("verify")["id"])
        [message] = mock_discord_rest.posted[verify_id].values()
        message["components"][0]["components"][2]["label"] = "Guide"
        assert (await _preview(link, scope)).groups() == [("Create", ["#verify message"])]
        await _build(db, link, scope)
        assert list(mock_discord_rest.posted[verify_id].values()) == [message]
        assert message["components"][0]["components"][2]["label"] == "Help"


def _as_discord_returns(sent):
    """What Discord sends back for `sent`: an id on every component, and spoiler on
    containers."""
    if isinstance(sent, list):
        return [_as_discord_returns(item) for item in sent]
    if not isinstance(sent, dict):
        return sent
    shown = {k: _as_discord_returns(v) for k, v in sent.items() if k != "allowed_mentions"}
    if "type" in sent:
        shown["id"] = 1
    if sent.get("type") == 17:
        shown["spoiler"] = False
    return shown


def _guide_message():
    return guide_post()["message"]


def _box(message):
    return message["components"][0]


@pytest.mark.parametrize(
    ("change", "shows"),
    [
        (lambda m: None, True),
        (lambda m: _box(m)["components"][0].update(content="Old text."), False),
        (lambda m: _box(m)["components"][1]["components"][0].update(label="Ask"), False),
        (lambda m: _box(m)["components"][1]["components"][0].update(custom_id="x"), False),
        (lambda m: _box(m).update(accent_color=0), False),
        (lambda m: _box(m)["components"].pop(), False),
        (lambda m: _box(m)["components"].append({"type": 14, "id": 9}), False),
    ],
)
def test_a_message_shows_its_payload_whatever_discord_adds(change, shows):
    message = _as_discord_returns(_guide_message())
    change(message)
    assert _shows(message, _guide_message()) is shows


def test_the_verify_message_shows_its_payload_as_discord_returns_it():
    payload = verify_message(7)
    assert _shows(_as_discord_returns(payload), payload)
    assert not _shows(_as_discord_returns(verify_message(8)), payload)
    assert not _shows(None, payload)


def _snapshot(channel_ids: dict[str, int], specs: list[ChannelSpec]) -> Snapshot:
    layout = Layout(roles=(), categories=(), channels=tuple(specs))
    return Snapshot(
        link_id=1,
        guild_id=GUILD_ID,
        tournament_id=1,
        built=True,
        layout=layout,
        role_ids={},
        tiers={},
        channel_ids=channel_ids,
        verify_message_id=None,
        relayout=lambda _occupancy: layout,
    )


def test_merging_then_splitting_gives_each_event_its_channel_back():
    """Events 9 and 10: the lowest event id keeps the channel, compared as numbers, whichever
    channel the layout lists first."""
    merged = ChannelSpec("event:9,10", "circuit-lab-bc", "other", (9, 10))
    _, rekeys = match_event_channels(_snapshot({"event:9": 100, "event:10": 200}, [merged]))
    assert rekeys == [("event:9", "event:9,10")]

    split = [
        ChannelSpec("event:10", "circuit-lab-b", "other", (10,)),
        ChannelSpec("event:9", "circuit-lab-c", "other", (9,)),
    ]
    snapshot, rekeys = match_event_channels(_snapshot({"event:9,10": 100}, split))
    assert rekeys == [("event:9,10", "event:9")]
    assert snapshot.channel_ids == {"event:9": 100}


def test_the_above_lobot_warning_names_at_most_three_roles():
    assert above_bot_message(set()) is None
    tail = " lobot can't give or remove them."
    assert above_bot_message({"B", "A"}) == f"{MOVE_ABOVE_LOBOT} A and B." + tail
    assert above_bot_message({"C", "A", "B"}) == f"{MOVE_ABOVE_LOBOT} A, B, and C." + tail
    assert above_bot_message(set("EDCBA")) == f"{MOVE_ABOVE_LOBOT} A, B, C, and 2 more." + tail


class TestChecks:
    async def test_roles_above_the_bot_are_skipped_and_reported(self, db, link, guild, scope):
        above = guild.add_role("Volunteer", top=True)
        plan = await _preview(link, scope)
        assert f"{MOVE_ABOVE_LOBOT} Volunteer. lobot can't give or remove it." in plan.warnings
        assert not plan.blocked
        await _build(db, link, scope)
        assert [r["name"] for r in guild.roles.values()].count("Volunteer") == 1
        assert int(guild.role("Volunteer")["id"]) == above

    async def test_missing_administrator_blocks(self, db, link, guild, scope):
        guild.roles[guild.bot_role]["permissions"] = "0"
        plan = await _preview(link, scope)
        assert plan.blocked
        assert "Administrator" in plan.blockers[0]
        error = await _build(db, link, scope)
        assert "Administrator" in error
        assert link.last_build_status == "failed"
        assert link.built_at is None

    async def test_too_many_roles_blocks(self, db, link, guild, scope):
        for i in range(240):
            guild.add_role(f"Extra {i}")
        plan = await _preview(link, scope)
        assert plan.blocked
        assert "over Discord's limit of 250" in plan.blockers[0]

    async def test_only_one_build_at_a_time(self, db, link):
        assert claim_build(db, link.id)
        assert not claim_build(db, link.id)
        link.last_build_at = utcnow() - timedelta(minutes=1)
        db.commit()
        assert not claim_build(db, link.id)
        # An interrupted build stops refreshing last_build_at; after 2 minutes it is retaken.
        link.last_build_at = utcnow() - timedelta(minutes=3)
        db.commit()
        assert claim_build(db, link.id)

    async def test_a_build_waits_for_the_sync(self, db, link):
        assert claim_sync(db, link.id)
        assert not claim_build(db, link.id)
        # A sync that died stops refreshing sync_started_at; after 2 minutes a build goes ahead.
        link.sync_started_at = utcnow() - timedelta(minutes=3)
        db.commit()
        assert claim_build(db, link.id)
        assert not claim_sync(db, link.id)

    async def test_a_released_sync_lets_a_build_start(self, db, link):
        claim = claim_sync(db, link.id)
        assert claim is not None
        release_sync(db, claim)
        assert claim_build(db, link.id)

    async def test_a_build_waiting_on_discord_keeps_its_claim(
        self, db, link, guild, scope, mock_discord_rest, monkeypatch
    ):
        from app.core.discord import build as build_module

        monkeypatch.setattr(build_module, "HEARTBEAT_SECONDS", 0)
        # The test's one session can't take a heartbeat's write from another thread mid-action.
        beat = threading.Event()
        monkeypatch.setattr(build_module.Store, "heartbeat", lambda self, link_id: beat.set())
        real = mock_discord_rest.create_role

        async def rate_limited(guild_id, **fields):
            assert await asyncio.to_thread(beat.wait, 5), "no heartbeat came"
            return await real(guild_id, **fields)

        mock_discord_rest.create_role = rate_limited
        assert await _build(db, link, scope) is None

    async def test_a_failed_heartbeat_doesnt_stop_the_next(
        self, db, link, guild, scope, mock_discord_rest, monkeypatch
    ):
        from app.core.discord import build as build_module

        monkeypatch.setattr(build_module, "HEARTBEAT_SECONDS", 0)
        beats: list[int] = []
        beat = threading.Event()

        def flaky(self, link_id):
            beats.append(link_id)
            if len(beats) == 1:
                raise OSError("database went away")
            beat.set()

        monkeypatch.setattr(build_module.Store, "heartbeat", flaky)
        real = mock_discord_rest.create_role

        async def rate_limited(guild_id, **fields):
            assert await asyncio.to_thread(beat.wait, 5), "no heartbeat after the failed one"
            return await real(guild_id, **fields)

        mock_discord_rest.create_role = rate_limited
        assert await _build(db, link, scope) is None

    async def test_a_build_reading_a_rate_limited_server_keeps_its_claim(
        self, db, link, guild, scope, mock_discord_rest, monkeypatch
    ):
        from app.core.discord import build as build_module

        monkeypatch.setattr(build_module, "HEARTBEAT_SECONDS", 0)
        beat = threading.Event()
        monkeypatch.setattr(build_module.Store, "heartbeat", lambda self, link_id: beat.set())
        real = mock_discord_rest.channels

        async def rate_limited(guild_id):
            assert await asyncio.to_thread(beat.wait, 5), "no heartbeat came"
            return await real(guild_id)

        mock_discord_rest.channels = rate_limited
        assert await _build(db, link, scope) is None


async def test_a_build_finding_lobot_gone_marks_the_server_removed(
    db, link, guild, scope, mock_discord_rest
):
    from unittest.mock import Mock

    import discord

    from app.core.discord.links import NOT_IN_SERVER

    async def unknown_guild(guild_id):
        raise discord.NotFound(
            Mock(status=404, reason="Not Found"), {"message": "Unknown Guild", "code": 10004}
        )

    mock_discord_rest.guild = unknown_guild
    assert await _build(db, link, scope) == NOT_IN_SERVER
    assert link.bot_removed_at is not None
    assert link.last_build_status == "failed"


class TestResume:
    async def test_interrupted_build_resumes_without_duplicates(
        self, db, link, guild, scope, mock_discord_rest
    ):
        real = mock_discord_rest.create_channel
        calls = 0

        async def failing(guild_id, **fields):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise RuntimeError("redeployed")
            return await real(guild_id, **fields)

        mock_discord_rest.create_channel = failing
        error = await _build(db, link, scope)
        assert error == "redeployed"
        assert link.last_build_status == "failed"
        assert link.built_at is None
        roles_after_crash = len(guild.roles)

        mock_discord_rest.create_channel = real
        assert await _build(db, link, scope) is None
        assert len(guild.roles) == roles_after_crash
        placed = [(c["parent_id"], c["name"]) for c in guild.channels.values()]
        assert len(placed) == len(set(placed))
        assert (await _preview(link, scope)).empty

    async def test_a_build_interrupted_after_its_last_change_can_still_finish(
        self, db, link, guild, scope
    ):
        await _build(db, link, scope)
        link.built_at = None
        db.query(DiscordSyncMark).delete()
        db.commit()

        assert not (await _preview(link, scope)).empty
        assert await _build(db, link, scope) is None
        assert link.built_at is not None
        assert db.query(DiscordSyncMark).filter_by(link_id=link.id, kind="full").count() == 1


class TestFixedChannels:
    async def test_only_staff_post_in_information(self, db, link, guild, scope):
        await _build(db, link, scope)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        verified = int(guild.role("Verified")["id"])
        for name in ("Information", "announcements", "useful-links"):
            assert _ow(guild, name, GUILD_ID) == (0, POSTING)
            assert _ow(guild, name, staff) == (STAFF_OVERWRITE | POSTING, 0)
            assert _ow(guild, name, verified) is None

    async def test_volunteers_is_left_to_the_server_defaults(self, db, link, guild, scope):
        await _build(db, link, scope)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        verified = int(guild.role("Verified")["id"])
        volunteers = guild.channel("Volunteers", GUILD_CATEGORY)
        children = [
            c
            for c in guild.channels.values()
            if c["parent_id"] == volunteers["id"] and c["name"] != "help"
        ]
        for channel in (volunteers, *children):
            assert guild.overwrite(channel, GUILD_ID) is None
            assert guild.overwrite(channel, verified) is None
            assert guild.overwrite(channel, staff) == (STAFF_OVERWRITE, 0)

    async def test_lobots_categories_go_below_the_servers_own(self, db, link, guild, scope):
        text = guild.add_channel("Text Channels", GUILD_CATEGORY)
        guild.add_channel("general", parent_id=text)
        voice = guild.add_channel("Voice Channels", GUILD_CATEGORY)
        guild.add_channel("General", type=2, parent_id=voice)

        plan = await _preview(link, scope)
        assert "#general" in dict(plan.groups())["Adopt"]
        await _build(db, link, scope)
        assert guild.category_names() == [
            "Text Channels",
            "Voice Channels",
            "Information",
            "Volunteers",
            "Rowland Hall",
            "Other Events",
        ]
        assert guild.children(guild.channel("Text Channels", GUILD_CATEGORY)) == []
        assert guild.children(guild.channel("Volunteers", GUILD_CATEGORY)) == [
            "general",
            "help",
            "random",
        ]

    async def test_reset_puts_information_back(self, db, link, guild, scope, mock_discord_rest):
        await _build(db, link, scope)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        announcements = guild.channel("announcements")
        announcements["name"] = "news"
        await mock_discord_rest.delete_overwrite(int(announcements["id"]), GUILD_ID)

        plan = await _preview(link, scope, reset=True)
        assert dict(plan.groups())["Undo hand edits"] == [
            "#announcements: overwrites, renamed from #news"
        ]
        await _build(db, link, scope, reset=True)
        assert announcements["name"] == "announcements"
        assert guild.overwrite(announcements, GUILD_ID) == (0, POSTING)
        assert guild.overwrite(announcements, staff) == (STAFF_OVERWRITE | POSTING, 0)

    async def test_scoped_resets(self, db, link, guild, scope, mock_discord_rest):
        await _build(db, link, scope)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        links = guild.channel("useful-links")
        links["name"] = "links"
        target = Target("channel", int(links["id"]))
        await _build(db, link, scope, target=target)
        assert links["name"] == "useful-links"

        await mock_discord_rest.put_overwrite(
            int(links["id"]), staff, allow=STAFF_OVERWRITE, deny=0, type=ROLE_OVERWRITE
        )
        await _build(db, link, scope, target=Target("role", staff))
        assert guild.overwrite(links, staff) == (STAFF_OVERWRITE | POSTING, 0)


class TestHelpForum:
    def _posts(self, guild):
        return list(guild.threads.values())

    async def test_only_lobot_starts_posts_and_everyone_replies(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        forum = guild.channel("help", GUILD_FORUM)
        assert forum["parent_id"] == guild.channel("Volunteers", GUILD_CATEGORY)["id"]
        assert guild.overwrite(forum, GUILD_ID) == (SEND_MESSAGES_IN_THREADS, SEND_MESSAGES)
        tags = {t["name"]: t["moderated"] for t in forum["available_tags"]}
        assert tags == {"Non-urgent": True, "Semi-urgent": True, "Urgent": True, "Resolved": True}
        assert "Create Request" in forum["topic"]

        [post] = self._posts(guild)
        assert post["parent_id"] == forum["id"]
        assert post["flags"] & PINNED_THREAD
        assert post["rate_limit_per_user"] == GUIDE_SLOWMODE_SECONDS
        assert link.help_post_id == int(post["id"])
        assert (int(post["id"]), int(post["id"])) in mock_discord_rest.pins
        message = mock_discord_rest.posted[int(post["id"])][int(post["id"])]
        [box] = message["components"]
        assert box["accent_color"] == GUIDE_COLOR
        [_text, row] = box["components"]
        [button] = row["components"]
        assert (button["label"], button["custom_id"]) == ("Create Request", OPEN_BUTTON)
        assert "Please do not send messages in this post." in _text["content"]
        # Neither the guide post nor #verify is rewritten by the next sync.
        assert (await _preview(link, scope)).empty

    async def test_guidelines_are_filled_in_only_when_empty(self, db, link, guild, scope):
        await _build(db, link, scope)
        forum = guild.channel("help", GUILD_FORUM)
        forum["topic"] = ""
        await _build(db, link, scope)
        assert "Create Request" in forum["topic"]
        forum["topic"] = "Our own rules."
        assert (await _preview(link, scope)).empty

    async def test_a_deleted_pinned_post_comes_back(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        [post] = self._posts(guild)
        del guild.threads[int(post["id"])]
        del mock_discord_rest.posted[int(post["id"])]
        await _build(db, link, scope)
        [new] = self._posts(guild)
        assert new["flags"] & PINNED_THREAD
        assert link.help_post_id == int(new["id"])

    @pytest.mark.parametrize(
        "change", ["first message deleted", "text", "renamed", "someone else's message"]
    )
    async def test_a_guide_post_that_isnt_intact_is_replaced(
        self, db, link, guild, scope, mock_discord_rest, change
    ):
        await _build(db, link, scope)
        [old] = self._posts(guild)
        old_id = int(old["id"])
        messages = mock_discord_rest.posted[old_id]
        if change == "first message deleted":
            del messages[old_id]
        elif change == "text":
            messages[old_id] = {**messages[old_id], "components": []}
        elif change == "renamed":
            old["name"] = "Ask here"
        else:
            mock_discord_rest.add_message(old_id, 7001, content="Hi")

        await _build(db, link, scope)
        [new] = self._posts(guild)
        assert new["id"] != old["id"]
        assert new["flags"] & PINNED_THREAD
        assert link.help_post_id == int(new["id"])
        assert (await _preview(link, scope)).empty

    @pytest.mark.parametrize("stale", [False, True])
    async def test_an_unsaved_unpinned_guide_is_taken_back(
        self, db, link, guild, scope, mock_discord_rest, stale
    ):
        await _build(db, link, scope)
        [guide] = self._posts(guild)
        guide["flags"] = 0
        if stale:
            # Posted by an older version of lobot.
            mock_discord_rest.posted[int(guide["id"])][int(guide["id"])]["components"] = []
        link.help_post_id = None
        db.commit()
        await _build(db, link, scope)
        [post] = self._posts(guild)
        assert (post["id"] != guide["id"]) == stale
        assert post["flags"] & PINNED_THREAD
        assert link.help_post_id == int(post["id"])

    async def test_a_pinned_request_isnt_taken_for_the_guide(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        [guide] = self._posts(guild)
        del guild.threads[int(guide["id"])]
        forum = guild.channel("help", GUILD_FORUM)
        request = await mock_discord_rest.create_forum_post(
            int(forum["id"]), name="[Other] Need batteries", message={"content": "Two AA."}
        )
        guild.threads[int(request["id"])]["flags"] = PINNED_THREAD
        await _build(db, link, scope)
        [new] = [p for p in self._posts(guild) if p["id"] != request["id"]]
        assert new["name"] == guide["name"]
        assert link.help_post_id == int(new["id"])

    async def test_adding_lobot_back_keeps_its_pinned_post(self, db, link, guild, scope):
        await _build(db, link, scope)
        [post] = self._posts(guild)
        db.delete(link)
        db.commit()
        relinked = DiscordGuildLink(
            tournament_id=link.tournament_id, track_id=link.track_id, guild_id=GUILD_ID
        )
        db.add(relinked)
        db.commit()

        await _build(db, relinked, scope)
        assert self._posts(guild) == [post]
        assert relinked.help_post_id == int(post["id"])

    @pytest.mark.parametrize("deleted_by_hand", [False, True])
    async def test_a_refused_forum_leaves_the_rest_built_and_retries(
        self, db, link, guild, scope, mock_discord_rest, deleted_by_hand
    ):
        if deleted_by_hand:
            await _build(db, link, scope)
            await mock_discord_rest.delete_channel(int(guild.channel("help", GUILD_FORUM)["id"]))
        mock_discord_rest.refused_types.add(GUILD_FORUM)
        assert claim_build(db, link.id)
        error, outcome = await run_build(link.id, reset=False, target=None, session_scope=scope)
        db.refresh(link)
        assert error is None
        assert link.built_at is not None
        assert guild.children(guild.channel("Volunteers", GUILD_CATEGORY)) == [
            "general",
            "random",
        ]
        assert outcome is not None and outcome.help_refused
        assert "Discord wouldn't create the #help forum" in (sync_warning(set(), outcome) or "")
        retry = db.query(DiscordSyncMark).filter_by(link_id=link.id, kind="structure").one()
        assert retry.next_attempt_at > utcnow() + timedelta(minutes=50)
        # So Create Request says #help isn't set up, not to try again.
        live = db.query(DiscordManagedChannel).filter_by(link_id=link.id, key=HELP_KEY)
        assert live.filter_by(archived=False).count() == 0

    async def test_an_unpinned_post_that_archived_is_pinned_again(self, db, link, guild, scope):
        await _build(db, link, scope)
        [post] = self._posts(guild)
        post.update(flags=0, archived=True)
        await _build(db, link, scope)
        assert post["flags"] & PINNED_THREAD
        assert post["archived"] is False

    async def test_a_refused_pin_warns_and_doesnt_post_again(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        forum = guild.channel("help", GUILD_FORUM)
        [post] = self._posts(guild)
        del guild.threads[int(post["id"])]
        theirs = guild.next_id()
        guild.threads[theirs] = {
            "id": str(theirs),
            "name": "Read me first",
            "parent_id": forum["id"],
            "owner_id": "1",
            "flags": PINNED_THREAD,
            "archived": False,
        }

        writes = len(mock_discord_rest.writes)
        for _ in range(2):
            assert claim_build(db, link.id)
            error, outcome = await run_build(link.id, reset=False, target=None, session_scope=scope)
            assert error is None
            warning = sync_warning(set(), outcome) or ""
            assert warning == (
                "#help already has a pinned post, and Discord allows only one. Unpin it so lobot "
                "can pin its Create Request post."
            )
        # Posted once: an unpinned guide post is still intact, so it isn't replaced again.
        posts = [w for w in mock_discord_rest.writes[writes:] if w[0] == "create_forum_post"]
        assert len(posts) == 1
        [ours] = [t for t in self._posts(guild) if int(t["id"]) != theirs]
        db.refresh(link)
        assert link.help_post_id == int(ours["id"])

        guild.threads[theirs]["flags"] = 0
        await _build(db, link, scope)
        assert ours["flags"] & PINNED_THREAD

    async def test_another_refused_pin_doesnt_say_to_unpin(
        self, db, link, guild, scope, mock_discord_rest, monkeypatch
    ):
        await _build(db, link, scope)
        [post] = self._posts(guild)
        post.update(flags=0, rate_limit_per_user=0)
        edit = mock_discord_rest.edit_channel

        async def refuse_pins(channel_id, **fields):
            if "flags" in fields:
                raise discord.Forbidden(
                    Mock(status=403, reason="Forbidden"), {"code": 50013, "message": "No"}
                )
            return await edit(channel_id, **fields)

        monkeypatch.setattr(mock_discord_rest, "edit_channel", refuse_pins)
        assert claim_build(db, link.id)
        error, outcome = await run_build(link.id, reset=False, target=None, session_scope=scope)
        assert error is None
        warning = sync_warning(set(), outcome) or ""
        assert "wouldn't pin lobot's Create Request post" in warning
        assert "Unpin" not in warning
        assert self._posts(guild) == [post]
        assert post["rate_limit_per_user"] == GUIDE_SLOWMODE_SECONDS

    async def test_tags_that_dont_fit_are_skipped_with_a_warning(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        forum = guild.channel("help", GUILD_FORUM)
        kept = [t for t in forum["available_tags"] if t["name"] in ("Non-urgent", "Semi-urgent")]
        forum["available_tags"] = kept + [
            {"id": str(guild.next_id()), "name": f"Ours {n}"} for n in range(17)
        ]
        assert claim_build(db, link.id)
        error, outcome = await run_build(link.id, reset=False, target=None, session_scope=scope)
        assert error is None
        names = {t["name"] for t in forum["available_tags"]}
        assert len(names) == 20
        assert "Urgent" in names and "Resolved" not in names
        assert "no room for lobot's Resolved tags" in (sync_warning(set(), outcome) or "")


class TestStaffAccess:
    async def test_added_to_unmanaged_channels_and_denies_left_alone(self, db, link, guild, scope):
        await _build(db, link, scope)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        general = guild.add_channel("general")
        hidden = guild.add_channel(
            "td-only",
            overwrites=[{"id": str(staff), "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)}],
        )
        plan = await _preview(link, scope)
        assert "Add Volunteer Coordinator to #general" in dict(plan.groups())["Staff access"]
        await _build(db, link, scope)
        assert guild.overwrite(guild.channels[general], staff) == (STAFF_OVERWRITE, 0)
        assert guild.overwrite(guild.channels[hidden], staff) == (0, VIEW_CHANNEL)

    async def test_removed_overwrite_is_added_back(self, db, link, guild, scope, mock_discord_rest):
        await _build(db, link, scope)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        channel = guild.channel("anatomy-c")
        await mock_discord_rest.delete_overwrite(int(channel["id"]), staff)
        await _build(db, link, scope)
        assert guild.overwrite(channel, staff) == (STAFF_OVERWRITE, 0)

    async def test_reset_restores_allow_on_managed_channels_only(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        managed = guild.channel("anatomy-c")
        unmanaged = guild.add_channel(
            "td-only",
            overwrites=[{"id": str(staff), "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)}],
        )
        await mock_discord_rest.put_overwrite(
            int(managed["id"]), staff, allow=0, deny=VIEW_CHANNEL, type=ROLE_OVERWRITE
        )
        # Without /reset, an explicit deny is left alone even on a managed channel.
        await _build(db, link, scope)
        assert guild.overwrite(managed, staff) == (0, VIEW_CHANNEL)
        await _build(db, link, scope, reset=True)
        assert guild.overwrite(managed, staff) == (STAFF_OVERWRITE, 0)
        assert guild.overwrite(guild.channels[unmanaged], staff) == (0, VIEW_CHANNEL)

    async def test_role_that_stops_being_staff_loses_its_allows(self, db, link, guild, scope):
        await _build(db, link, scope)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        general = guild.add_channel("general")
        await _build(db, link, scope)
        assert guild.overwrite(guild.channels[general], staff) == (STAFF_OVERWRITE, 0)

        role = (
            db.query(TournamentRole)
            .filter_by(tournament_id=link.tournament_id, label="Volunteer Coordinator")
            .one()
        )
        role.permissions = [p for p in role.permissions if p != "manage_discord"]
        db.commit()
        # Sync never applies configuration; only /reset does.
        assert (await _preview(link, scope)).empty

        plan = await _preview(link, scope, reset=True)
        groups = dict(plan.groups())
        assert "Volunteer Coordinator: permissions" in groups["Undo hand edits"]
        assert "Remove Volunteer Coordinator from #general" in groups["Staff access"]
        await _build(db, link, scope, reset=True)
        assert int(guild.role("Volunteer Coordinator")["permissions"]) == 0
        assert guild.overwrite(guild.channels[general], staff) is None
        assert _ow(guild, "anatomy-c", staff) is None
        assert _ow(guild, "announcements", staff) is None
        row = (
            db.query(DiscordManagedRole)
            .filter_by(link_id=link.id, kind="role", nexus_id=role.id)
            .one()
        )
        assert row.tier is None


class TestReset:
    async def test_preview_lists_exactly_what_the_run_undoes(self, db, link, guild, scope):
        await _build(db, link, scope)
        coordinator = guild.role("Volunteer Coordinator")
        coordinator["name"] = "VC"
        coordinator["permissions"] = str(ADMINISTRATOR)
        coordinator["color"] = 0xFF0000
        circuit = guild.channel("circuit-lab-c")
        circuit["name"] = "circuits"
        circuit["topic"] = "Bring a multimeter"
        circuit["parent_id"] = guild.channel("Other Events", GUILD_CATEGORY)["id"]
        member_overwrite = {
            "id": "777",
            "type": MEMBER_OVERWRITE,
            "allow": str(VIEW_CHANNEL),
            "deny": "0",
        }
        circuit["permission_overwrites"].append(member_overwrite)
        guild.roles[GUILD_ID]["permissions"] = str(VIEW_CHANNEL | CHANGE_NICKNAME)

        plan = await _preview(link, scope, reset=True)
        assert sorted(dict(plan.groups())["Undo hand edits"]) == sorted(
            [
                "Volunteer Coordinator: renamed from VC, permissions",
                "#circuit-lab-c: renamed from #circuits, moved from Other Events",
                "@everyone: View Channels, Change Nickname",
            ]
        )
        await _build(db, link, scope, reset=True)
        assert coordinator["name"] == "Volunteer Coordinator"
        assert int(coordinator["permissions"]) == STAFF_PERMISSIONS
        assert coordinator["color"] == 0xFF0000
        assert circuit["name"] == "circuit-lab-c"
        assert circuit["topic"] == "Bring a multimeter"
        assert circuit["parent_id"] == guild.channel("Rowland Hall", GUILD_CATEGORY)["id"]
        assert member_overwrite in circuit["permission_overwrites"]
        assert not int(guild.roles[GUILD_ID]["permissions"]) & (VIEW_CHANNEL | CHANGE_NICKNAME)
        assert (await _preview(link, scope, reset=True)).empty

    async def test_restores_managed_overwrites_and_keeps_unmanaged_roles(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        channel = guild.channel("anatomy-c")
        mods = guild.add_role("Mods")
        await mock_discord_rest.put_overwrite(
            int(channel["id"]), mods, allow=VIEW_CHANNEL, deny=0, type=0
        )
        await mock_discord_rest.put_overwrite(
            int(channel["id"]), GUILD_ID, allow=VIEW_CHANNEL, deny=0, type=0
        )
        plan = await _preview(link, scope, reset=True)
        assert "#anatomy-c: overwrites" in dict(plan.groups())["Undo hand edits"]
        await _build(db, link, scope, reset=True)
        assert guild.overwrite(channel, GUILD_ID) == (0, VIEW_CHANNEL)
        assert guild.overwrite(channel, mods) == (VIEW_CHANNEL, 0)

    async def test_merging_divisions_keeps_one_channel_and_archives_the_other(
        self, db, link, guild, scope
    ):
        await _build(db, link, scope)
        circuit_b = guild.channel("circuit-lab-b")
        category = EventCategory(name="Lab")
        db.add(category)
        db.flush()
        catalog = Event(name="Circuit Lab", category_id=category.id)
        db.add(catalog)
        db.flush()
        for event in db.query(TournamentEvent).filter_by(name="Circuit Lab"):
            event.event_id = catalog.id
        link.merge_divisions = True
        db.commit()

        plan = await _preview(link, scope, reset=True)
        groups = dict(plan.groups())
        assert (
            "#circuit-lab-bc: overwrites, renamed from #circuit-lab-b" in groups["Undo hand edits"]
        )
        assert groups["Create"] == ["Category: Archived"]
        assert groups["Archive"] == ["#circuit-lab-c"]
        await _build(db, link, scope, reset=True)
        archived = guild.channel("Archived", GUILD_CATEGORY)
        assert circuit_b["name"] == "circuit-lab-bc"
        assert guild.children(archived) == ["circuit-lab-c"]
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        assert guild.children(rowland) == ["rowland-hall", "circuit-lab-bc"]
        staff = int(guild.role("Volunteer Coordinator")["id"])
        assert guild.overwrite(archived, staff) == (STAFF_OVERWRITE, 0)
        assert (await _preview(link, scope, reset=True)).empty

    async def test_a_merged_channel_takes_the_catalog_name_over_overrides(
        self, db, link, guild, scope
    ):
        await _build(db, link, scope)
        category = EventCategory(name="Lab")
        db.add(category)
        db.flush()
        catalog = Event(name="Circuit Lab", category_id=category.id)
        db.add(catalog)
        db.flush()
        for event in db.query(TournamentEvent).filter_by(name="Circuit Lab"):
            event.event_id = catalog.id
            event.name = f"Circuit Lab ({'Novice' if event.division == 'B' else 'Varsity'})"
        link.merge_divisions = True
        db.commit()

        await _build(db, link, scope, reset=True)
        assert guild.channel("circuit-lab-bc")


class TestScopedReset:
    async def test_role_reset_changes_only_that_role(self, db, link, guild, scope):
        await _build(db, link, scope)
        coordinator = guild.role("Volunteer Coordinator")
        tester = guild.role("Test Coordinator")
        coordinator["permissions"] = "0"
        tester["permissions"] = "0"
        target = Target("role", int(coordinator["id"]))
        plan = await _preview(link, scope, target=target)
        assert dict(plan.groups())["Undo hand edits"] == ["Volunteer Coordinator: permissions"]
        await _build(db, link, scope, target=target)
        assert int(coordinator["permissions"]) == STAFF_PERMISSIONS
        assert int(tester["permissions"]) == 0

    async def test_channel_reset_changes_only_that_channel(self, db, link, guild, scope):
        await _build(db, link, scope)
        anatomy = guild.channel("anatomy-c")
        circuit = guild.channel("circuit-lab-c")
        anatomy["name"] = "anatomy"
        circuit["name"] = "circuits"
        await _build(db, link, scope, target=Target("channel", int(anatomy["id"])))
        assert anatomy["name"] == "anatomy-c"
        assert circuit["name"] == "circuits"

    async def test_help_forum_reset_restores_its_overwrites(self, db, link, guild, scope):
        await _build(db, link, scope)
        forum = guild.channel("help", GUILD_FORUM)
        overwrites = sorted(forum["permission_overwrites"], key=lambda o: o["id"])
        forum["permission_overwrites"] = []
        await _build(db, link, scope, target=Target("channel", int(forum["id"])))
        assert sorted(forum["permission_overwrites"], key=lambda o: o["id"]) == overwrites

    async def test_category_reset_covers_its_channels(self, db, link, guild, scope):
        await _build(db, link, scope)
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        rowland["name"] = "Rowland"
        guild.channel("circuit-lab-c")["name"] = "circuits"
        guild.channel("anatomy-c")["name"] = "anatomy"
        await _build(db, link, scope, target=Target("channel", int(rowland["id"])))
        assert rowland["name"] == "Rowland Hall"
        assert guild.children(rowland) == ["rowland-hall", "circuit-lab-b", "circuit-lab-c"]
        assert guild.channel("anatomy")

    async def test_unmanaged_target_is_refused(self, db, link, guild, scope):
        await _build(db, link, scope)
        general = guild.add_channel("general")
        mods = guild.add_role("Mods")
        for target in (Target("channel", general), Target("role", mods)):
            plan = await _preview(link, scope, target=target)
            assert plan.blockers == ["lobot doesn't manage this."]


class TestRecreatedRoles:
    async def test_recreated_event_role_gets_its_channel_back(self, db, link, guild, scope):
        await _build(db, link, scope)
        role = guild.role("Anatomy C")
        del guild.roles[int(role["id"])]
        channel = guild.channel("anatomy-c")
        channel["permission_overwrites"] = [
            o for o in channel["permission_overwrites"] if o["id"] != role["id"]
        ]
        plan = await _preview(link, scope)
        assert sorted(dict(plan.groups())["Create"]) == [
            "Anatomy C on #anatomy-c",
            "Role: Anatomy C",
        ]
        await _build(db, link, scope)
        new_role = int(guild.role("Anatomy C")["id"])
        assert guild.overwrite(channel, new_role) == (VIEW_CHANNEL, 0)
        assert (await _preview(link, scope)).empty

    async def test_existing_overwrites_are_left_for_reset(
        self, db, link, guild, scope, mock_discord_rest
    ):
        await _build(db, link, scope)
        role = int(guild.role("Anatomy C")["id"])
        channel = guild.channel("anatomy-c")
        await mock_discord_rest.put_overwrite(
            int(channel["id"]), role, allow=0, deny=VIEW_CHANNEL, type=0
        )
        assert (await _preview(link, scope)).empty
        assert (
            "#anatomy-c: overwrites"
            in dict((await _preview(link, scope, reset=True)).groups())["Undo hand edits"]
        )

    async def test_reorder_survives_tied_positions(self, db, link, guild, scope):
        await _build(db, link, scope)
        guild.add_role("Mods")
        # Discord can report equal positions right after a run of creates.
        for role in guild.roles.values():
            if role["name"] not in ("NEXUS", "@everyone"):
                role["position"] = 1
        guild.role("Verified")["position"] = 2
        plan = await _preview(link, scope, reset=True)
        assert "Role order" in dict(plan.groups())["Undo hand edits"]
        await _build(db, link, scope, reset=True)
        order = guild.roles_top_down()
        assert order[:3] == ["NEXUS", "Tournament Owner", "Tournament Director"]
        assert order[-3:] == ["Verified", "Mods", "@everyone"]


class TestTiedPositions:
    """A new server can report every role at position 1; Discord then ranks by id."""

    @pytest.fixture
    def tied(self, guild):
        guild.tied_positions = True
        for role_id, role in guild.roles.items():
            role["position"] = 0 if role_id == GUILD_ID else 1
        return guild

    async def test_first_build_works_without_false_warnings(self, db, link, tied, scope):
        plan = await _preview(link, scope)
        assert plan.warnings == []
        assert await _build(db, link, scope) is None
        assert link.built_at is not None
        ranked = [r.name for r in ranked_roles(parse_roles(await _guild_roles(tied)), GUILD_ID)]
        assert ranked[:3] == ["NEXUS", "Tournament Owner", "Tournament Director"]
        assert ranked[-1] == "Verified"
        assert (await _preview(link, scope, reset=True)).empty

    def _swap_runner_and_volunteer(self, db, link) -> None:
        roles = {
            r.label: r for r in db.query(TournamentRole).filter_by(tournament_id=link.tournament_id)
        }
        roles["Runner"].rank, roles["Volunteer"].rank = (
            roles["Volunteer"].rank,
            roles["Runner"].rank,
        )
        db.commit()

    def _names(self, guild) -> list[str]:
        return [guild.roles[i]["name"] for i in guild.ranked_ids()]

    async def test_a_reset_reorders_roles_that_share_a_position(self, db, link, tied, scope):
        await _build(db, link, scope)
        self._swap_runner_and_volunteer(db, link)
        plan = await _preview(link, scope, reset=True)
        assert "Role order" in dict(plan.groups())["Undo hand edits"]
        assert plan.warnings == []
        assert await _build(db, link, scope, reset=True) is None
        names = self._names(tied)
        assert names.index("Volunteer") < names.index("Runner")
        assert len({int(r["position"]) for r in tied.roles.values()}) == len(tied.roles)

    async def test_a_role_tied_above_lobot_keeps_its_place(self, db, link, tied, scope):
        # Older than lobot's role, so it ranks above it at the same position.
        tied.roles[1] = {
            "id": "1",
            "name": "Admin",
            "permissions": "0",
            "position": 1,
            "managed": False,
        }
        await _build(db, link, scope)
        self._swap_runner_and_volunteer(db, link)
        assert (await _preview(link, scope, reset=True)).warnings == []
        assert await _build(db, link, scope, reset=True) is None
        names = self._names(tied)
        assert names[:3] == ["Admin", "NEXUS", "Tournament Owner"]
        assert names.index("Volunteer") < names.index("Runner")

    async def test_discord_refuses_to_rerank_a_role_above_lobot(self, tied, mock_discord_rest):
        tied.roles[1] = {
            "id": "1",
            "name": "Admin",
            "permissions": "0",
            "position": 1,
            "managed": False,
        }
        with pytest.raises(RuntimeError, match="Missing Permissions"):
            await mock_discord_rest.move_roles(
                GUILD_ID, [{"id": str(tied.bot_role), "position": 2}]
            )


async def test_admin_roles_are_created_hoisted(db, link, guild, scope):
    db.add(
        TournamentRole(
            tournament_id=link.tournament_id,
            label="Co-Director",
            rank=15,
            permissions=["manage_tournament"],
        )
    )
    db.commit()
    await _build(db, link, scope)
    hoisted = {r["name"] for r in guild.roles.values() if r.get("hoist")}
    assert hoisted == {"Tournament Director", "Co-Director"}

    # Only at creation: an admin unhoisting it is never undone, even by /reset.
    guild.role("Tournament Director")["hoist"] = False
    await _build(db, link, scope, reset=True)
    assert guild.role("Tournament Director")["hoist"] is False


def _add_events(db, link, names: list[str]) -> None:
    for name in names:
        event = TournamentEvent(tournament_id=link.tournament_id, name=name, division="C")
        db.add(event)
        db.flush()
        db.add(TournamentEventTrack(tournament_event_id=event.id, track_id=link.track_id))
    db.commit()


class TestCategoryCapacity:
    """Discord refuses a category's 51st channel; the fake does too."""

    @pytest.mark.parametrize("reset", [False, True])
    async def test_events_added_after_a_build_fill_the_room_left(
        self, db, link, guild, scope, reset
    ):
        await _build(db, link, scope)
        # Sorted ahead of anatomy-c, which already has a place in Other Events.
        _add_events(db, link, [f"Aaa {i:02d}" for i in range(50)])
        assert await _build(db, link, scope, reset=reset) is None
        other = guild.children(guild.channel("Other Events", GUILD_CATEGORY))
        assert len(other) == 50
        assert "anatomy-c" in other
        assert guild.children(guild.channel("Other Events (2)", GUILD_CATEGORY)) == ["aaa-49-c"]
        # Nothing left to move; /setup leaves ordering to /reset.
        later = (await _preview(link, scope, reset=True)).groups()
        assert {label for _, labels in later for label in labels} <= {"Role order", "Channel order"}

    async def test_an_adopted_categorys_channels_count(self, db, link, guild, scope):
        other = guild.add_channel("Other Events", GUILD_CATEGORY)
        for i in range(50):
            guild.add_channel(f"chat-{i}", parent_id=other)
        assert await _build(db, link, scope) is None
        assert link.last_build_status == "succeeded"
        assert guild.children(guild.channel("Other Events (2)", GUILD_CATEGORY)) == ["anatomy-c"]

    async def test_reset_moves_a_channel_past_a_full_category(self, db, link, guild, scope, events):
        await _build(db, link, scope)
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        for i in range(47):
            guild.add_channel(f"chat-{i}", parent_id=int(rowland["id"]))
        building = events["Circuit Lab B"].track_details[0].building
        room = TournamentRoom(building=building, name="103")
        db.add(room)
        events["Anatomy C"].track_details[0].rooms = [room]
        db.commit()

        assert await _build(db, link, scope, reset=True) is None
        assert len(guild.children(rowland)) == 50
        assert guild.children(guild.channel("Rowland Hall (2)", GUILD_CATEGORY)) == ["anatomy-c"]

    async def test_a_full_archive_overflows(self, db, link, guild, scope, events):
        await _build(db, link, scope)
        archived = guild.add_channel("Archived", GUILD_CATEGORY)
        for i in range(50):
            guild.add_channel(f"old-{i}", parent_id=archived)
        link.archived_category_id = archived
        db.delete(events["Anatomy C"])
        db.commit()

        assert await _build(db, link, scope, reset=True) is None
        assert guild.category_names()[-2:] == ["Archived", "Archived (2)"]
        assert guild.children(guild.channel("Archived (2)", GUILD_CATEGORY)) == ["anatomy-c"]
        assert db.query(DiscordManagedChannel).filter_by(key="archived:2", archived=False).count()
        assert (await _preview(link, scope, reset=True)).empty
