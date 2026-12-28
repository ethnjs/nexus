"""The sync: marks claimed by the drain and reconciled against the in-memory Discord server, after
a real build of the shared test server (tests/core/conftest.py)."""

import asyncio
import threading
from datetime import timedelta
from unittest.mock import Mock

import discord
import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import func, select

from app.core.discord import events as gateway_events
from app.core.discord.build import (
    MOVE_ABOVE_LOBOT,
    claim_build,
    claim_sync,
    refresh_sync,
    release_sync,
    run_build,
)
from app.core.discord.drain import Syncer, claim_marks
from app.core.discord.marks import mark_full, mark_member, mark_structure
from app.core.discord.sweep import mark_all_full
from app.core.user_emails import new_user
from app.models.discord import (
    DiscordGuildLink,
    DiscordGuildMember,
    DiscordManagedChannel,
    DiscordManagedRole,
    DiscordSyncMark,
)
from app.models.models import (
    Event,
    EventCategory,
    OAuthIdentity,
    OAuthProvider,
    TournamentBuilding,
    TournamentBuildingTrack,
    TournamentEvent,
    TournamentEventTrack,
    TournamentRole,
    TournamentRoom,
    TournamentTrack,
    TournamentTrackAssignment,
    User,
    utcnow,
)
from app.services.discord.permissions import POSTING, STAFF_OVERWRITE, VIEW_CHANNEL
from app.services.discord.rest import GUILD_CATEGORY, ROLE_OVERWRITE, DiscordWaitTooLong
from tests.conftest import grant_role
from tests.core.conftest import GUILD_ID

TD_DISCORD = 6000


def _user(db, email: str, discord_id: int | None = None) -> User:
    user = new_user(email=email, first_name="Pat", last_name=email.split("@")[0], status="active")
    db.add(user)
    db.flush()
    if discord_id is not None:
        db.add(
            OAuthIdentity(
                user_id=user.id,
                provider=OAuthProvider.discord,
                provider_account_id=str(discord_id),
            )
        )
    db.commit()
    return user


def _role(db, tournament_id: int, label: str) -> TournamentRole:
    return db.query(TournamentRole).filter_by(tournament_id=tournament_id, label=label).one()


def _staff_event(db, tournament, user, label: str, track_id: int, event: TournamentEvent):
    membership = grant_role(db, tournament, user, label, track_id=track_id)
    db.add(
        TournamentTrackAssignment(
            membership_id=membership.id,
            role_id=_role(db, tournament.id, label).id,
            tournament_track_id=track_id,
            tournament_event_id=event.id,
        )
    )
    db.commit()
    return membership


@pytest.fixture
async def built(db, link, guild, scope, td_user):
    """The test server built, with the TD's Discord account linked and in the server."""
    db.add(
        OAuthIdentity(
            user_id=td_user.id, provider=OAuthProvider.discord, provider_account_id=str(TD_DISCORD)
        )
    )
    db.commit()
    guild.join(TD_DISCORD)
    assert claim_build(db, link.id)
    error, _ = await run_build(link.id, reset=False, target=None, session_scope=scope)
    assert error is None
    db.refresh(link)
    await _sync(scope)
    return link


async def _sync(scope):
    await Syncer(scope).run_pending()


def _marks(db, link_id: int | None = None) -> list[tuple[str, int | None]]:
    query = db.query(DiscordSyncMark)
    if link_id is not None:
        query = query.filter_by(link_id=link_id)
    return sorted((m.kind, m.discord_user_id) for m in query)


class TestMembers:
    async def test_the_owner_gets_tournament_owner_and_their_roles(self, built, guild):
        assert guild.member_role_names(TD_DISCORD) == {
            "Tournament Owner",
            "Tournament Director",
            "Verified",
        }

    async def test_event_staff_get_their_event_role(
        self, db, built, guild, scope, td_tournament, track_id, events
    ):
        volunteer = _user(db, "vol@test.com", 6001)
        mods = guild.add_role("Mods")
        guild.join(6001, mods)
        _staff_event(db, td_tournament, volunteer, "Runner", track_id, events["Anatomy C"])
        mark_member(db, built.id, 6001)
        db.commit()
        await _sync(scope)
        assert guild.member_role_names(6001) == {"Verified", "Runner", "Anatomy C", "Mods"}
        assert _marks(db) == []

    async def test_a_tournament_wide_role_counts(self, db, built, guild, scope, td_tournament):
        coordinator = _user(db, "vc@test.com", 6002)
        guild.join(6002)
        grant_role(db, td_tournament, coordinator, "Volunteer Coordinator")
        mark_member(db, built.id, 6002)
        db.commit()
        await _sync(scope)
        assert guild.member_role_names(6002) == {"Verified", "Volunteer Coordinator"}

    async def test_a_pending_member_counts_only_once_they_accept(
        self, db, built, guild, scope, td_tournament
    ):
        invited = _user(db, "invited@test.com", 6009)
        guild.join(6009, nick="Own name")
        membership = grant_role(db, td_tournament, invited, "Volunteer Coordinator")
        membership.accepted_at = None
        mark_member(db, built.id, 6009)
        db.commit()
        await _sync(scope)
        assert (guild.member_role_names(6009), guild.nicks[6009]) == (set(), "Own name")

    async def test_rows_on_other_tracks_dont_count(self, db, built, guild, scope, td_tournament):
        writer = _user(db, "writer@test.com", 6003)
        guild.join(6003)
        other = TournamentTrack(tournament_id=td_tournament.id, name="Test Writing")
        db.add(other)
        db.commit()
        grant_role(db, td_tournament, writer, "Test Writer", track_id=other.id)
        mark_member(db, built.id, 6003)
        db.commit()
        await _sync(scope)
        assert guild.member_role_names(6003) == set()

    async def test_ineligible_members_are_stripped_not_kicked(
        self, db, built, guild, scope, mock_discord_rest
    ):
        _user(db, "nobody@test.com", 6004)
        mods = guild.add_role("Mods")
        guild.join(6004, mods, int(guild.role("Verified")["id"]), int(guild.role("Runner")["id"]))
        guild.join(6005, int(guild.role("Verified")["id"]))
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        assert guild.member_role_names(6004) == {"Mods"}
        assert guild.member_role_names(6005) == set()
        assert 6004 in guild.members and 6005 in guild.members

    async def test_deactivated_users_lose_their_roles(self, db, built, guild, scope, td_user):
        td_user.status = "deactivated"
        mark_member(db, built.id, TD_DISCORD)
        db.commit()
        await _sync(scope)
        assert guild.member_role_names(TD_DISCORD) == set()

    async def test_bots_are_never_touched(self, db, built, guild, scope, mock_discord_rest):
        guild.join(6006, int(guild.role("Verified")["id"]), bot=True)
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        assert guild.member_role_names(6006) == {"Verified"}

    async def test_members_not_in_the_server_are_skipped(self, db, built, scope):
        _user(db, "away@test.com", 6007)
        mark_member(db, built.id, 6007)
        db.commit()
        await _sync(scope)
        assert _marks(db) == []

    async def test_a_role_above_the_bot_is_skipped_and_reported(
        self, db, built, guild, scope, td_tournament
    ):
        volunteer = _user(db, "vol@test.com", 6008)
        guild.join(6008)
        grant_role(db, td_tournament, volunteer, "Runner", track_id=built.track_id)
        top = max(int(r["position"]) for r in guild.roles.values())
        guild.role("Runner")["position"] = top + 1
        mark_member(db, built.id, 6008)
        db.commit()
        await _sync(scope)
        assert guild.member_role_names(6008) == {"Verified"}
        db.refresh(built)
        # The rest synced, so it's a warning, not a failure.
        assert built.last_sync_error is None
        assert built.last_sync_warning == (
            f"{MOVE_ABOVE_LOBOT} Runner. lobot can't give or remove it."
        )
        assert _marks(db) == []

        # Moved back below the bot, the next full sync assigns it and clears the warning.
        guild.role("Runner")["position"] = 1
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert "Runner" in guild.member_role_names(6008)
        assert built.last_sync_warning is None

    async def test_a_managed_role_above_the_bot_is_reported_with_nothing_to_change(
        self, db, built, guild, scope, mock_discord_rest
    ):
        top = max(int(r["position"]) for r in guild.roles.values())
        guild.role("Runner")["position"] = top + 1
        mark_structure(db, built.id)
        db.commit()
        mock_discord_rest.writes.clear()
        await _sync(scope)
        db.refresh(built)
        assert built.last_sync_warning == (
            f"{MOVE_ABOVE_LOBOT} Runner. lobot can't give or remove it."
        )
        assert mock_discord_rest.writes == []

        guild.role("Runner")["position"] = 1
        mark_structure(db, built.id)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert built.last_sync_warning is None

    async def test_a_member_sync_keeps_the_full_list_of_roles_above_the_bot(
        self, db, built, guild, scope, td_tournament
    ):
        volunteer = _user(db, "vol@test.com", 6009)
        guild.join(6009)
        grant_role(db, td_tournament, volunteer, "Runner", track_id=built.track_id)
        top = max(int(r["position"]) for r in guild.roles.values())
        guild.role("Runner")["position"] = top + 1
        guild.role("Volunteer Coordinator")["position"] = top + 2
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        full = (
            f"{MOVE_ABOVE_LOBOT} Runner and Volunteer Coordinator. lobot can't give or remove them."
        )
        assert built.last_sync_warning == full

        mark_member(db, built.id, 6009)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert built.last_sync_warning == full

    async def test_a_full_sync_with_nothing_out_of_place_writes_nothing(
        self, db, built, scope, mock_discord_rest
    ):
        mock_discord_rest.writes.clear()
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        assert [kind for kind, _ in mock_discord_rest.writes] == ["list_members"]

    async def test_a_full_sync_reads_assignments_in_one_query(
        self, db, built, guild, scope, td_tournament
    ):
        for n in range(5):
            user = _user(db, f"v{n}@test.com", 6100 + n)
            guild.join(6100 + n)
            grant_role(db, td_tournament, user, "Runner", track_id=built.track_id)
        statements = []
        bind = db.get_bind()

        def count(conn, cursor, statement, *args):
            if "tournament_track_assignments" in statement and "oauth" not in statement:
                statements.append(statement)

        sa_event.listen(bind, "before_cursor_execute", count)
        try:
            mark_full(db, built.id)
            db.commit()
            statements.clear()
            await _sync(scope)
        finally:
            sa_event.remove(bind, "before_cursor_execute", count)
        assert {guild.member_role_names(6100 + n) == {"Verified", "Runner"} for n in range(5)} == {
            True
        }
        member_queries = [s for s in statements if "tournament_memberships" in s]
        assert len(member_queries) == 1


