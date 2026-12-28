"""The interactions endpoint: signatures, PING, and the slash commands. Requests are signed with
DISCORD_TEST_KEY, whose public half `discord_on` installs."""

import asyncio
import json
import time
import weakref
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest

from app.core.discord import help as discord_help
from app.core.discord import interactions
from app.core.discord.build import (
    ALREADY_BUILT,
    DELETE_ARCHIVED_WARNING,
    MOVE_ABOVE_LOBOT,
    NO_ARCHIVED,
)
from app.core.discord.layout import HELP_KEY
from app.core.discord.previews import NOTHING_TO_CHANGE
from app.core.user_emails import new_user
from app.models.discord import (
    DiscordGuildLink,
    DiscordHelpRequest,
    DiscordManagedChannel,
    DiscordSyncMark,
)
from app.models.models import (
    OAuthIdentity,
    OAuthProvider,
    TournamentBuilding,
    TournamentEvent,
    TournamentEventShift,
    TournamentEventTrack,
    TournamentMembership,
    TournamentRole,
    TournamentRoom,
    TournamentShift,
    TournamentTrack,
    TournamentTrackAssignment,
    TournamentZone,
    TournamentZoneMember,
    User,
    utcnow,
)
from app.services.discord.interactions import EPHEMERAL
from app.services.discord.permissions import MANAGE_THREADS
from app.services.discord.rest import GUILD_CATEGORY, GUILD_FORUM, PINNED_THREAD
from tests.conftest import DISCORD_TEST_KEY, grant_role, primary_track_id
from tests.discord_fake import COMMAND_IDS

GUILD_ID = "1560569782195978320"
TD_DISCORD = "4001"
CONNECT_URL = "http://localhost:3000/connect/discord"


def _post(client, payload: dict, *, signature: str | None = None, timestamp: str | None = None):
    body = json.dumps(payload).encode()
    timestamp = timestamp or str(int(time.time()))
    if signature is None:
        signature = DISCORD_TEST_KEY.sign(timestamp.encode() + body).hex()
    return client.post(
        "/discord/interactions/",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Signature-Ed25519": signature,
            "X-Signature-Timestamp": timestamp,
        },
    )


def _command(name: str, user_id: str = TD_DISCORD, guild_id: str | None = GUILD_ID, **options):
    payload: dict = {
        "type": 2,
        "token": "command-token",
        "data": {
            "name": name,
            "options": [{"name": k, "type": 8, "value": v} for k, v in options.items()],
        },
    }
    if guild_id is not None:
        payload["guild_id"] = guild_id
        payload["member"] = {"user": {"id": user_id}, "roles": []}
    else:
        payload["user"] = {"id": user_id}
    return payload


def _content(response) -> str:
    assert response.status_code == 200
    body = response.json()
    assert body["type"] == 4
    assert body["data"]["flags"] == EPHEMERAL
    return body["data"]["content"]


def _link_url(response) -> str:
    [row] = response.json()["data"]["components"]
    [button] = row["components"]
    assert button["style"] == 5
    return button["url"]


def _link_discord(db, user: User, account_id: str) -> None:
    db.add(
        OAuthIdentity(
            user_id=user.id, provider=OAuthProvider.discord, provider_account_id=account_id
        )
    )
    db.commit()


def _make_user(db, email: str, first: str = "Pat", last: str = "Example") -> User:
    user = new_user(email=email, first_name=first, last_name=last, status="active")
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def track_id(db, td_tournament) -> int:
    return primary_track_id(db, td_tournament.id)


@pytest.fixture
def link(db, td_tournament, track_id) -> DiscordGuildLink:
    link = DiscordGuildLink(
        tournament_id=td_tournament.id, track_id=track_id, guild_id=int(GUILD_ID)
    )
    db.add(link)
    db.commit()
    return link


class TestEndpoint:
    def test_404_when_discord_is_off(self, client):
        assert _post(client, {"type": 1}).status_code == 404

    def test_ping_gets_pong(self, client, discord_on):
        res = _post(client, {"type": 1})
        assert res.status_code == 200
        assert res.json() == {"type": 1}

    def test_bad_signature_is_401(self, client, discord_on):
        res = _post(client, {"type": 1}, signature="00" * 64)
        assert res.status_code == 401

    def test_signature_over_other_bytes_is_401(self, client, discord_on):
        body = json.dumps({"type": 1}).encode()
        timestamp = str(int(time.time()))
        signature = DISCORD_TEST_KEY.sign(timestamp.encode() + body + b" ").hex()
        assert (
            _post(client, {"type": 1}, signature=signature, timestamp=timestamp).status_code == 401
        )

    def test_stale_timestamp_is_401(self, client, discord_on):
        res = _post(client, {"type": 1}, timestamp=str(int(time.time()) - 600))
        assert res.status_code == 401

    def test_missing_signature_headers_is_401(self, client, discord_on):
        res = client.post("/discord/interactions/", json={"type": 1})
        assert res.status_code == 401

    def test_needs_no_api_key(self, client, discord_on, monkeypatch):
        from app.core.config import get_settings

        monkeypatch.setattr(get_settings(), "api_key", "secret")
        assert client.get("/users/me/").status_code == 403
        assert _post(client, {"type": 1}).status_code == 200

    def test_not_in_the_public_api_reference(self, client):
        assert "/discord/interactions/" not in client.get("/openapi.json").json()["paths"]


class TestServerState:
    def test_dm_is_refused(self, client, discord_on):
        res = _post(client, _command("whoami", guild_id=None))
        assert _content(res) == "lobot's commands work only inside servers."

    def test_unlinked_server(self, client, discord_on):
        assert _content(_post(client, _command("link"))) == (
            "This server isn't linked to a NEXUS track."
        )

    def test_archived_tournament(self, client, db, discord_on, link, td_tournament):
        td_tournament.is_archived = True
        db.commit()
        assert _content(_post(client, _command("whoami"))) == "This tournament is archived."

    def test_track_pending_deletion(self, client, db, discord_on, link, track_id):
        db.get(TournamentTrack, track_id).is_archived = True
        db.commit()
        assert _content(_post(client, _command("whoami"))) == "This track is being deleted."

    def test_server_lobot_was_removed_from(self, client, db, discord_on, link):
        link.bot_removed_at = utcnow()
        db.commit()
        assert _content(_post(client, _command("setup"))) == (
            "lobot was removed from this server. Add it back from NEXUS first."
        )


class TestLink:
    def test_replies_with_a_link_button(self, client, discord_on, link):
        res = _post(client, _command("link"))
        assert "Link your Discord account" in _content(res)
        assert _link_url(res) == CONNECT_URL


