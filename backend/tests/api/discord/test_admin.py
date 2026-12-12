from datetime import timedelta

from app.models.discord import DiscordGuildLink
from app.models.models import TournamentTrack, utcnow
from tests.conftest import login

URL = "/admin/discord/servers/"


def _link(db, tournament, guild_id: int, **fields) -> DiscordGuildLink:
    track = TournamentTrack(tournament_id=tournament.id, name=f"Track {guild_id}")
    db.add(track)
    db.flush()
    link = DiscordGuildLink(
        tournament_id=tournament.id, track_id=track.id, guild_id=guild_id, **fields
    )
    db.add(link)
    db.commit()
    return link


def test_lists_linked_then_unlinked_servers(
    client, db, admin_user, td_tournament, discord_on, mock_discord_rest
):
    now = utcnow()
    _link(db, td_tournament, 1, guild_name="Old name", built_at=now, sync_started_at=now)
    _link(db, td_tournament, 2, guild_name="Gone", bot_removed_at=now)
    _link(
        db,
        td_tournament,
        3,
        last_build_status="running",
        last_build_at=now - timedelta(minutes=5),
        sync_started_at=now - timedelta(minutes=5),
    )
    mock_discord_rest.add_guild(1, name="Renamed")
    mock_discord_rest.add_guild(3, name="Stalled")
    mock_discord_rest.add_guild(9, name="Stray")

    login(client, "admin@test.com", "adminpass")
    body = client.get(URL).json()

    assert body["discord_enabled"] is True
    assert body["discord_unreachable"] is False
    servers = {s["guild_id"]: s for s in body["servers"]}
    assert [s["guild_id"] for s in body["servers"]][-1] == "9"
    assert servers["1"]["name"] == "Renamed"
    assert servers["1"]["in_server"] is True
    assert servers["1"]["link"]["tournament_name"] == td_tournament.name
    assert servers["1"]["link"]["sync_running"] is True
    assert servers["2"]["name"] == "Gone"
    assert servers["2"]["in_server"] is False
    # Claims silent past the stale limit aren't running.
    assert servers["3"]["link"]["build_running"] is False
    assert servers["3"]["link"]["sync_running"] is False
    assert servers["9"] == {
        "guild_id": "9",
        "name": "Stray",
        "icon_url": None,
        "in_server": True,
        "link": None,
    }


def test_lists_stored_links_when_discord_is_off_or_unreachable(
    client, db, admin_user, td_tournament, mock_discord_rest, monkeypatch
):
    _link(db, td_tournament, 1, guild_name="Stored")
    mock_discord_rest.add_guild(9, name="Stray")
    login(client, "admin@test.com", "adminpass")

    off = client.get(URL).json()
    assert (off["discord_enabled"], off["discord_unreachable"]) == (False, False)
    assert [(s["name"], s["in_server"]) for s in off["servers"]] == [("Stored", None)]

    async def unreachable():
        raise OSError("no route to Discord")

    monkeypatch.setattr(mock_discord_rest, "guilds", unreachable)
    from app.core.discord.deps import discord_is_enabled
    from app.main import app

    monkeypatch.setitem(app.dependency_overrides, discord_is_enabled, lambda: True)
    down = client.get(URL).json()
    assert (down["discord_enabled"], down["discord_unreachable"]) == (True, True)
    assert [(s["name"], s["in_server"]) for s in down["servers"]] == [("Stored", None)]


def test_requires_site_admin(client, td_user):
    login(client, "td@test.com", "tdpass")
    assert client.get(URL).status_code == 403