class TestNicknames:
    async def test_eligible_members_get_their_nexus_name(self, built, guild):
        assert guild.nicks[TD_DISCORD] == "TD U."

    async def test_the_sweep_puts_back_a_hand_edited_nickname(self, db, built, guild, scope):
        guild.nicks[TD_DISCORD] = "Boss"
        mark_all_full(db)
        await _sync(scope)
        assert guild.nicks[TD_DISCORD] == "TD U."

    async def test_ineligible_and_unlinked_members_keep_theirs(self, db, built, guild, scope):
        _user(db, "nobody@test.com", 6004)
        guild.join(6004, nick="Nobody")
        guild.join(6005, nick="Stranger")
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        assert (guild.nicks[6004], guild.nicks[6005]) == ("Nobody", "Stranger")

    async def test_a_user_without_a_first_name_keeps_theirs(self, db, built, guild, scope, td_user):
        td_user.first_name = None
        guild.nicks[TD_DISCORD] = "Boss"
        mark_member(db, built.id, TD_DISCORD)
        db.commit()
        await _sync(scope)
        assert guild.nicks[TD_DISCORD] == "Boss"

    async def test_a_refused_nickname_doesnt_fail_the_sync(
        self, db, built, guild, scope, td_tournament
    ):
        volunteer = _user(db, "vol@test.com", 6009)
        guild.join(6009)
        grant_role(db, td_tournament, volunteer, "Runner", track_id=built.track_id)
        guild.refused_nicks.add("TD U.")
        guild.nicks[TD_DISCORD] = "Boss"
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert guild.nicks[TD_DISCORD] == "Boss"
        assert guild.nicks[6009] == "Pat V."
        assert built.last_sync_error is None
        assert _marks(db) == []

    async def test_the_server_owner_is_skipped(self, db, built, guild, scope):
        guild.owner_id = TD_DISCORD
        guild.nicks[TD_DISCORD] = "Owner"
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert guild.nicks[TD_DISCORD] == "Owner"
        assert built.last_sync_error is None

    async def test_members_with_a_role_above_the_bot_are_skipped(
        self, db, built, guild, scope, td_tournament
    ):
        volunteer = _user(db, "vol@test.com", 6008)
        founders = guild.add_role("Founders", top=True)
        guild.join(6008, founders, nick="Founder")
        grant_role(db, td_tournament, volunteer, "Runner", track_id=built.track_id)
        mark_member(db, built.id, 6008)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert guild.nicks[6008] == "Founder"
        assert guild.member_role_names(6008) == {"Founders", "Verified", "Runner"}
        assert built.last_sync_error is None