class TestWhoami:
    def test_unlinked_user_gets_the_link_button(self, client, discord_on, link):
        res = _post(client, _command("whoami", user_id="9999"))
        assert _content(res) == "Your Discord account isn't linked to NEXUS."
        assert _link_url(res) == CONNECT_URL

    def test_owner_without_roles(self, client, db, discord_on, link, td_tournament):
        owner = _make_user(db, "owner@test.com", "Olive", "Owner")
        td_tournament.owner_id = owner.id
        db.commit()
        _link_discord(db, owner, "5001")
        content = _content(_post(client, _command("whoami", user_id="5001")))
        assert "**Olive Owner**" in content
        assert "You own" in content
        assert "don't have a role or assignment" not in content

    def test_linked_without_a_role_or_assignment(self, client, db, discord_on, link):
        _link_discord(db, _make_user(db, "nobody@test.com"), "5002")
        content = _content(_post(client, _command("whoami", user_id="5002")))
        assert "don't have a role or assignment" in content

    def test_inactive_account(self, client, db, discord_on, link, td_tournament):
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5003")
        grant_role(db, td_tournament, volunteer, "Volunteer")
        volunteer.status = "locked"
        db.commit()
        content = _content(_post(client, _command("whoami", user_id="5003")))
        assert content == "Your NEXUS account (Pat Example) isn't active."

    def test_pending_member_is_asked_to_accept(self, client, db, discord_on, link, td_tournament):
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5003")
        grant_role(db, td_tournament, volunteer, "Volunteer").accepted_at = None
        db.commit()
        content = _content(_post(client, _command("whoami", user_id="5003")))
        assert "haven't accepted your invitation" in content
        assert "**Roles**" not in content

    def test_roles_on_this_track_and_tournament_wide_only(
        self, client, db, discord_on, link, td_tournament, track_id
    ):
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5003")
        grant_role(db, td_tournament, volunteer, "Volunteer Coordinator")
        grant_role(db, td_tournament, volunteer, "Runner", track_id=track_id)
        other_track = TournamentTrack(tournament_id=td_tournament.id, name="Test Writing")
        db.add(other_track)
        db.commit()
        grant_role(db, td_tournament, volunteer, "Test Writer", track_id=other_track.id)

        content = _content(_post(client, _command("whoami", user_id="5003")))
        roles_line = next(line for line in content.splitlines() if line.startswith("**Roles**"))
        assert "Volunteer Coordinator (tournament-wide)" in roles_line
        assert "Runner" in roles_line
        assert "Test Writer" not in roles_line

    def test_events_with_shift_times(self, client, db, discord_on, link, td_tournament, track_id):
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5004")
        membership = grant_role(db, td_tournament, volunteer, "Volunteer", track_id=track_id)
        role = (
            db.query(TournamentRole)
            .filter_by(tournament_id=td_tournament.id, label="Volunteer")
            .one()
        )
        start = datetime(2027, 4, 10, 15, 0, tzinfo=UTC)
        shift = TournamentShift(
            tournament_id=td_tournament.id,
            track_id=track_id,
            label="Block 1",
            start=start,
            end=start + timedelta(hours=2),
        )
        circuit = TournamentEvent(tournament_id=td_tournament.id, name="Circuit Lab", division="C")
        anatomy = TournamentEvent(tournament_id=td_tournament.id, name="Anatomy", division="B")
        db.add_all([shift, circuit, anatomy])
        db.flush()
        db.add_all(
            [
                TournamentEventTrack(tournament_event_id=circuit.id, track_id=track_id),
                TournamentEventTrack(tournament_event_id=anatomy.id, track_id=track_id),
                TournamentEventShift(tournament_event_id=circuit.id, tournament_shift_id=shift.id),
            ]
        )
        db.flush()
        db.add_all(
            [
                TournamentTrackAssignment(
                    membership_id=membership.id,
                    role_id=role.id,
                    tournament_track_id=track_id,
                    tournament_event_id=circuit.id,
                    tournament_shift_id=shift.id,
                ),
                TournamentTrackAssignment(
                    membership_id=membership.id,
                    role_id=role.id,
                    tournament_track_id=track_id,
                    tournament_event_id=anatomy.id,
                ),
            ]
        )
        db.commit()

        content = _content(_post(client, _command("whoami", user_id="5004")))
        stamp = int(start.timestamp())
        assert "• Anatomy B" in content
        assert f"• Circuit Lab C, Block 1: <t:{stamp}:f> to <t:{stamp + 7200}:t>" in content
        assert content.index("Anatomy B") < content.index("Circuit Lab C")


class TestStaffCommands:
    @pytest.mark.parametrize("name", ["sync", "setup", "reset", "delete-archived"])
    def test_unlinked_user_is_told_to_link(self, client, discord_on, link, name):
        res = _post(client, _command(name, user_id="9999"))
        assert _content(res) == "Link your NEXUS account first."
        assert _link_url(res) == CONNECT_URL

    @pytest.mark.parametrize("name", ["sync", "setup", "reset", "delete-archived"])
    def test_refused_without_manage_discord(
        self, client, db, discord_on, link, td_tournament, name
    ):
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5005")
        grant_role(db, td_tournament, volunteer, "Volunteer")
        res = _post(client, _command(name, user_id="5005"))
        assert _content(res) == "You need the Manage Discord permission in NEXUS to run this."

    def test_manage_discord_without_manage_tournament_is_allowed(
        self, client, db, discord_on, link, td_tournament
    ):
        coordinator = _make_user(db, "vc@test.com")
        _link_discord(db, coordinator, "5006")
        grant_role(db, td_tournament, coordinator, "Volunteer Coordinator")
        assert _post(client, _command("setup", user_id="5006")).json() == {
            "type": 5,
            "data": {"flags": EPHEMERAL},
        }

    def test_a_pending_member_holds_no_permission(
        self, client, db, discord_on, link, td_tournament
    ):
        coordinator = _make_user(db, "vc@test.com")
        _link_discord(db, coordinator, "5006")
        grant_role(db, td_tournament, coordinator, "Volunteer Coordinator").accepted_at = None
        db.commit()
        res = _post(client, _command("setup", user_id="5006"))
        assert _content(res) == "You need the Manage Discord permission in NEXUS to run this."

    @pytest.mark.parametrize("status", ["deactivated", "locked"])
    def test_refused_for_an_inactive_account(self, client, db, discord_on, link, td_user, status):
        _link_discord(db, td_user, TD_DISCORD)
        td_user.status = status
        db.commit()
        content = _content(_post(client, _command("sync")))
        assert content.endswith("isn't active.")
        assert db.query(DiscordSyncMark).count() == 0

    @pytest.mark.parametrize("name", ["sync", "reset", "delete-archived"])
    def test_unbuilt_server_needs_setup_first(self, client, db, discord_on, link, td_user, name):
        _link_discord(db, td_user, TD_DISCORD)
        setup = f"</setup:{COMMAND_IDS['setup']}>"
        assert _content(_post(client, _command(name))) == f"Run {setup} first."

    def test_reset_with_both_options_is_refused(self, client, db, discord_on, link, td_user):
        link.built_at = utcnow()
        db.commit()
        _link_discord(db, td_user, TD_DISCORD)
        res = _post(client, _command("reset", role="1", channel="2"))
        assert _content(res) == "Pick a role or a channel to reset, not both."

    def test_site_admin_passes_the_nexus_check(self, client, db, discord_on, link, admin_user):
        _link_discord(db, admin_user, "5007")
        assert _post(client, _command("setup", user_id="5007")).json() == {
            "type": 5,
            "data": {"flags": EPHEMERAL},
        }


def _click(custom_id: str, user_id: str = TD_DISCORD, roles: list[str] | None = None):
    return {
        "type": 3,
        "token": "click-token",
        "guild_id": GUILD_ID,
        "member": {"user": {"id": user_id}, "roles": roles or []},
        "data": {"custom_id": custom_id, "component_type": 2},
    }


@pytest.fixture
def guild(mock_discord_rest):
    return mock_discord_rest.add_guild(int(GUILD_ID))


@pytest.fixture(autouse=True)
def _fresh_process_state(monkeypatch):
    monkeypatch.setattr("app.core.discord.interactions._verify_clicks", {})
    monkeypatch.setattr("app.services.discord.commands._ids", dict(COMMAND_IDS))
    monkeypatch.setattr("app.core.discord.interactions._command_ids_retry_at", 0.0)
    monkeypatch.setattr("app.core.discord.interactions._help_posts", {})
    monkeypatch.setattr("app.core.discord.interactions._help_moves", {})
    monkeypatch.setattr("app.core.discord.interactions._renames_pending", set())
    monkeypatch.setattr(
        "app.core.discord.interactions._redraw_locks", weakref.WeakValueDictionary()
    )


def _last_reply(mock_discord_rest, token: str) -> dict:
    replies = [payload for t, payload in mock_discord_rest.interaction_replies if t == token]
    assert replies, f"no reply edited through {token}"
    return replies[-1]


def _buttons(payload: dict) -> list[dict]:
    """Buttons anywhere in a message, including inside a COMPONENTS_V2 layout."""
    found = []
    for component in payload.get("components", []):
        found += [component] if component["type"] == 2 else _buttons(component)
    return found


def _text(message: dict) -> str:
    """A COMPONENTS_V2 message's text displays, one after another."""
    parts = []
    for component in message.get("components", []):
        parts += [component["content"]] if component["type"] == 10 else [_text(component)]
    return "\n".join(p for p in parts if p)