class TestStructure:
    async def test_relinking_below_the_old_roles_creates_no_duplicates(
        self, db, built, guild, scope, td_tournament, track_id, mock_discord_rest
    ):
        # Unlinked and added back: the new link knows none of the old roles, and lobot's new
        # role lands below all of them.
        db.query(DiscordGuildLink).filter_by(id=built.id).delete()
        relinked = DiscordGuildLink(
            tournament_id=td_tournament.id, track_id=track_id, guild_id=GUILD_ID
        )
        db.add(relinked)
        db.commit()
        for role_id, role in guild.roles.items():
            if role_id not in (GUILD_ID, guild.bot_role):
                role["position"] = int(role["position"]) + 1
        guild.roles[guild.bot_role]["position"] = 1
        mock_discord_rest.writes.clear()

        assert claim_build(db, relinked.id)
        await run_build(relinked.id, reset=False, target=None, session_scope=scope)
        await _sync(scope)
        assert [r["name"] for r in guild.roles.values()].count("Runner") == 1
        assert not any(kind == "create_role" for kind, _ in mock_discord_rest.writes)
        db.refresh(relinked)
        assert relinked.last_sync_warning == (
            f"{MOVE_ABOVE_LOBOT} Anatomy C, Arbitrations, Awards, and 14 more. "
            "lobot can't give or remove them."
        )

        # Once lobot is moved above them, the sync adopts the old roles.
        guild.roles[guild.bot_role]["position"] = 1000
        mark_structure(db, relinked.id)
        db.commit()
        await _sync(scope)
        db.refresh(relinked)
        assert relinked.last_sync_warning is None
        assert [r["name"] for r in guild.roles.values()].count("Runner") == 1

    async def _full(self, db, link, scope):
        mark_full(db, link.id)
        db.commit()
        await _sync(scope)
        db.refresh(link)

    async def test_a_deleted_managed_role_comes_back_to_its_holders(
        self, db, built, guild, scope, mock_discord_rest, td_tournament
    ):
        volunteer = _user(db, "vol@test.com", 6010)
        guild.join(6010)
        grant_role(db, td_tournament, volunteer, "Runner", track_id=built.track_id)
        await self._full(db, built, scope)
        old = int(guild.role("Runner")["id"])
        await mock_discord_rest.delete_role(GUILD_ID, old)
        gateway_events.role_deleted(db, GUILD_ID, old)
        assert _marks(db) == [("full", None)]
        await _sync(scope)
        assert int(guild.role("Runner")["id"]) != old
        assert "Runner" in guild.member_role_names(6010)

    async def test_a_renamed_managed_role_is_renamed_back(self, db, built, guild, scope):
        guild.role("Runner")["name"] = "Runners!"
        await self._full(db, built, scope)
        assert guild.role("Runner")

    async def test_a_deleted_nexus_role_deletes_its_discord_role(
        self, db, built, guild, scope, td_tournament
    ):
        runner = _role(db, td_tournament.id, "Runner")
        discord_id = int(guild.role("Runner")["id"])
        db.delete(runner)
        mark_structure(db, built.id)
        db.commit()
        await _sync(scope)
        assert discord_id not in guild.roles
        assert db.query(DiscordManagedRole).filter_by(discord_role_id=discord_id).count() == 0

    async def test_a_new_event_gets_a_role_and_a_channel(
        self, db, built, guild, scope, td_tournament, track_id, events
    ):
        building = events["Circuit Lab B"].track_details[0].building
        boom = TournamentEvent(tournament_id=td_tournament.id, name="Boomilever", division="C")
        db.add(boom)
        db.flush()
        db.add(
            TournamentEventTrack(
                tournament_event_id=boom.id,
                track_id=track_id,
                rooms=[TournamentRoom(building=building, name="103")],
            )
        )
        mark_structure(db, built.id)
        db.commit()
        await _sync(scope)
        role = int(guild.role("Boomilever C")["id"])
        channel = guild.channel("boomilever-c")
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        assert channel["parent_id"] == rowland["id"]
        assert guild.overwrite(channel, role) == (VIEW_CHANNEL, 0)
        assert guild.overwrite(channel, GUILD_ID) == (0, VIEW_CHANNEL)

    async def test_a_new_event_overflows_a_full_category(
        self, db, built, guild, scope, td_tournament, track_id, events
    ):
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        for i in range(48):
            guild.add_channel(f"chat-{i}", parent_id=int(rowland["id"]))
        building = events["Circuit Lab B"].track_details[0].building
        boom = TournamentEvent(tournament_id=td_tournament.id, name="Boomilever", division="C")
        db.add(boom)
        db.flush()
        db.add(
            TournamentEventTrack(
                tournament_event_id=boom.id,
                track_id=track_id,
                rooms=[TournamentRoom(building=building, name="103")],
            )
        )
        mark_structure(db, built.id)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert built.last_sync_error is None
        overflow = guild.channel("Rowland Hall (2)", GUILD_CATEGORY)
        assert guild.children(overflow) == ["boomilever-c"]

    async def test_a_full_archive_overflows(self, db, built, guild, scope, events):
        archived = guild.add_channel("Archived", GUILD_CATEGORY)
        for i in range(50):
            guild.add_channel(f"old-{i}", parent_id=archived)
        built.archived_category_id = archived
        db.delete(events["Anatomy C"])
        mark_structure(db, built.id)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert built.last_sync_error is None
        overflow = guild.channel("Archived (2)", GUILD_CATEGORY)
        assert guild.children(overflow) == ["anatomy-c"]

    async def test_a_deleted_event_archives_its_channel(self, db, built, guild, scope, events):
        anatomy = events["Anatomy C"]
        channel = guild.channel("anatomy-c")
        db.delete(anatomy)
        mark_structure(db, built.id)
        db.commit()
        await _sync(scope)
        archived = guild.channel("Archived", GUILD_CATEGORY)
        assert channel["parent_id"] == archived["id"]
        assert guild.overwrite(archived, int(guild.role("Volunteer Coordinator")["id"])) == (
            STAFF_OVERWRITE,
            0,
        )
        assert [r["name"] for r in guild.roles.values() if r["name"] == "Anatomy C"] == []
        row = db.query(DiscordManagedChannel).filter_by(link_id=built.id, key=f"event:{anatomy.id}")
        assert row.one().archived is True
        # Unmanaged now: deleting it again recreates nothing.
        del guild.channels[int(channel["id"])]
        await self._full(db, built, scope)
        assert not [c for c in guild.channels.values() if c["name"] == "anatomy-c"]

    async def test_a_deleted_managed_channel_is_recreated(self, db, built, guild, scope, events):
        old = guild.channel("circuit-lab-b")
        del guild.channels[int(old["id"])]
        gateway_events.channel_deleted(db, GUILD_ID, int(old["id"]))
        assert _marks(db) == [("structure", None)]
        await _sync(scope)
        new = guild.channel("circuit-lab-b")
        assert new["parent_id"] == guild.channel("Rowland Hall", GUILD_CATEGORY)["id"]
        role = int(guild.role("Circuit Lab B")["id"])
        assert guild.overwrite(new, role) == (VIEW_CHANNEL, 0)

    async def test_a_deleted_category_comes_back_with_its_channels(self, db, built, guild, scope):
        category = guild.channel("Rowland Hall", GUILD_CATEGORY)
        del guild.channels[int(category["id"])]
        for channel in guild.channels.values():
            if channel["parent_id"] == category["id"]:
                channel["parent_id"] = None
        await self._full(db, built, scope)
        new = guild.channel("Rowland Hall", GUILD_CATEGORY)
        assert sorted(guild.children(new)) == ["circuit-lab-b", "circuit-lab-c", "rowland-hall"]

    async def test_a_deleted_fixed_channel_comes_back_read_only(self, db, built, guild, scope):
        old = guild.channel("announcements")
        del guild.channels[int(old["id"])]
        await self._full(db, built, scope)
        new = guild.channel("announcements")
        assert new["parent_id"] == guild.channel("Information", GUILD_CATEGORY)["id"]
        staff = int(guild.role("Volunteer Coordinator")["id"])
        assert guild.overwrite(new, GUILD_ID) == (0, POSTING)
        assert guild.overwrite(new, staff) == (STAFF_OVERWRITE | POSTING, 0)

    async def test_a_deleted_fixed_category_comes_back_with_its_channels(
        self, db, built, guild, scope
    ):
        category = guild.channel("Volunteers", GUILD_CATEGORY)
        del guild.channels[int(category["id"])]
        for channel in guild.channels.values():
            if channel["parent_id"] == category["id"]:
                channel["parent_id"] = None
        await self._full(db, built, scope)
        new = guild.channel("Volunteers", GUILD_CATEGORY)
        assert sorted(guild.children(new)) == ["general", "help", "random"]

    async def test_a_staff_overwrite_comes_back_with_posting_in_information(
        self, db, built, guild, scope, mock_discord_rest
    ):
        staff = int(guild.role("Volunteer Coordinator")["id"])
        links = guild.channel("useful-links")
        await mock_discord_rest.delete_overwrite(int(links["id"]), staff)
        await self._full(db, built, scope)
        assert guild.overwrite(links, staff) == (STAFF_OVERWRITE | POSTING, 0)

    async def test_verify_and_its_message_come_back(
        self, db, built, guild, scope, mock_discord_rest
    ):
        verify = guild.channel("verify")
        del guild.channels[int(verify["id"])]
        await self._full(db, built, scope)
        new = guild.channel("verify")
        assert new["id"] != verify["id"]
        assert int(new["id"]) in mock_discord_rest.posted
        assert built.verify_channel_id == int(new["id"])

    async def test_staff_overwrites_on_admin_channels(
        self, db, built, guild, scope, mock_discord_rest
    ):
        vc = int(guild.role("Volunteer Coordinator")["id"])
        channel_id = guild.add_channel("off-topic")
        gateway_events.channel_created(db, GUILD_ID)
        await _sync(scope)
        assert guild.overwrite(guild.channels[channel_id], vc) == (STAFF_OVERWRITE, 0)

        # An explicit deny hides it from staff, and stays.
        await mock_discord_rest.put_overwrite(
            channel_id, vc, allow=0, deny=VIEW_CHANNEL, type=ROLE_OVERWRITE
        )
        await self._full(db, built, scope)
        assert guild.overwrite(guild.channels[channel_id], vc) == (0, VIEW_CHANNEL)

        # Removing the role from the list entirely counts as no choice; the allow comes back.
        await mock_discord_rest.delete_overwrite(channel_id, vc)
        gateway_events.role_overwrites_removed(db, GUILD_ID, {vc})
        await _sync(scope)
        assert guild.overwrite(guild.channels[channel_id], vc) == (STAFF_OVERWRITE, 0)

    async def test_names_come_back_and_configuration_waits_for_reset(self, db, built, guild, scope):
        guild.role("Runner")["permissions"] = str(VIEW_CHANNEL)
        channel = guild.channel("circuit-lab-b")
        channel["name"] = "circuits"
        everyone = next(o for o in channel["permission_overwrites"] if int(o["id"]) == GUILD_ID)
        everyone["deny"] = "0"
        await self._full(db, built, scope)
        assert guild.role("Runner")["permissions"] == str(VIEW_CHANNEL)
        assert channel["name"] == "circuit-lab-b"
        assert guild.overwrite(channel, GUILD_ID) == (0, 0)

    async def test_a_role_set_up_as_the_sync_would_create_it_is_adopted(
        self, db, built, guild, scope, mock_discord_rest, td_tournament
    ):
        volunteer = _user(db, "vol@test.com", 6011)
        guild.join(6011)
        grant_role(db, td_tournament, volunteer, "Runner", track_id=built.track_id)
        old = guild.role("Runner")
        await mock_discord_rest.delete_role(GUILD_ID, int(old["id"]))
        # As a create that timed out after Discord made the role leaves it.
        orphan = guild.add_role("Runner", int(old["permissions"]))
        mock_discord_rest.writes.clear()
        await self._full(db, built, scope)
        assert int(guild.role("Runner")["id"]) == orphan
        assert "Runner" in guild.member_role_names(6011)
        assert "create_role" not in [kind for kind, _ in mock_discord_rest.writes]
        assert db.query(DiscordManagedRole).filter_by(discord_role_id=orphan).count() == 1

    async def test_a_role_with_other_permissions_isnt_adopted(
        self, db, built, guild, scope, mock_discord_rest
    ):
        old = guild.role("Runner")
        await mock_discord_rest.delete_role(GUILD_ID, int(old["id"]))
        admins = guild.add_role("Runner", int(old["permissions"]) | VIEW_CHANNEL)
        await self._full(db, built, scope)
        runners = [r for r in guild.roles.values() if r["name"] == "Runner"]
        assert len(runners) == 2
        assert guild.roles[admins]["permissions"] == str(int(old["permissions"]) | VIEW_CHANNEL)
        assert db.query(DiscordManagedRole).filter_by(discord_role_id=admins).count() == 0

    async def test_a_channel_set_up_as_the_sync_would_create_it_is_adopted(
        self, db, built, guild, scope, mock_discord_rest
    ):
        old = guild.channel("circuit-lab-b")
        del guild.channels[int(old["id"])]
        orphan = guild.add_channel(
            "circuit-lab-b",
            parent_id=int(old["parent_id"]),
            overwrites=[dict(o) for o in old["permission_overwrites"]],
        )
        mock_discord_rest.writes.clear()
        await self._full(db, built, scope)
        assert int(guild.channel("circuit-lab-b")["id"]) == orphan
        assert "create_channel" not in [kind for kind, _ in mock_discord_rest.writes]
        assert db.query(DiscordManagedChannel).filter_by(discord_channel_id=orphan).count() == 1

    async def test_a_channel_set_up_differently_isnt_adopted(self, db, built, guild, scope):
        old = guild.channel("circuit-lab-b")
        del guild.channels[int(old["id"])]
        admins = guild.add_channel("circuit-lab-b")
        await self._full(db, built, scope)
        names = [c["name"] for c in guild.channels.values()]
        assert names.count("circuit-lab-b") == 2
        assert guild.channels[admins]["parent_id"] is None
        assert db.query(DiscordManagedChannel).filter_by(discord_channel_id=admins).count() == 0

    async def test_an_adopted_category_takes_back_its_channels(
        self, db, built, guild, scope, mock_discord_rest
    ):
        old = guild.channel("Rowland Hall", GUILD_CATEGORY)
        del guild.channels[int(old["id"])]
        for channel in guild.channels.values():
            if channel["parent_id"] == old["id"]:
                channel["parent_id"] = None
        orphan = guild.add_channel(
            "Rowland Hall",
            GUILD_CATEGORY,
            overwrites=[dict(o) for o in old["permission_overwrites"]],
        )
        mock_discord_rest.writes.clear()
        await self._full(db, built, scope)
        assert int(guild.channel("Rowland Hall", GUILD_CATEGORY)["id"]) == orphan
        assert sorted(guild.children(guild.channels[orphan])) == [
            "circuit-lab-b",
            "circuit-lab-c",
            "rowland-hall",
        ]
        assert "create_channel" not in [kind for kind, _ in mock_discord_rest.writes]


class TestLayout:
    """The sync keeps channels in their categories and in order, as NEXUS lays them out."""

    async def _structure(self, db, link, scope):
        mark_structure(db, link.id)
        db.commit()
        await _sync(scope)

    async def test_a_moved_channel_goes_back_to_its_category(self, db, built, guild, scope):
        channel = guild.channel("circuit-lab-b")
        channel["parent_id"] = guild.channel("Other Events", GUILD_CATEGORY)["id"]
        await self._structure(db, built, scope)
        assert channel["parent_id"] == guild.channel("Rowland Hall", GUILD_CATEGORY)["id"]

    async def test_reordered_channels_are_put_back_in_order(self, db, built, guild, scope):
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        guild.channel("circuit-lab-b")["position"], guild.channel("circuit-lab-c")["position"] = (
            guild.channel("circuit-lab-c")["position"],
            guild.channel("circuit-lab-b")["position"],
        )
        assert guild.children(rowland) == ["rowland-hall", "circuit-lab-c", "circuit-lab-b"]
        await self._structure(db, built, scope)
        assert guild.children(rowland) == ["rowland-hall", "circuit-lab-b", "circuit-lab-c"]

    async def _merge(self, db, built, scope, events, merge=True):
        if events["Circuit Lab B"].event_id is None:
            category = EventCategory(name="Lab")
            db.add(category)
            db.flush()
            catalog = Event(name="Circuit Lab", category_id=category.id)
            db.add(catalog)
            db.flush()
            for name in ("Circuit Lab B", "Circuit Lab C"):
                events[name].event_id = catalog.id
        built.merge_divisions = merge
        await self._structure(db, built, scope)

    async def test_turning_merge_on_merges_at_the_next_sync(self, db, built, guild, scope, events):
        circuit_b = guild.channel("circuit-lab-b")
        await self._merge(db, built, scope, events)
        assert circuit_b["name"] == "circuit-lab-bc"
        assert guild.children(guild.channel("Archived", GUILD_CATEGORY)) == ["circuit-lab-c"]

    async def test_archived_lists_the_newest_at_the_bottom(self, db, built, guild, scope, events):
        db.delete(events["Anatomy C"])
        await self._structure(db, built, scope)
        # A channel keeps its position when it changes category, so this one ties anatomy-c's
        # in Archived and, with the lower id, would sort first.
        guild.channel("circuit-lab-c")["position"] = 0
        await self._merge(db, built, scope, events)
        archived = guild.channel("Archived", GUILD_CATEGORY)
        assert guild.children(archived) == ["anatomy-c", "circuit-lab-c"]

    async def test_an_archived_channel_is_left_to_staff(self, db, built, guild, scope, events):
        circuit_c = guild.channel("circuit-lab-c")
        await self._merge(db, built, scope, events)
        assert guild.overwrite(circuit_c, int(guild.role("Circuit Lab C")["id"])) is None
        assert guild.overwrite(circuit_c, GUILD_ID) == (0, VIEW_CHANNEL)
        staff = int(guild.role("Volunteer Coordinator")["id"])
        assert guild.overwrite(circuit_c, staff) == (STAFF_OVERWRITE, 0)

    async def test_splitting_gives_each_division_its_channel_back(
        self, db, built, guild, scope, events
    ):
        circuit_b = guild.channel("circuit-lab-b")
        await self._merge(db, built, scope, events)
        await self._merge(db, built, scope, events, merge=False)
        assert circuit_b["name"] == "circuit-lab-b"
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        assert guild.children(rowland) == ["rowland-hall", "circuit-lab-b", "circuit-lab-c"]

    async def test_a_deleted_buildings_category_is_deleted(self, db, built, guild, scope, events):
        db.delete(events["Circuit Lab B"].track_details[0].building)
        await self._structure(db, built, scope)
        assert "Rowland Hall" not in guild.category_names()
        assert guild.children(guild.channel("Archived", GUILD_CATEGORY)) == ["rowland-hall"]
        assert guild.children(guild.channel("Events", GUILD_CATEGORY)) == [
            "anatomy-c",
            "circuit-lab-b",
            "circuit-lab-c",
        ]

    async def test_a_category_holding_an_admin_channel_is_kept_unmanaged(
        self, db, built, guild, scope, events
    ):
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        guild.add_channel("judges", parent_id=int(rowland["id"]))
        db.delete(events["Circuit Lab B"].track_details[0].building)
        await self._structure(db, built, scope)
        assert guild.children(rowland) == ["judges"]
        managed = {c.discord_channel_id for c in built.managed_channels if not c.archived}
        assert int(rowland["id"]) not in managed

    async def test_a_new_event_in_a_building_sees_its_general(
        self, db, built, guild, scope, td_tournament, track_id, events
    ):
        building = events["Circuit Lab B"].track_details[0].building
        event = TournamentEvent(tournament_id=td_tournament.id, name="Optics", division="C")
        db.add(event)
        db.flush()
        db.add(
            TournamentEventTrack(
                tournament_event_id=event.id,
                track_id=track_id,
                rooms=[TournamentRoom(building=building, name="104")],
            )
        )
        await self._structure(db, built, scope)
        general = self._general(guild)
        assert guild.overwrite(general, int(guild.role("Optics C")["id"])) == (VIEW_CHANNEL, 0)

    async def test_an_event_moved_out_loses_its_general(self, db, built, guild, scope, events):
        events["Circuit Lab B"].track_details[0].rooms = []
        await self._structure(db, built, scope)
        general = self._general(guild)
        assert guild.overwrite(general, int(guild.role("Circuit Lab B")["id"])) is None
        assert guild.overwrite(general, int(guild.role("Circuit Lab C")["id"])) == (VIEW_CHANNEL, 0)
        circuit_b = guild.channel("circuit-lab-b")
        assert circuit_b["parent_id"] == guild.channel("Other Events", GUILD_CATEGORY)["id"]

    async def test_a_new_building_gets_its_category_and_general(
        self, db, built, guild, scope, td_tournament, track_id
    ):
        steinhaus = TournamentBuilding(tournament_id=td_tournament.id, name="Steinhaus")
        db.add(steinhaus)
        db.flush()
        db.add(TournamentBuildingTrack(building_id=steinhaus.id, track_id=track_id))
        await self._structure(db, built, scope)
        assert guild.children(guild.channel("Steinhaus", GUILD_CATEGORY)) == ["steinhaus"]

    async def test_a_buildings_short_name_names_its_category_and_channel(
        self, db, built, guild, scope, events
    ):
        category = guild.channel("Rowland Hall", GUILD_CATEGORY)
        channel = guild.channel("rowland-hall")
        events["Circuit Lab B"].track_details[0].building.short_name = "RH"
        await self._structure(db, built, scope)
        assert (category["name"], channel["name"]) == ("RH", "rh")
        assert guild.children(category) == ["rh", "circuit-lab-b", "circuit-lab-c"]

    async def test_grouping_by_format(self, db, built, guild, scope, events):
        events["Anatomy C"].format = "test"
        events["Circuit Lab B"].format = "build"
        built.category_grouping = "format"
        await self._structure(db, built, scope)
        assert guild.children(guild.channel("Build Events", GUILD_CATEGORY)) == [
            "build-events",
            "circuit-lab-b",
        ]
        assert guild.children(guild.channel("Hybrid Events", GUILD_CATEGORY)) == ["hybrid-events"]
        assert guild.children(guild.channel("Test Events", GUILD_CATEGORY)) == [
            "test-events",
            "anatomy-c",
        ]
        assert guild.children(guild.channel("Other Events", GUILD_CATEGORY)) == ["circuit-lab-c"]
        assert "Rowland Hall" not in guild.category_names()

    async def test_grouping_by_event_category(self, db, built, guild, scope, events):
        lab = EventCategory(name="Lab")
        db.add_all([lab, EventCategory(name="Earth & Space Science")])
        db.flush()
        catalog = Event(name="Circuit Lab", category_id=lab.id)
        db.add(catalog)
        db.flush()
        events["Circuit Lab B"].event_id = catalog.id
        events["Circuit Lab C"].event_id = catalog.id
        built.category_grouping = "category"
        await self._structure(db, built, scope)
        assert guild.children(guild.channel("Lab", GUILD_CATEGORY)) == [
            "lab",
            "circuit-lab-b",
            "circuit-lab-c",
        ]
        earth = guild.channel("Earth & Space Science", GUILD_CATEGORY)
        assert guild.children(earth) == ["earth-space-science"]
        assert guild.children(guild.channel("Other Events", GUILD_CATEGORY)) == ["anatomy-c"]

    async def test_a_held_rename_waits_for_a_later_sync(
        self, db, built, guild, scope, events, mock_discord_rest
    ):
        circuit_b = guild.channel("circuit-lab-b")
        mock_discord_rest.rename_waits[int(circuit_b["id"])] = 500.0
        await self._merge(db, built, scope, events)
        assert circuit_b["name"] == "circuit-lab-b"
        assert guild.children(guild.channel("Archived", GUILD_CATEGORY)) == ["circuit-lab-c"]
        db.refresh(built)
        assert built.last_sync_error is None
        assert "finish renaming channels in about 9 minutes" in built.last_sync_warning
        [mark] = db.query(DiscordSyncMark).filter_by(link_id=built.id).all()
        now = db.scalar(select(func.clock_timestamp()))
        assert mark.kind == "structure"
        assert timedelta(minutes=7) < mark.next_attempt_at - now <= timedelta(seconds=500)

        mock_discord_rest.rename_waits.clear()
        mark.next_attempt_at = now
        db.commit()
        await _sync(scope)
        assert circuit_b["name"] == "circuit-lab-bc"
        db.refresh(built)
        assert built.last_sync_warning is None
        assert _marks(db, built.id) == []

    def _general(self, guild):
        rowland = guild.channel("Rowland Hall", GUILD_CATEGORY)
        [general] = [
            c
            for c in guild.channels.values()
            if c["parent_id"] == rowland["id"] and c["name"] == "rowland-hall"
        ]
        return general