class TestCommandMentions:
    def test_ids_are_looked_up_in_the_background_and_a_failure_retries_later(
        self, client, db, discord_on, link, td_user, mock_discord_rest, monkeypatch
    ):
        _link_discord(db, td_user, TD_DISCORD)
        monkeypatch.setattr("app.services.discord.commands._ids", {})
        working = mock_discord_rest.commands
        lookups = []

        async def unreachable():
            lookups.append(1)
            raise OSError("no route to Discord")

        mock_discord_rest.commands = unreachable
        assert _content(_post(client, _command("sync"))) == "Run /setup first."
        assert _content(_post(client, _command("sync"))) == "Run /setup first."
        assert len(lookups) == 1

        mock_discord_rest.commands = working
        monkeypatch.setattr("app.core.discord.interactions._command_ids_retry_at", 0.0)
        # The reply that starts the lookup doesn't wait for it.
        assert _content(_post(client, _command("sync"))) == "Run /setup first."
        setup = f"</setup:{COMMAND_IDS['setup']}>"
        assert _content(_post(client, _command("sync"))) == f"Run {setup} first."


class TestSetupAndReset:
    def _setup_preview(self, client, db, td_user, mock_discord_rest) -> dict:
        _link_discord(db, td_user, TD_DISCORD)
        res = _post(client, _command("setup"))
        assert res.json() == {"type": 5, "data": {"flags": EPHEMERAL}}
        return _last_reply(mock_discord_rest, "command-token")

    def _built(self, client, db, td_user, mock_discord_rest) -> None:
        preview = self._setup_preview(client, db, td_user, mock_discord_rest)
        _post(client, _click(_buttons(preview)[0]["custom_id"]))

    def test_setup_previews_with_confirm_and_cancel(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        preview = self._setup_preview(client, db, td_user, mock_discord_rest)
        assert preview["content"].startswith("**Preview of /setup**")
        assert "**Create**" in preview["content"]
        assert "Unverified members will no longer see" in preview["content"]
        confirm, cancel = _buttons(preview)
        assert confirm["custom_id"].startswith("nexus:go:")
        assert confirm["style"] == 1
        assert cancel["custom_id"] == "nexus:cancel"
        assert mock_discord_rest.writes == []

    def test_confirm_builds_and_reports(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        preview = self._setup_preview(client, db, td_user, mock_discord_rest)
        res = _post(client, _click(_buttons(preview)[0]["custom_id"]))
        assert res.json()["type"] == 7
        assert res.json()["data"]["content"].startswith("Building")
        db.refresh(link)
        assert link.built_at is not None
        assert link.last_build_status == "succeeded"
        assert _last_reply(mock_discord_rest, "click-token")["content"].startswith("Done.")
        assert guild.channel("verify")

    def test_confirm_does_nothing_if_the_server_changed(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        preview = self._setup_preview(client, db, td_user, mock_discord_rest)
        guild.add_role("Tournament Owner")
        _post(client, _click(_buttons(preview)[0]["custom_id"]))
        db.refresh(link)
        assert link.built_at is None
        assert link.last_build_status is None
        assert _last_reply(mock_discord_rest, "click-token")["content"] == (
            "The server or NEXUS changed since the preview, so nothing was done. "
            "Run the command again for a new preview."
        )

    def test_nothing_to_change_after_a_build(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        self._built(client, db, td_user, mock_discord_rest)
        _post(client, _command("reset"))
        assert _last_reply(mock_discord_rest, "command-token")["content"] == NOTHING_TO_CHANGE

    def test_setup_on_a_built_server_points_to_reset(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        self._built(client, db, td_user, mock_discord_rest)
        assert _content(_post(client, _command("setup"))) == ALREADY_BUILT

    def test_nothing_to_change_is_said_under_warnings(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        self._built(client, db, td_user, mock_discord_rest)
        top = max(int(r["position"]) for r in guild.roles.values())
        guild.role("Verified")["position"] = top + 1
        _post(client, _command("reset"))
        content = _last_reply(mock_discord_rest, "command-token")["content"]
        assert content.index("**Warnings**") < content.index(NOTHING_TO_CHANGE)

    def test_only_the_person_who_ran_it_can_confirm(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest, td_tournament
    ):
        preview = self._setup_preview(client, db, td_user, mock_discord_rest)
        other = _make_user(db, "vc@test.com")
        _link_discord(db, other, "5008")
        grant_role(db, td_tournament, other, "Volunteer Coordinator")
        res = _post(client, _click(_buttons(preview)[0]["custom_id"], user_id="5008"))
        assert _content(res) == "Only the person who ran the command can confirm it."
        db.refresh(link)
        assert link.built_at is None

    def test_expired_preview_is_refused(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest, monkeypatch
    ):
        from app.core.discord import previews

        preview = self._setup_preview(client, db, td_user, mock_discord_rest)
        later = previews.time.time() + previews.EXPIRY_SECONDS + 1
        monkeypatch.setattr(previews.time, "time", lambda: later)
        res = _post(client, _click(_buttons(preview)[0]["custom_id"]))
        assert res.json()["data"]["content"] == "This preview expired. Run the command again."
        db.refresh(link)
        assert link.built_at is None

    def test_confirm_rechecks_manage_discord(
        self, client, db, discord_on, link, guild, mock_discord_rest, td_tournament
    ):
        coordinator = _make_user(db, "vc@test.com")
        _link_discord(db, coordinator, "5009")
        grant_role(db, td_tournament, coordinator, "Volunteer Coordinator")
        _post(client, _command("setup", user_id="5009"))
        confirm = _buttons(_last_reply(mock_discord_rest, "command-token"))[0]["custom_id"]
        role = (
            db.query(TournamentRole)
            .filter_by(tournament_id=td_tournament.id, label="Volunteer Coordinator")
            .one()
        )
        role.permissions = []
        db.commit()
        res = _post(client, _click(confirm, user_id="5009"))
        assert _content(res) == "You need the Manage Discord permission in NEXUS to run this."

    def test_one_build_at_a_time(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        preview = self._setup_preview(client, db, td_user, mock_discord_rest)
        link.last_build_status = "running"
        link.last_build_at = utcnow()
        db.commit()
        res = _post(client, _click(_buttons(preview)[0]["custom_id"]))
        assert res.json()["data"]["content"].startswith("lobot is already building or syncing")

    def test_cancel(self, client, discord_on, link):
        res = _post(client, _click("nexus:cancel"))
        assert res.json() == {
            "type": 7,
            "data": {
                "content": "Cancelled. Nothing changed.",
                "components": [],
                "allowed_mentions": {"parse": []},
            },
        }

    def _archived(self, db, link, guild) -> None:
        archived = guild.add_channel("Archived", GUILD_CATEGORY)
        guild.add_channel("old-event", parent_id=archived)
        guild.add_channel("notes", parent_id=archived)
        link.archived_category_id = archived
        db.commit()

    def test_delete_archived_previews_every_channel_in_red(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        self._built(client, db, td_user, mock_discord_rest)
        self._archived(db, link, guild)
        _post(client, _command("delete-archived"))
        preview = _last_reply(mock_discord_rest, "command-token")
        content = preview["content"]
        assert content.startswith("**Preview of /delete-archived**")
        assert DELETE_ARCHIVED_WARNING in content
        for item in ("#old-event", "#notes", "Category: Archived"):
            assert f"• {item}" in content
        assert content.index("#notes") < content.index("Category: Archived")
        assert "Full list in NEXUS" not in content
        assert content.endswith("/discord#delete-archived-channels>")
        assert _buttons(preview)[0]["style"] == 4

    def test_delete_archived_deletes_them_and_forgets_archived(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        self._built(client, db, td_user, mock_discord_rest)
        self._archived(db, link, guild)
        _post(client, _command("delete-archived"))
        preview = _last_reply(mock_discord_rest, "command-token")
        res = _post(client, _click(_buttons(preview)[0]["custom_id"]))
        assert res.json()["data"]["content"].startswith("Deleting")
        names = {c["name"] for c in guild.channels.values()}
        assert not names & {"Archived", "old-event", "notes"}
        db.refresh(link)
        assert link.archived_category_id is None
        assert _last_reply(mock_discord_rest, "click-token")["content"].startswith(
            "Done. lobot makes a new Archived category"
        )

    def test_delete_archived_without_archived_has_no_confirm(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        self._built(client, db, td_user, mock_discord_rest)
        _post(client, _command("delete-archived"))
        preview = _last_reply(mock_discord_rest, "command-token")
        assert NO_ARCHIVED in preview["content"]
        assert [b["custom_id"] for b in _buttons(preview)] == ["nexus:cancel"]

    def test_reset_confirm_is_red(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        self._built(client, db, td_user, mock_discord_rest)
        guild.role("Volunteer Coordinator")["name"] = "VC"
        _post(client, _command("reset"))
        preview = _last_reply(mock_discord_rest, "command-token")
        assert "Volunteer Coordinator: renamed from VC" in preview["content"]
        assert _buttons(preview)[0]["style"] == 4

    def test_reset_says_when_a_rename_is_held(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        self._built(client, db, td_user, mock_discord_rest)
        verify = guild.channel("verify")
        verify["name"] = "gate"
        mock_discord_rest.rename_waits[int(verify["id"])] = 500.0
        _post(client, _command("reset"))
        preview = _last_reply(mock_discord_rest, "command-token")
        _post(client, _click(_buttons(preview)[0]["custom_id"]))
        assert verify["name"] == "gate"
        assert _last_reply(mock_discord_rest, "click-token")["content"] == (
            "Done. Members' roles will update over the next few seconds.\n"
            "Discord limits how often a channel can be renamed, so lobot will finish renaming "
            "channels in about 9 minutes."
        )

    def test_scoped_reset_of_an_unmanaged_role_has_no_confirm(
        self, client, db, discord_on, link, td_user, guild, mock_discord_rest
    ):
        self._built(client, db, td_user, mock_discord_rest)
        mods = guild.add_role("Mods")
        _post(client, _command("reset", role=str(mods)))
        preview = _last_reply(mock_discord_rest, "command-token")
        assert "lobot doesn't manage this." in preview["content"]
        assert [b["custom_id"] for b in _buttons(preview)] == ["nexus:cancel"]

    def test_sync_queues_a_full_sync(self, client, db, discord_on, link, td_user):
        link.built_at = utcnow()
        link.last_sync_warning = f"{MOVE_ABOVE_LOBOT} Runner."
        db.commit()
        _link_discord(db, td_user, TD_DISCORD)
        content = _content(_post(client, _command("sync")))
        assert content.startswith("Sync queued.")
        assert content.endswith(
            f"The last sync finished with a warning: {MOVE_ABOVE_LOBOT} Runner."
        )
        mark = db.query(DiscordSyncMark).one()
        assert (mark.link_id, mark.kind) == (link.id, "full")


class TestVerifyButton:
    def test_already_verified(self, client, discord_on):
        # Answered from the click alone: this server isn't even linked.
        res = _post(client, _click("nexus:verify:777", roles=["777"]))
        assert _content(res) == "You're already verified."

    def test_cooldown(self, client, discord_on, link):
        _post(client, _click("nexus:verify:777", user_id="9999"))
        res = _post(client, _click("nexus:verify:777", user_id="9999"))
        assert _content(res).startswith("Try again in")

    def test_cooldowns_are_forgotten_once_they_pass(self, client, discord_on, link):
        from app.core.discord import interactions

        _post(client, _click("nexus:verify:777", user_id="9998"))
        clicks = interactions._verify_clicks
        clicks[(int(GUILD_ID), 9998)] -= interactions.VERIFY_COOLDOWN_SECONDS
        _post(client, _click("nexus:verify:777", user_id="9999"))
        assert list(clicks) == [(int(GUILD_ID), 9999)]

    def test_unlinked_account_gets_the_link_button(self, client, discord_on, link):
        res = _post(client, _click("nexus:verify:777", user_id="9999"))
        assert _content(res).startswith("Link your Discord account to NEXUS first.")
        assert _link_url(res) == CONNECT_URL

    def test_linked_without_a_role_or_assignment(self, client, db, discord_on, link):
        _link_discord(db, _make_user(db, "nobody@test.com"), "5010")
        content = _content(_post(client, _click("nexus:verify:777", user_id="5010")))
        assert content.startswith(
            "Your NEXUS account (Pat Example) doesn't have a role or assignment in"
        )
        assert content.endswith("Contact the tournament director.")
        assert db.query(DiscordSyncMark).count() == 0

    def test_inactive_account(self, client, db, discord_on, link, td_tournament):
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5010")
        grant_role(db, td_tournament, volunteer, "Volunteer")
        volunteer.status = "deactivated"
        db.commit()
        content = _content(_post(client, _click("nexus:verify:777", user_id="5010")))
        assert content == "Your NEXUS account (Pat Example) isn't active."
        assert db.query(DiscordSyncMark).count() == 0

    def test_eligible_member_is_marked(self, client, db, discord_on, link, td_tournament, track_id):
        link.built_at = utcnow()
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5011")
        grant_role(db, td_tournament, volunteer, "Volunteer", track_id=track_id)
        res = _post(client, _click("nexus:verify:777", user_id="5011"))
        assert _content(res) == "You're verified. Your channels will appear in a few seconds."
        mark = db.query(DiscordSyncMark).one()
        assert (mark.link_id, mark.kind, mark.discord_user_id) == (link.id, "member", 5011)

    def test_an_unbuilt_server_waits_for_its_build(
        self, client, db, discord_on, link, td_tournament, track_id
    ):
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5011")
        grant_role(db, td_tournament, volunteer, "Volunteer", track_id=track_id)
        content = _content(_post(client, _click("nexus:verify:777", user_id="5011")))
        assert content.startswith("lobot hasn't finished setting up this server yet.")
        assert db.query(DiscordSyncMark).count() == 0

    def test_pending_member_is_asked_to_accept(self, client, db, discord_on, link, td_tournament):
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5012")
        grant_role(db, td_tournament, volunteer, "Volunteer").accepted_at = None
        db.commit()
        content = _content(_post(client, _click("nexus:verify:777", user_id="5012")))
        assert content.startswith("You haven't accepted your invitation to")
        assert db.query(DiscordSyncMark).count() == 0

    def test_roles_on_another_track_dont_count(self, client, db, discord_on, link, td_tournament):
        volunteer = _make_user(db, "vol@test.com")
        _link_discord(db, volunteer, "5012")
        other_track = TournamentTrack(tournament_id=td_tournament.id, name="Test Writing")
        db.add(other_track)
        db.commit()
        grant_role(db, td_tournament, volunteer, "Test Writer", track_id=other_track.id)
        content = _content(_post(client, _click("nexus:verify:777", user_id="5012")))
        assert "doesn't have a role or assignment" in content

    def test_site_admins_get_no_special_treatment(self, client, db, discord_on, link, admin_user):
        _link_discord(db, admin_user, "5013")
        content = _content(_post(client, _click("nexus:verify:777", user_id="5013")))
        assert "doesn't have a role or assignment" in content

    def test_owner_without_roles_is_eligible(self, client, db, discord_on, link, td_user):
        link.built_at = utcnow()
        _link_discord(db, td_user, TD_DISCORD)
        content = _content(_post(client, _click("nexus:verify:777")))
        assert content.startswith("You're verified.")


REQUESTER = "6001"
ZONE_A_RUNNER = "6002"
ZONE_B_RUNNER = "6003"
STRANGER = "6004"


def _assign(db, membership, label: str, track_id: int, **scope) -> None:
    role = db.query(TournamentRole).filter_by(tournament_id=membership.tournament_id, label=label)
    db.add(
        TournamentTrackAssignment(
            membership_id=membership.id,
            role_id=role.one().id,
            tournament_track_id=track_id,
            **scope,
        )
    )


@pytest.fixture
def help_scene(
    client,
    db,
    discord_on,
    link,
    td_user,
    td_tournament,
    track_id,
    guild,
    mock_discord_rest,
    monkeypatch,
):
    """A built server. Circuit Lab C is in rooms 102 and 101 of Rowland Hall ("RH") and in
    Zone A; the requester is assigned to it, and each zone has a runner on Discord."""
    circuit = TournamentEvent(tournament_id=td_tournament.id, name="Circuit Lab", division="C")
    rowland = TournamentBuilding(
        tournament_id=td_tournament.id, name="Rowland Hall", short_name="RH"
    )
    db.add_all([circuit, rowland])
    db.flush()
    db.add(
        TournamentEventTrack(
            tournament_event_id=circuit.id,
            track_id=track_id,
            rooms=[TournamentRoom(building=rowland, name=n) for n in ("102", "101")],
        )
    )
    zones = [
        TournamentZone(tournament_id=td_tournament.id, track_id=track_id, name=name)
        for name in ("Zone A", "Zone B")
    ]
    db.add_all(zones)
    db.flush()
    db.add(
        TournamentZoneMember(
            zone_id=zones[0].id, track_id=track_id, kind="event", tournament_event_id=circuit.id
        )
    )
    people = {}
    for account, first, label, scope in [
        (REQUESTER, "Val", "Volunteer", {"tournament_event_id": circuit.id}),
        (ZONE_A_RUNNER, "Ada", "Runner", {"zone_id": zones[0].id}),
        (ZONE_B_RUNNER, "Bo", "Runner", {"zone_id": zones[1].id}),
        (STRANGER, "Sam", "Volunteer", {}),
    ]:
        user = _make_user(db, f"{account}@test.com", first=first, last="Example")
        _link_discord(db, user, account)
        membership = grant_role(db, td_tournament, user, label, track_id=track_id)
        if scope:
            _assign(db, membership, label, track_id, **scope)
        people[account] = user
    db.commit()

    _link_discord(db, td_user, TD_DISCORD)
    _post(client, _command("setup"))
    _post(client, _click(_buttons(_last_reply(mock_discord_rest, "command-token"))[0]["custom_id"]))
    db.refresh(link)
    assert link.built_at is not None

    @contextmanager
    def closing_scope():
        # A real session closes here, detaching what it saved.
        yield db
        for row in [r for r in db if isinstance(r, DiscordHelpRequest)]:
            db.expunge(row)

    monkeypatch.setattr("app.core.discord.build.default_session_scope", closing_scope)
    return {"event": circuit, "people": people}


def _move(client, thread: int, event: str):
    values = {
        "urgency": "urgent",
        "event": event,
        "title": "Need batteries",
        "details": "Two AA, please.",
    }
    return _post(client, _form(_edit_form_id(client, thread), REQUESTER, values, thread))


def _form(custom_id: str, user_id: str, values: dict[str, str], channel_id: int | None = None):
    fields = [
        {"type": 18, "component": {"type": 3, "custom_id": k, "values": [v]}}
        if k in ("urgency", "event")
        else {"type": 18, "component": {"type": 4, "custom_id": k, "value": v}}
        for k, v in values.items()
    ]
    payload = {
        "type": 5,
        "token": "form-token",
        "guild_id": GUILD_ID,
        "member": {"user": {"id": user_id}, "roles": [], "permissions": "0"},
        "data": {"custom_id": custom_id, "components": fields},
    }
    if channel_id is not None:
        payload["channel_id"] = str(channel_id)
    return payload


def _post_click(custom_id: str, user_id: str, thread_id: int, permissions: int = 0):
    payload = _click(custom_id, user_id=user_id)
    payload["channel_id"] = str(thread_id)
    payload["member"]["permissions"] = str(permissions)
    return payload


def _in_post(name: str, user_id: str, thread_id: int):
    payload = _command(name, user_id=user_id)
    payload["channel_id"] = str(thread_id)
    payload["member"]["permissions"] = "0"
    return payload


def _edit_form_id(client, thread_id: int) -> str:
    res = _post(client, _post_click(discord_help.EDIT_BUTTON, REQUESTER, thread_id))
    return res.json()["data"]["custom_id"]


def _last_message(mock_discord_rest, thread_id: int) -> str:
    return list(mock_discord_rest.posted[thread_id].values())[-1]["content"]


def _request_help(client, event: str, user_id: str = REQUESTER):
    values = {
        "urgency": "urgent",
        "event": event,
        "title": "Need batteries",
        "details": "Two AA, please.",
    }
    return _post(client, _form(discord_help.NEW_FORM, user_id, values))


def _requests(guild) -> list[dict]:
    """Posts other than the pinned guide post."""
    return [t for t in guild.threads.values() if not t["flags"] & PINNED_THREAD]


def _only_post(guild) -> dict:
    [post] = _requests(guild)
    return post


def _starter(mock_discord_rest, post) -> dict:
    return mock_discord_rest.posted[int(post["id"])][int(post["id"])]


def _tag_names(guild, post) -> set[str]:
    forum = guild.channel("help", GUILD_FORUM)
    names = {t["id"]: t["name"] for t in forum["available_tags"]}
    return {names[t] for t in post["applied_tags"]}


class TestHelpRequests:
    def test_the_form_lists_your_events_and_other(self, client, help_scene):
        res = _post(client, _click(discord_help.OPEN_BUTTON, user_id=REQUESTER))
        assert res.json()["type"] == 9
        urgency, event, title, details = res.json()["data"]["components"]
        assert [o["value"] for o in urgency["component"]["options"]] == [
            "non-urgent",
            "semi-urgent",
            "urgent",
        ]
        assert [o["label"] for o in event["component"]["options"]] == ["Circuit Lab C", "Other"]
        assert title["label"] == "Title"

    def test_an_unlinked_member_is_told_to_link(self, client, help_scene):
        res = _post(client, _click(discord_help.OPEN_BUTTON, user_id="7777"))
        assert _content(res) == "Link your NEXUS account first."

    def test_posting_pings_the_events_zone_runners(
        self, client, db, help_scene, guild, mock_discord_rest
    ):
        res = _request_help(client, str(help_scene["event"].id))
        assert res.json() == {"type": 5, "data": {"flags": EPHEMERAL}}
        post = _only_post(guild)
        assert post["name"] == "[Circuit Lab C] Need batteries"
        assert post["parent_id"] == guild.channel("help", GUILD_FORUM)["id"]
        assert _tag_names(guild, post) == {"Urgent"}
        starter = _starter(mock_discord_rest, post)
        assert _text(starter).splitlines()[:2] == [
            "### [Urgent] Circuit Lab C",
            "**Where:** RH 101, 102",
        ]
        assert starter["components"][0]["accent_color"] == discord_help.COLORS["urgent"]
        assert f"<@{ZONE_A_RUNNER}>" in _text(starter)
        assert f"<@{ZONE_B_RUNNER}>" not in _text(starter)
        assert starter["allowed_mentions"] == {"parse": [], "users": [REQUESTER, ZONE_A_RUNNER]}
        assert (int(post["id"]), int(post["id"])) in mock_discord_rest.pins
        request = db.query(DiscordHelpRequest).one()
        assert (request.thread_id, request.requester_discord_id) == (int(post["id"]), 6001)
        assert _last_reply(mock_discord_rest, "form-token")["content"] == (
            f"Posted: <#{post['id']}>"
        )

    def test_other_pings_every_runner(self, client, help_scene, guild, mock_discord_rest):
        _request_help(client, "other")
        post = _only_post(guild)
        assert post["name"] == "Need batteries"
        assert "**Where:**" not in _text(_starter(mock_discord_rest, post))
        mentions = _starter(mock_discord_rest, post)["allowed_mentions"]["users"]
        assert sorted(mentions) == [REQUESTER, ZONE_A_RUNNER, ZONE_B_RUNNER]

    def test_a_zone_with_no_runner_on_discord_falls_back_to_every_runner(
        self, client, db, help_scene, guild, mock_discord_rest
    ):
        db.query(OAuthIdentity).filter_by(provider_account_id=ZONE_A_RUNNER).delete()
        db.commit()
        _request_help(client, str(help_scene["event"].id))
        starter = _starter(mock_discord_rest, _only_post(guild))
        assert starter["allowed_mentions"]["users"] == [REQUESTER, ZONE_B_RUNNER]
        assert "Ada E. (not on Discord)" in _text(starter)

    def test_a_requester_who_is_a_runner_is_pinged_once(
        self, client, help_scene, guild, mock_discord_rest, monkeypatch
    ):
        runners = [discord_help.Runner(1, "Val E.", int(REQUESTER))]
        monkeypatch.setattr("app.core.discord.help.runners_for", lambda *_: runners)
        _request_help(client, "other")
        starter = _starter(mock_discord_rest, _only_post(guild))
        assert starter["allowed_mentions"]["users"] == [REQUESTER]

    def test_someone_elses_event_is_refused(self, client, db, help_scene, guild):
        res = _request_help(client, str(help_scene["event"].id), user_id=STRANGER)
        assert _content(res) == "That event can't be picked any more. Open the form again."
        assert _requests(guild) == []

    def test_one_request_at_a_time(self, client, help_scene, guild):
        _request_help(client, "other")
        assert _content(_request_help(client, "other")).startswith("You just posted a request.")
        assert len(_requests(guild)) == 1

    def test_a_failed_post_can_be_tried_again_at_once(
        self, client, help_scene, guild, mock_discord_rest
    ):
        working = mock_discord_rest.create_forum_post

        async def refused(forum_id, **fields):
            raise OSError("Discord is down")

        mock_discord_rest.create_forum_post = refused
        _request_help(client, "other")
        assert _last_reply(mock_discord_rest, "form-token")["content"] == (
            "lobot couldn't post your request. Try again."
        )
        mock_discord_rest.create_forum_post = working
        assert _request_help(client, "other").json()["type"] == 5
        assert len(_requests(guild)) == 1

    def test_a_post_that_cant_be_saved_is_taken_down(
        self, client, db, help_scene, guild, mock_discord_rest, monkeypatch
    ):
        working = interactions.discord_build.default_session_scope

        @contextmanager
        def unreachable():
            raise OSError("database is down")
            yield

        monkeypatch.setattr("app.core.discord.build.default_session_scope", unreachable)
        _request_help(client, "other")
        assert _requests(guild) == []
        assert _last_reply(mock_discord_rest, "form-token")["content"] == (
            "lobot couldn't post your request. Try again."
        )
        monkeypatch.setattr("app.core.discord.build.default_session_scope", working)
        assert _request_help(client, "other").json()["type"] == 5
        assert len(_requests(guild)) == 1
        assert db.query(DiscordHelpRequest).count() == 1

    def test_runners_that_dont_fit_are_pinged_in_a_message_of_their_own(
        self, client, help_scene, guild, mock_discord_rest, monkeypatch
    ):
        # Every other runner hasn't linked Discord, and can't take room from those who have.
        runners = [
            discord_help.Runner(n, f"Runner {n}", 10**17 + n if n % 2 else None) for n in range(200)
        ]
        monkeypatch.setattr("app.core.discord.help.runners_for", lambda *_: runners)

        async def unpinnable(channel_id, message_id):
            raise OSError("Discord is down")

        # The pings matter more than the pin, so a failed pin doesn't hold them back.
        mock_discord_rest.pin_message = unpinnable
        _request_help(client, "other")
        post = _only_post(guild)
        thread = int(post["id"])
        starter = _starter(mock_discord_rest, post)
        assert "**Zone runners:** 200, too many to list here" in _text(starter)
        assert _text(starter).endswith("Two AA, please.")
        assert starter["allowed_mentions"]["users"] == [REQUESTER]
        pings = list(mock_discord_rest.posted[thread].values())[-1]
        assert pings["content"].startswith(f"**Zone runners:** <@{10**17 + 1}>")
        assert len(pings["content"]) <= 2000
        assert pings["content"].count("<@") == 90
        assert len(pings["allowed_mentions"]["users"]) == 100

    def test_the_requester_hears_when_the_runners_couldnt_be_pinged(
        self, client, help_scene, guild, mock_discord_rest, monkeypatch
    ):
        runners = [discord_help.Runner(n, None, 10**17 + n) for n in range(200)]
        monkeypatch.setattr("app.core.discord.help.runners_for", lambda *_: runners)

        async def unsendable(channel_id, payload):
            raise OSError("Discord is down")

        mock_discord_rest.send_message = unsendable
        _request_help(client, "other")
        thread = int(_only_post(guild)["id"])
        assert _last_reply(mock_discord_rest, "form-token")["content"] == (
            f"Posted: <#{thread}>. {interactions.UNPINGED}"
        )

    def test_resolve_and_reopen(self, client, db, help_scene, guild, mock_discord_rest):
        _request_help(client, str(help_scene["event"].id))
        post = _only_post(guild)
        thread = int(post["id"])

        res = _post(client, _post_click(discord_help.RESOLVE_BUTTON, STRANGER, thread))
        assert "Only the original poster" in _content(res)
        res = _post(client, _post_click(discord_help.RESOLVE_BUTTON, REQUESTER, thread))
        assert res.json() == {"type": 6}
        assert post["archived"] is False
        assert _tag_names(guild, post) == {"Resolved"}
        starter = _starter(mock_discord_rest, post)
        [reopen] = _buttons(starter)
        assert reopen["custom_id"] == discord_help.REOPEN_BUTTON
        assert _text(starter).startswith("### [Resolved] Circuit Lab C")
        assert starter["components"][0]["accent_color"] == discord_help.RESOLVED_COLOR
        assert starter["allowed_mentions"] == {"parse": []}
        assert db.query(DiscordHelpRequest).one().resolved_at is not None
        assert _last_message(mock_discord_rest, thread) == (
            f"<@{REQUESTER}> marked this request resolved. The original poster, the zone "
            f"runners, or staff can run </reopen:{COMMAND_IDS['reopen']}> here to reopen it."
        )

        post["archived"] = True  # Discord archived it after a quiet stretch.
        _post(client, _post_click(discord_help.REOPEN_BUTTON, ZONE_A_RUNNER, thread))
        assert post["archived"] is False
        assert _tag_names(guild, post) == {"Urgent"}
        assert db.query(DiscordHelpRequest).one().resolved_at is None
        assert _last_message(mock_discord_rest, thread) == (
            f"<@{ZONE_A_RUNNER}> reopened this request."
        )

    def test_the_status_line_goes_out_when_the_post_cant_be_redrawn(
        self, client, help_scene, guild, mock_discord_rest
    ):
        _request_help(client, str(help_scene["event"].id))
        thread = int(_only_post(guild)["id"])

        async def uneditable(channel_id, message_id, payload):
            raise OSError("Discord is down")

        mock_discord_rest.edit_message = uneditable
        _post(client, _post_click(discord_help.RESOLVE_BUTTON, REQUESTER, thread))
        assert _last_message(mock_discord_rest, thread).startswith(
            f"<@{REQUESTER}> marked this request resolved."
        )

    def test_a_redraw_keeps_staffs_own_tags(self, client, help_scene, guild):
        _request_help(client, str(help_scene["event"].id))
        post = _only_post(guild)
        forum = guild.channel("help", GUILD_FORUM)
        forum["available_tags"].append({"id": "999", "name": "Needs supplies"})
        post["applied_tags"].append("999")
        _post(client, _post_click(discord_help.RESOLVE_BUTTON, REQUESTER, int(post["id"])))
        assert _tag_names(guild, post) == {"Needs supplies", "Resolved"}

    def test_a_redraw_keeps_five_staff_tags_when_lobots_dont_fit(self, client, help_scene, guild):
        _request_help(client, str(help_scene["event"].id))
        post = _only_post(guild)
        forum = guild.channel("help", GUILD_FORUM)
        forum["available_tags"] = [{"id": str(900 + n), "name": f"Staff {n}"} for n in range(5)]
        post["applied_tags"] = [t["id"] for t in forum["available_tags"]]
        _post(client, _post_click(discord_help.RESOLVE_BUTTON, REQUESTER, int(post["id"])))
        assert _tag_names(guild, post) == {f"Staff {n}" for n in range(5)}

    def test_reopen_command(self, client, db, help_scene, guild, mock_discord_rest):
        _request_help(client, str(help_scene["event"].id))
        post = _only_post(guild)
        thread = int(post["id"])
        assert _content(_post(client, _in_post("reopen", REQUESTER, thread))) == (
            "This request is already open."
        )
        _post(client, _post_click(discord_help.RESOLVE_BUTTON, REQUESTER, thread))
        assert "Only the original poster" in _content(
            _post(client, _in_post("reopen", STRANGER, thread))
        )

        assert _content(_post(client, _in_post("reopen", REQUESTER, thread))) == "Reopened."
        assert _tag_names(guild, post) == {"Urgent"}
        [resolve, _edit] = _buttons(_starter(mock_discord_rest, post))
        assert resolve["custom_id"] == discord_help.RESOLVE_BUTTON
        assert db.query(DiscordHelpRequest).one().resolved_at is None

    @pytest.mark.parametrize("name", ["reopen", "resolve", "edit"])
    def test_post_commands_outside_a_request_are_refused(self, client, help_scene, guild, name):
        general = int(guild.channel("general")["id"])
        forum = guild.channel("help", GUILD_FORUM)["id"]
        assert _content(_post(client, _in_post(name, REQUESTER, general))) == (
            f"Run </{name}:{COMMAND_IDS[name]}> in a help request's post in <#{forum}>."
        )

    def test_resolve_and_edit_commands(self, client, db, help_scene, guild):
        _request_help(client, "other")
        thread = int(_only_post(guild)["id"])
        edit = _post(client, _in_post("edit", REQUESTER, thread)).json()
        assert edit["type"] == 9
        assert edit["data"]["custom_id"].startswith(discord_help.EDIT_FORM)
        assert "Only the original poster, or staff" in _content(
            _post(client, _in_post("edit", ZONE_A_RUNNER, thread))
        )
        assert "Only the original poster" in _content(
            _post(client, _in_post("resolve", STRANGER, thread))
        )

        assert _content(_post(client, _in_post("resolve", ZONE_A_RUNNER, thread))) == "Resolved."
        assert _tag_names(guild, _only_post(guild)) == {"Resolved"}
        assert db.query(DiscordHelpRequest).one().resolved_at is not None
        assert _content(_post(client, _in_post("resolve", REQUESTER, thread))) == (
            "This request is already resolved."
        )
        assert _content(_post(client, _in_post("edit", REQUESTER, thread))) == (
            "Reopen this request before editing it."
        )

    def test_request_command_opens_the_form_anywhere(self, client, db, help_scene, link, guild):
        general = guild.channel("general")["id"]
        res = _post(client, _in_post("request", REQUESTER, general))
        assert res.json()["type"] == 9
        assert res.json()["data"]["custom_id"] == discord_help.NEW_FORM
        assert _content(_post(client, _in_post("request", "7777", general))) == (
            "Link your NEXUS account first."
        )

        db.query(DiscordManagedChannel).filter_by(link_id=link.id, key=HELP_KEY).update(
            {"archived": True}
        )
        db.commit()
        assert _content(_post(client, _in_post("request", REQUESTER, general))) == (
            "#help isn't set up in this server yet."
        )

    def test_the_guide_posts_title_is_refused(self, client, help_scene, guild):
        values = {
            "urgency": "urgent",
            "event": "other",
            "title": f"  {discord_help.GUIDE_TITLE} ",
            "details": "Hi.",
        }
        res = _post(client, _form(discord_help.NEW_FORM, REQUESTER, values))
        assert _content(res) == "Pick a different title."
        assert _requests(guild) == []

    def test_a_click_repairs_a_post_that_missed_an_update(
        self, client, db, help_scene, guild, mock_discord_rest
    ):
        _request_help(client, "other")
        post = _only_post(guild)
        thread = int(post["id"])
        db.query(DiscordHelpRequest).one().resolved_at = utcnow()
        db.commit()

        _post(client, _post_click(discord_help.RESOLVE_BUTTON, REQUESTER, thread))
        assert _tag_names(guild, post) == {"Resolved"}
        [reopen] = _buttons(_starter(mock_discord_rest, post))
        assert reopen["custom_id"] == discord_help.REOPEN_BUTTON
        # Only the first message and the pin notice.
        assert [m.get("type") for m in mock_discord_rest.posted[thread].values()] == [None, 6]

    def test_an_edit_finishing_after_a_resolve_keeps_it_resolved(
        self, client, db, help_scene, guild, mock_discord_rest
    ):
        _request_help(client, "other")
        post = _only_post(guild)
        request = db.query(DiscordHelpRequest).one()
        request.resolved_at = utcnow()
        db.commit()
        update = interactions._update_help_post(request.id, int(post["id"]), None, "form-token")
        asyncio.run(update)
        assert _tag_names(guild, post) == {"Resolved"}

    def test_a_redraw_that_read_the_row_first_cant_draw_over_a_later_one(
        self, client, db, help_scene, guild, mock_discord_rest
    ):
        _request_help(client, "other")
        post = _only_post(guild)
        thread = int(post["id"])
        request_id = db.query(DiscordHelpRequest).one().id
        channel = mock_discord_rest.channel

        async def race():
            entered, gate = asyncio.Event(), asyncio.Event()

            async def held(channel_id):
                # Only the first redraw waits, after it has read the row as open.
                if not entered.is_set():
                    entered.set()
                    await gate.wait()
                return await channel(channel_id)

            mock_discord_rest.channel = held
            first = asyncio.create_task(interactions._show_post(request_id, thread))
            await entered.wait()
            db.query(DiscordHelpRequest).one().resolved_at = utcnow()
            db.commit()
            second = asyncio.create_task(interactions._show_post(request_id, thread))
            # Without the lock this task finishes first; with it, it waits on the lock.
            await asyncio.wait({second}, timeout=1)
            gate.set()
            await asyncio.gather(first, second)

        asyncio.run(race())
        assert _tag_names(guild, post) == {"Resolved"}
        [reopen] = _buttons(_starter(mock_discord_rest, post))
        assert reopen["custom_id"] == discord_help.REOPEN_BUTTON

    def test_staff_can_resolve(self, client, db, help_scene, guild):
        _request_help(client, "other")
        thread = int(_only_post(guild)["id"])
        click = _post_click(discord_help.RESOLVE_BUTTON, STRANGER, thread, MANAGE_THREADS)
        assert _post(client, click).json() == {"type": 6}
        assert db.query(DiscordHelpRequest).one().resolved_at is not None

    def test_edit_fills_in_the_form_and_saves_without_pinging(
        self, client, db, help_scene, guild, mock_discord_rest
    ):
        event_id = str(help_scene["event"].id)
        _request_help(client, event_id)
        post = _only_post(guild)
        thread = int(post["id"])

        res = _post(client, _post_click(discord_help.EDIT_BUTTON, ZONE_A_RUNNER, thread))
        assert "Only the original poster, or staff" in _content(res)
        res = _post(client, _post_click(discord_help.EDIT_BUTTON, REQUESTER, thread))
        form_id = res.json()["data"]["custom_id"]
        urgency, event, title, details = res.json()["data"]["components"]
        assert [o["value"] for o in urgency["component"]["options"] if o["default"]] == ["urgent"]
        assert [o["value"] for o in event["component"]["options"] if o["default"]] == [event_id]
        assert title["component"]["value"] == "Need batteries"

        values = {
            "urgency": "semi-urgent",
            "event": event_id,
            "title": "Need AA batteries",
            "details": "Four, actually.",
        }
        form = _form(form_id, REQUESTER, values, thread)
        assert _post(client, form).json()["type"] == 5
        assert post["name"] == "[Circuit Lab C] Need AA batteries"
        assert _tag_names(guild, post) == {"Semi-urgent"}
        starter = _starter(mock_discord_rest, post)
        assert _text(starter).startswith("### [Semi-urgent] Circuit Lab C")
        assert _text(starter).endswith("Four, actually.")
        assert starter["allowed_mentions"] == {"parse": []}
        request = db.query(DiscordHelpRequest).one()
        assert (request.urgency, request.title) == ("semi-urgent", "Need AA batteries")
        assert _last_reply(mock_discord_rest, "form-token")["content"] == "Saved."
        # Someone else's form after the edit has a new id, so no draft from before it applies.
        click = _post_click(discord_help.EDIT_BUTTON, STRANGER, thread, MANAGE_THREADS)
        refilled = _post(client, click).json()["data"]
        assert refilled["custom_id"] != form_id
        assert refilled["components"][2]["component"]["value"] == "Need AA batteries"
        # The same event pings no one again.
        # Only the first message and the pin notice.
        assert [m.get("type") for m in mock_discord_rest.posted[thread].values()] == [None, 6]

        stale = _form(form_id, REQUESTER, {**values, "urgency": "urgent"}, thread)
        assert _content(_post(client, stale)) == (
            "This request changed since you opened the form. Open it again."
        )
        assert db.query(DiscordHelpRequest).one().urgency == "semi-urgent"

    def test_a_move_to_another_zone_pings_its_runners(
        self, client, help_scene, guild, mock_discord_rest
    ):
        _request_help(client, str(help_scene["event"].id))
        thread = int(_only_post(guild)["id"])
        _move(client, thread, "other")
        pings = list(mock_discord_rest.posted[thread].values())[-1]
        assert pings["content"] == (
            f"This request is now about **Other**. Zone runners: <@{ZONE_A_RUNNER}> "
            f"<@{ZONE_B_RUNNER}>"
        )
        assert pings["allowed_mentions"] == {"parse": [], "users": [ZONE_A_RUNNER, ZONE_B_RUNNER]}

        # Other pinged every runner, so moving back only says so.
        _move(client, thread, str(help_scene["event"].id))
        assert _last_reply(mock_discord_rest, "form-token")["content"] == "Saved."
        moved = list(mock_discord_rest.posted[thread].values())[-1]
        assert moved["content"] == "This request is now about **Circuit Lab C**."
        assert moved["allowed_mentions"] == {"parse": []}

    def test_a_move_within_a_zone_pings_no_one(
        self, client, help_scene, guild, mock_discord_rest, monkeypatch
    ):
        _request_help(client, str(help_scene["event"].id))
        thread = int(_only_post(guild)["id"])
        monkeypatch.setattr("app.core.discord.help.pinged_zone", lambda *_: 1)
        _move(client, thread, "other")
        assert _last_reply(mock_discord_rest, "form-token")["content"] == "Saved."
        moved = list(mock_discord_rest.posted[thread].values())[-1]
        assert moved["content"] == "This request is now about **Other**."
        assert moved["allowed_mentions"] == {"parse": []}

    def test_moves_that_ping_have_a_cooldown(self, client, help_scene, guild, mock_discord_rest):
        _request_help(client, str(help_scene["event"].id))
        thread = int(_only_post(guild)["id"])
        _move(client, thread, "other")
        _move(client, thread, str(help_scene["event"].id))
        res = _move(client, thread, "other")
        assert _content(res).startswith("You just moved a request.")
        assert _only_post(guild)["name"].startswith("[Circuit Lab C]")

    def test_a_move_pings_its_runners_even_when_the_post_cant_be_redrawn(
        self, client, help_scene, guild, mock_discord_rest
    ):
        _request_help(client, str(help_scene["event"].id))
        thread = int(_only_post(guild)["id"])

        async def uneditable(channel_id, message_id, payload):
            raise OSError("Discord is down")

        mock_discord_rest.edit_message = uneditable
        _move(client, thread, "other")
        pings = list(mock_discord_rest.posted[thread].values())[-1]
        assert pings["allowed_mentions"] == {"parse": [], "users": [ZONE_A_RUNNER, ZONE_B_RUNNER]}
        assert _last_reply(mock_discord_rest, "form-token")["content"] == (
            "lobot couldn't update your post. Try again."
        )

    def test_the_edit_form_keeps_to_25_events(
        self, client, db, help_scene, guild, td_tournament, track_id, monkeypatch
    ):
        _request_help(client, str(help_scene["event"].id))
        thread = int(_only_post(guild)["id"])
        anatomy = TournamentEvent(tournament_id=td_tournament.id, name="Anatomy", division="C")
        db.add(anatomy)
        db.flush()
        db.add(TournamentEventTrack(tournament_event_id=anatomy.id, track_id=track_id))
        requester = help_scene["people"][REQUESTER]
        membership = db.query(TournamentMembership).filter_by(user_id=requester.id).one()
        _assign(db, membership, "Volunteer", track_id, tournament_event_id=anatomy.id)
        db.commit()
        # Anatomy sorts first, so with room for one event the request's own is left out.
        monkeypatch.setattr("app.core.discord.help.MAX_EVENTS", 1)

        res = _post(client, _post_click(discord_help.EDIT_BUTTON, REQUESTER, thread))
        event = res.json()["data"]["components"][1]["component"]
        assert [o["label"] for o in event["options"]] == ["Circuit Lab C", "Other"]

    def test_a_held_rename_happens_later_with_the_latest_title(
        self, client, db, help_scene, guild, mock_discord_rest, monkeypatch
    ):
        _request_help(client, "other")
        post = _only_post(guild)
        thread = int(post["id"])
        mock_discord_rest.rename_waits[thread] = 290
        waits = []

        async def wait_out(seconds):
            waits.append(seconds)
            # Another edit lands during the wait, and then Discord allows renames again.
            db.query(DiscordHelpRequest).update({"title": "Newest"})
            db.commit()
            del mock_discord_rest.rename_waits[thread]

        monkeypatch.setattr("app.core.discord.interactions.sleep", wait_out)
        values = {"urgency": "urgent", "event": "other", "title": "New", "details": "Same."}
        _post(client, _form(_edit_form_id(client, thread), REQUESTER, values, thread))
        assert _last_reply(mock_discord_rest, "form-token")["content"] == (
            "Saved. Discord limits how often a post can be renamed, so the new title shows in "
            "about 5 minutes."
        )
        assert waits == [290]
        assert post["name"] == "Newest"

    def test_a_resolve_waits_out_a_held_rename(
        self, client, help_scene, guild, mock_discord_rest, monkeypatch
    ):
        _request_help(client, "other")
        post = _only_post(guild)
        thread = int(post["id"])
        # As after a restart dropped an edit's held rename.
        post["name"] = "Older"
        mock_discord_rest.rename_waits[thread] = 290
        waits = []

        async def wait_out(seconds):
            waits.append(seconds)
            del mock_discord_rest.rename_waits[thread]

        monkeypatch.setattr("app.core.discord.interactions.sleep", wait_out)
        _post(client, _post_click(discord_help.RESOLVE_BUTTON, REQUESTER, thread))
        assert waits == [290]
        assert post["name"] == "Need batteries"

    def test_a_late_rename_cant_undo_a_newer_title(
        self, client, db, help_scene, guild, mock_discord_rest, monkeypatch
    ):
        _request_help(client, "other")
        post = _only_post(guild)
        thread = int(post["id"])
        request_id = db.query(DiscordHelpRequest).one().id
        db.query(DiscordHelpRequest).update({"title": "Older"})
        db.commit()
        channel = mock_discord_rest.channel

        async def no_wait(seconds):
            pass

        monkeypatch.setattr("app.core.discord.interactions.sleep", no_wait)

        async def race():
            entered, gate = asyncio.Event(), asyncio.Event()

            async def held(channel_id):
                # Only the held rename waits, after it has read "Older".
                if not entered.is_set():
                    entered.set()
                    await gate.wait()
                return await channel(channel_id)

            mock_discord_rest.channel = held
            rename = asyncio.create_task(interactions._rename_later(request_id, thread, 1))
            await entered.wait()
            db.query(DiscordHelpRequest).update({"title": "Newer"})
            db.commit()
            redraw = asyncio.create_task(interactions._show_post(request_id, thread))
            # Without the lock this task finishes first; with it, it waits on the lock.
            await asyncio.wait({redraw}, timeout=1)
            gate.set()
            await asyncio.gather(rename, redraw)

        asyncio.run(race())
        assert post["name"] == "Newer"

    def test_one_held_rename_waits_per_post(
        self, client, help_scene, guild, mock_discord_rest, monkeypatch
    ):
        _request_help(client, "other")
        post = _only_post(guild)
        thread = int(post["id"])
        mock_discord_rest.rename_waits[thread] = 290
        monkeypatch.setattr("app.core.discord.interactions._renames_pending", {thread})

        waits = []

        async def wait_out(seconds):
            waits.append(seconds)
            del mock_discord_rest.rename_waits[thread]

        monkeypatch.setattr("app.core.discord.interactions.sleep", wait_out)
        values = {"urgency": "urgent", "event": "other", "title": "New", "details": "Same."}
        _post(client, _form(_edit_form_id(client, thread), REQUESTER, values, thread))
        # The rename already waiting renames the post when it wakes; this edit adds no other.
        assert waits == []
        assert post["name"] == "Need batteries"

    def test_a_resolved_request_must_be_reopened_to_edit(self, client, help_scene, guild):
        _request_help(client, "other")
        thread = int(_only_post(guild)["id"])
        _post(client, _post_click(discord_help.RESOLVE_BUTTON, REQUESTER, thread))
        res = _post(client, _post_click(discord_help.EDIT_BUTTON, REQUESTER, thread))
        assert _content(res) == "Reopen this request before editing it."