class TestMergedChannels:
    @pytest.fixture
    async def merged(self, db, link, guild, scope, td_tournament, events):
        category = EventCategory(name="Lab")
        db.add(category)
        db.flush()
        catalog = Event(name="Circuit Lab", category_id=category.id)
        db.add(catalog)
        db.flush()
        for name in ("Circuit Lab B", "Circuit Lab C"):
            events[name].event_id = catalog.id
        link.merge_divisions = True
        db.commit()
        assert claim_build(db, link.id)
        error, _ = await run_build(link.id, reset=False, target=None, session_scope=scope)
        assert error is None
        await _sync(scope)
        return catalog

    async def test_a_new_division_joins_the_merged_channel(
        self, db, link, guild, scope, td_tournament, track_id, events, merged
    ):
        channel = guild.channel("circuit-lab-bc")
        building = events["Circuit Lab B"].track_details[0].building
        a = TournamentEvent(
            tournament_id=td_tournament.id, name="Circuit Lab", division="A", event_id=merged.id
        )
        db.add(a)
        db.flush()
        db.add(
            TournamentEventTrack(
                tournament_event_id=a.id,
                track_id=track_id,
                rooms=[TournamentRoom(building=building, name="103")],
            )
        )
        mark_structure(db, link.id)
        db.commit()
        await _sync(scope)
        assert channel["name"] == "circuit-lab-abc"
        assert guild.overwrite(channel, int(guild.role("Circuit Lab A")["id"])) == (VIEW_CHANNEL, 0)
        ids = sorted([a.id, events["Circuit Lab B"].id, events["Circuit Lab C"].id])
        keys = {c.key for c in db.query(DiscordManagedChannel).filter_by(archived=False)}
        assert f"event:{','.join(map(str, ids))}" in keys
        assert len([c for c in guild.channels.values() if c["name"].startswith("circuit-lab")]) == 1

    async def test_one_event_leaving_keeps_the_channel(
        self, db, link, guild, scope, events, merged
    ):
        channel = guild.channel("circuit-lab-bc")
        db.delete(events["Circuit Lab B"])
        mark_structure(db, link.id)
        db.commit()
        await _sync(scope)
        assert channel["parent_id"] == guild.channel("Rowland Hall", GUILD_CATEGORY)["id"]
        keys = {c.key for c in db.query(DiscordManagedChannel).filter_by(archived=False)}
        assert f"event:{events['Circuit Lab C'].id}" in keys


class TestDrain:
    async def test_duplicate_marks_merge(self, db, built):
        mark_member(db, built.id, 1)
        mark_member(db, built.id, 1)
        mark_structure(db, built.id)
        mark_structure(db, built.id)
        db.commit()
        assert _marks(db) == [("member", 1), ("structure", None)]

    async def test_a_mark_rewritten_during_a_reconcile_survives_it(self, db, built):
        mark_member(db, built.id, 1)
        db.commit()
        claimed_at, by_link = claim_marks(db)
        mark_member(db, built.id, 1)
        db.commit()
        from app.core.discord.drain import _settle

        _settle(db, [m.id for m in by_link[built.id]], claimed_at)
        db.commit()
        assert _marks(db) == [("member", 1)]

    async def test_a_failed_sync_leaves_a_mark_rewritten_during_it_due(self, db, built):
        from app.core.discord.drain import _fail

        mark_member(db, built.id, 1)
        db.query(DiscordSyncMark).update({"attempts": 5})
        db.commit()
        claimed_at, by_link = claim_marks(db)
        mark_member(db, built.id, 1)
        db.commit()
        _fail(db, built.id, by_link[built.id], claimed_at, RuntimeError("Discord is down"))
        db.commit()
        [mark] = db.query(DiscordSyncMark).all()
        assert mark.attempts == 0
        assert mark.next_attempt_at <= utcnow()

    async def test_a_full_sync_keeps_marks_it_may_not_have_seen(self, db, built, scope):
        mark_full(db, built.id)
        before = utcnow() - timedelta(seconds=1)
        retrying = DiscordSyncMark(
            link_id=built.id,
            kind="member",
            discord_user_id=2,
            created_at=before,
            next_attempt_at=utcnow() + timedelta(minutes=5),
        )
        db.add(retrying)
        db.commit()
        claimed_at, by_link = claim_marks(db)
        # Written before the claim, committed after it.
        late = DiscordSyncMark(
            link_id=built.id,
            kind="member",
            discord_user_id=1,
            created_at=before,
            next_attempt_at=before,
        )
        db.add(late)
        db.commit()
        await Syncer(scope).sync_link(built.id, by_link[built.id], claimed_at)
        db.expire_all()
        assert _marks(db) == [("member", 1)]

    async def test_skipped_links_drop_their_marks_without_calling_discord(
        self, db, built, scope, td_tournament, mock_discord_rest
    ):
        td_tournament.is_archived = True
        mark_full(db, built.id)
        db.commit()
        mock_discord_rest.writes.clear()
        await _sync(scope)
        assert _marks(db) == []
        assert mock_discord_rest.writes == []

    async def test_a_running_build_holds_marks_back(self, db, built, scope):
        built.last_build_status = "running"
        built.last_build_at = utcnow()
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        [mark] = db.query(DiscordSyncMark).all()
        assert mark.next_attempt_at > utcnow()
        assert mark.attempts == 0

    async def test_a_build_cant_start_while_the_sync_changes_the_server(
        self, db, built, guild, scope, mock_discord_rest, monkeypatch
    ):
        claims: list[bool] = []
        create_role = mock_discord_rest.create_role

        async def create_while_a_build_tries_to_start(*args, **kwargs):
            claims.append(claim_build(db, built.id) is not None)
            return await create_role(*args, **kwargs)

        monkeypatch.setattr(mock_discord_rest, "create_role", create_while_a_build_tries_to_start)
        await mock_discord_rest.delete_role(GUILD_ID, int(guild.role("Verified")["id"]))
        mark_structure(db, built.id)
        db.commit()
        await _sync(scope)
        assert claims == [False]
        db.refresh(built)
        assert built.sync_started_at is None
        assert claim_build(db, built.id)

    async def test_a_build_that_started_first_holds_the_structure_sync_back(
        self, db, built, scope, monkeypatch
    ):
        from app.core.discord import drain

        # The build claims the link after the sync's first look found it idle.
        monkeypatch.setattr(drain, "_link_state", lambda db, link_id: "sync")
        assert claim_build(db, built.id)
        mark_structure(db, built.id)
        db.commit()
        await _sync(scope)
        [mark] = db.query(DiscordSyncMark).all()
        assert mark.next_attempt_at > utcnow()
        assert mark.attempts == 0
        db.refresh(built)
        assert built.sync_started_at is None

    async def test_a_structure_sync_reading_a_rate_limited_server_keeps_its_claim(
        self, db, built, scope, mock_discord_rest, monkeypatch
    ):
        from app.core.discord import build as build_module

        monkeypatch.setattr(build_module, "HEARTBEAT_SECONDS", 0)
        # The test's one session can't take a heartbeat's write from another thread mid-read.
        beat = threading.Event()
        monkeypatch.setattr(build_module, "refresh_sync", lambda db, claim: beat.set())
        real = mock_discord_rest.channels

        async def rate_limited(guild_id):
            assert await asyncio.to_thread(beat.wait, 5), "no heartbeat came"
            return await real(guild_id)

        monkeypatch.setattr(mock_discord_rest, "channels", rate_limited)
        mark_structure(db, built.id)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert built.last_sync_error is None
        assert _marks(db) == []

    async def test_a_server_lobot_left_unseen_stops_syncing(
        self, db, built, scope, mock_discord_rest, monkeypatch
    ):
        async def unknown_guild(guild_id):
            raise discord.NotFound(
                Mock(status=404, reason="Not Found"), {"message": "Unknown Guild", "code": 10004}
            )

        monkeypatch.setattr(mock_discord_rest, "guild", unknown_guild)
        mark_full(db, built.id)
        mark_member(db, built.id, TD_DISCORD)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert built.bot_removed_at is not None
        assert built.last_sync_error is None
        assert _marks(db) == []

    async def test_failures_back_off_and_are_reported(
        self, db, built, scope, mock_discord_rest, monkeypatch
    ):
        async def broken(guild_id, user_id):
            raise RuntimeError("Discord is down")

        working = mock_discord_rest.member
        monkeypatch.setattr(mock_discord_rest, "member", broken)
        mark_member(db, built.id, TD_DISCORD)
        db.commit()
        await _sync(scope)
        [mark] = db.query(DiscordSyncMark).all()
        assert mark.attempts == 1
        assert mark.next_attempt_at > utcnow() + timedelta(seconds=3)
        db.refresh(built)
        assert built.last_sync_error == "Discord is down"

        # A later success clears the error.
        monkeypatch.setattr(mock_discord_rest, "member", working)
        mark.next_attempt_at = utcnow()
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert built.last_sync_error is None
        assert _marks(db) == []

    async def test_a_member_sync_clears_the_error_once_nothing_is_retrying(
        self, db, built, scope, mock_discord_rest, monkeypatch
    ):
        async def broken(guild_id, user_id):
            raise RuntimeError("Discord is down")

        working = mock_discord_rest.member
        monkeypatch.setattr(mock_discord_rest, "member", broken)
        mark_member(db, built.id, TD_DISCORD)
        mark_member(db, built.id, 7002)
        db.commit()
        await _sync(scope)
        monkeypatch.setattr(mock_discord_rest, "member", working)

        # One retry succeeds while the other is still backing off: the error stays.
        first, second = db.query(DiscordSyncMark).order_by(DiscordSyncMark.id).all()
        first.next_attempt_at = utcnow()
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert built.last_sync_error == "Discord is down"

        second.next_attempt_at = utcnow()
        db.commit()
        await _sync(scope)
        db.refresh(built)
        assert built.last_sync_error is None
        assert _marks(db) == []

    def _two_runners(self, db, guild, td_tournament, track_id: int) -> None:
        for discord_id in (6101, 6102):
            volunteer = _user(db, f"runner{discord_id}@test.com", discord_id)
            guild.join(discord_id)
            grant_role(db, td_tournament, volunteer, "Runner", track_id=track_id)

    @pytest.mark.parametrize("kinds", [("full",), ("structure", "member")])
    async def test_one_failing_member_doesnt_stop_the_others(
        self, db, built, guild, scope, td_tournament, mock_discord_rest, monkeypatch, kinds
    ):
        self._two_runners(db, guild, td_tournament, built.track_id)
        add = mock_discord_rest.add_member_role

        async def refuse_the_first(guild_id, user_id, role_id):
            if user_id == 6101:
                raise RuntimeError("Missing Permissions")
            await add(guild_id, user_id, role_id)

        monkeypatch.setattr(mock_discord_rest, "add_member_role", refuse_the_first)
        if "full" in kinds:
            mark_full(db, built.id)
        else:
            mark_structure(db, built.id)
            mark_member(db, built.id, 6101)
            mark_member(db, built.id, 6102)
        db.commit()
        await _sync(scope)
        assert guild.member_role_names(6101) == set()
        assert guild.member_role_names(6102) == {"Verified", "Runner"}
        db.refresh(built)
        assert built.last_sync_error == "Missing Permissions"
        assert {m.attempts for m in db.query(DiscordSyncMark)} == {1}

    async def test_a_long_rate_limit_wait_stops_the_sync_at_once(
        self, db, built, guild, scope, td_tournament, mock_discord_rest, monkeypatch
    ):
        self._two_runners(db, guild, td_tournament, built.track_id)
        tried: list[int] = []

        async def rate_limited(guild_id, user_id, role_id):
            tried.append(user_id)
            raise DiscordWaitTooLong()

        monkeypatch.setattr(mock_discord_rest, "add_member_role", rate_limited)
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        assert tried == [6101]
        db.refresh(built)
        assert built.last_sync_error == str(DiscordWaitTooLong())

    async def test_a_long_rate_limit_wait_backs_off_every_member_mark_at_once(
        self, db, built, guild, scope, td_tournament, mock_discord_rest, monkeypatch
    ):
        self._two_runners(db, guild, td_tournament, built.track_id)
        tried: list[int] = []

        async def rate_limited(guild_id, user_id, role_id):
            tried.append(user_id)
            raise DiscordWaitTooLong()

        monkeypatch.setattr(mock_discord_rest, "add_member_role", rate_limited)
        mark_member(db, built.id, 6101)
        mark_member(db, built.id, 6102)
        db.commit()
        await _sync(scope)
        assert tried == [6101]
        assert {m.attempts for m in db.query(DiscordSyncMark)} == {1}
        db.refresh(built)
        assert built.last_sync_error == str(DiscordWaitTooLong())


class HeldSyncer(Syncer):
    """Records each server's sync without calling Discord. The `held` server's sync waits until
    `release` is set, like one waiting out a rate limit."""

    def __init__(self, scope, held: int, **kwargs) -> None:
        super().__init__(scope, **kwargs)
        self.held = held
        self.release = asyncio.Event()
        self.started: list[int] = []
        self.finished: list[int] = []

    async def sync_link(self, link_id, marks, claimed_at) -> None:
        self.started.append(link_id)
        if link_id == self.held:
            await self.release.wait()
        self.finished.append(link_id)


async def _let_tasks_run() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


class TestConcurrency:
    @pytest.fixture
    def other(self, db, link, td_tournament) -> DiscordGuildLink:
        """A second server, on another track, both with a due mark."""
        track = TournamentTrack(tournament_id=td_tournament.id, name="Test Writing")
        db.add(track)
        db.flush()
        other = DiscordGuildLink(
            tournament_id=td_tournament.id, track_id=track.id, guild_id=GUILD_ID + 1
        )
        db.add(other)
        db.flush()
        mark_member(db, link.id, 1)
        mark_member(db, other.id, 1)
        db.commit()
        return other

    async def test_a_server_waiting_on_discord_doesnt_hold_up_the_others(self, link, other, scope):
        syncer = HeldSyncer(scope, held=link.id)
        await syncer.start_pending()
        await _let_tasks_run()
        assert syncer.finished == [other.id]
        syncer.release.set()
        await syncer.run_pending()
        assert syncer.finished == [other.id, link.id]

    async def test_at_most_max_servers_sync_at_once(self, link, other, scope):
        syncer = HeldSyncer(scope, held=link.id, max_servers=1)
        await syncer.start_pending()
        await _let_tasks_run()
        assert syncer.started == [link.id]
        syncer.release.set()
        await syncer.run_pending()
        assert syncer.started == [link.id, other.id]

    async def test_a_server_never_has_two_syncs_at_once(self, db, link, scope):
        mark_member(db, link.id, 1)
        db.commit()
        syncer = HeldSyncer(scope, held=link.id)
        await syncer.start_pending()
        await _let_tasks_run()
        mark_member(db, link.id, 2)
        db.commit()
        await syncer.start_pending()
        await _let_tasks_run()
        assert syncer.started == [link.id]

        # The mark written meanwhile waits for the first sync, then gets its own.
        syncer.release.set()
        await _let_tasks_run()
        await syncer.run_pending()
        assert syncer.started == [link.id, link.id]

    async def test_stopping_cancels_running_syncs(self, db, link, scope):
        mark_member(db, link.id, 1)
        db.commit()
        syncer = HeldSyncer(scope, held=link.id)
        await syncer.start_pending()
        await _let_tasks_run()
        await syncer.stop()
        assert syncer.finished == []
        # Still leased, so the next leader retries it once the lease runs out.
        [mark] = db.query(DiscordSyncMark).all()
        assert mark.next_attempt_at > utcnow()

    async def test_only_one_sync_changes_a_server_at_a_time(self, db, link):
        claim = claim_sync(db, link.id)
        assert claim is not None
        assert not claim_sync(db, link.id)
        release_sync(db, claim)
        assert claim_sync(db, link.id)

        # A sync silent for over 2 minutes was interrupted, and its claim is taken over.
        link.sync_started_at = utcnow() - timedelta(minutes=3)
        db.commit()
        assert claim_sync(db, link.id)

    async def test_a_sync_that_lost_its_claim_leaves_the_new_one_alone(self, db, link):
        quiet = claim_sync(db, link.id)
        assert quiet is not None
        # Its last write was 3 minutes ago, so another sync takes over.
        quiet.at = link.sync_started_at = utcnow() - timedelta(minutes=3)
        db.commit()
        current = claim_sync(db, link.id)
        assert current is not None

        refresh_sync(db, quiet)
        release_sync(db, quiet)
        db.refresh(link)
        assert link.sync_started_at == current.at
        assert not claim_build(db, link.id)

        refresh_sync(db, current)
        release_sync(db, current)
        assert claim_build(db, link.id)


async def test_the_sweep_keeps_a_failing_servers_backoff(db, built):
    retry_at = utcnow() + timedelta(minutes=20)
    db.add(DiscordSyncMark(link_id=built.id, kind="full", attempts=3, next_attempt_at=retry_at))
    db.commit()
    mark_all_full(db)
    db.expire_all()
    [mark] = db.query(DiscordSyncMark).all()
    assert (mark.attempts, mark.next_attempt_at) == (3, retry_at)


def _in_server(db, link_id: int) -> dict[int, bool]:
    return {
        m.discord_user_id: m.verified
        for m in db.query(DiscordGuildMember).filter_by(link_id=link_id)
    }


class TestServerMembers:
    """Who is in the server and whether they're verified, as the roster shows it."""

    async def test_a_full_sync_replaces_the_servers_members(
        self, db, built, guild, scope, td_tournament
    ):
        coordinator = _user(db, "vc@test.com", 6101)
        grant_role(db, td_tournament, coordinator, "Volunteer Coordinator")
        guild.join(6101)
        guild.join(6102)
        guild.join(6103, bot=True)
        db.add(DiscordGuildMember(link_id=built.id, discord_user_id=6199, verified=True))
        mark_full(db, built.id)
        db.commit()
        await _sync(scope)
        # Verified as the sync leaves them, a bot never, and one who left in between forgotten.
        assert _in_server(db, built.id) == {TD_DISCORD: True, 6101: True, 6102: False}

    async def test_a_member_sync_records_joins_and_forgets_leaves(self, db, built, guild, scope):
        guild.join(6104)
        mark_member(db, built.id, 6104)
        db.commit()
        await _sync(scope)
        assert _in_server(db, built.id)[6104] is False

        del guild.members[6104]
        mark_member(db, built.id, 6104)
        db.commit()
        await _sync(scope)
        assert 6104 not in _in_server(db, built.id)


class TestGatewayEvents:
    async def test_member_join_marks_the_member(self, db, built):
        gateway_events.member_joined(db, GUILD_ID, 7001)
        assert _marks(db) == [("member", 7001)]
        assert _in_server(db, built.id)[7001] is False

    async def test_member_leave_forgets_the_member(self, db, built):
        gateway_events.member_joined(db, GUILD_ID, 7001)
        gateway_events.member_left(db, GUILD_ID, 7001)
        assert 7001 not in _in_server(db, built.id)

    async def test_a_role_move_marks_the_server(self, db, built):
        gateway_events.role_moved(db, GUILD_ID)
        gateway_events.role_moved(db, GUILD_ID)
        assert _marks(db) == [("structure", None)]

    async def test_servers_that_dont_sync_are_ignored(self, db, link):
        gateway_events.member_joined(db, GUILD_ID, 7001)
        gateway_events.channel_created(db, GUILD_ID)
        gateway_events.member_joined(db, 9999, 7001)
        gateway_events.role_moved(db, GUILD_ID)
        assert _marks(db) == []

    async def test_unmanaged_roles_and_channels_are_ignored(self, db, built, guild):
        mods = guild.add_role("Mods")
        gateway_events.role_deleted(db, GUILD_ID, mods)
        gateway_events.channel_deleted(db, GUILD_ID, guild.add_channel("chat"))
        gateway_events.role_overwrites_removed(db, GUILD_ID, {mods})
        assert _marks(db) == []

    async def test_only_the_guide_posts_deletion_marks_the_server(self, db, built):
        assert built.help_post_id is not None
        gateway_events.help_post_changed(db, GUILD_ID, built.help_post_id + 1)
        assert _marks(db) == []
        gateway_events.help_post_changed(db, GUILD_ID, built.help_post_id)
        assert _marks(db) == [("structure", None)]

    async def test_a_server_marked_by_the_sweep(self, db, built, td_tournament):
        unbuilt = DiscordGuildLink(
            tournament_id=td_tournament.id,
            track_id=_other_track(db, td_tournament).id,
            guild_id=GUILD_ID + 1,
        )
        db.add(unbuilt)
        db.commit()
        mark_all_full(db)
        assert _marks(db, built.id) == [("full", None)]
        assert _marks(db, unbuilt.id) == []


def _other_track(db, tournament) -> TournamentTrack:
    track = TournamentTrack(tournament_id=tournament.id, name="Day 2")
    db.add(track)
    db.commit()
    return track
