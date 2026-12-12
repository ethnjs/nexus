"""An in-memory Discord server with DiscordRest's interface. The autouse `mock_discord_rest`
fixture installs it, so no test reaches Discord. Data is shaped like Discord's JSON, ids as
strings included, because the code under test parses it the same way."""

import itertools
from typing import Any, NoReturn
from unittest.mock import Mock

import discord

from app.services.discord.commands import COMMANDS
from app.services.discord.permissions import ADMINISTRATOR, CHANGE_NICKNAME, VIEW_CHANNEL
from app.services.discord.rest import GUILD_CATEGORY, GUILD_TEXT, PINNED_THREAD

BOT_USER_ID = 900
# lobot's registered commands, as Discord numbers them.
COMMAND_IDS = {c["name"]: 9000 + n for n, c in enumerate(COMMANDS)}


class FakeGuild:
    def __init__(self, guild_id: int, owner_id: int, ids: itertools.count) -> None:
        self.id = guild_id
        self.name = "Server"
        self.owner_id = owner_id
        self._ids = ids
        self.roles: dict[int, dict[str, Any]] = {
            guild_id: {
                "id": str(guild_id),
                "name": "@everyone",
                "permissions": str(VIEW_CHANNEL | 1 << 11 | CHANGE_NICKNAME),
                "position": 0,
                "managed": False,
            }
        }
        self.channels: dict[int, dict[str, Any]] = {}
        # Forum posts. Discord lists threads apart from channels.
        self.threads: dict[int, dict[str, Any]] = {}
        self.members: dict[int, list[int]] = {}
        self.nicks: dict[int, str | None] = {}
        # Nicknames Discord answers with 400, as AutoMod's member-profile rule does.
        self.refused_nicks: set[str] = set()
        self.bots: set[int] = {BOT_USER_ID}
        # Like a new server that Discord never gave distinct role positions: every role sits at
        # position 1 and creates don't shift anything.
        self.tied_positions = False
        self.bot_role = self.add_role("NEXUS", ADMINISTRATOR, managed=True, top=True)
        self.members[BOT_USER_ID] = [self.bot_role]

    def next_id(self) -> int:
        return next(self._ids)

    def add_role(
        self, name: str, permissions: int = 0, *, managed: bool = False, top: bool = False
    ) -> int:
        """Adds a role at the bottom, where Discord puts new roles, or at the top, as if an admin
        dragged it above everything (the bot included)."""
        role_id = self.next_id()
        if top:
            position = max(int(r["position"]) for r in self.roles.values()) + 1
        else:
            position = 1
            for role in self.roles.values():
                if int(role["position"]) >= 1:
                    role["position"] = int(role["position"]) + 1
        self.roles[role_id] = {
            "id": str(role_id),
            "name": name,
            "permissions": str(permissions),
            "position": position,
            "managed": managed,
        }
        return role_id

    def add_channel(
        self,
        name: str,
        type: int = GUILD_TEXT,
        parent_id: int | None = None,
        overwrites: list[dict[str, Any]] | None = None,
    ) -> int:
        channel_id = self.next_id()
        self.channels[channel_id] = {
            "id": str(channel_id),
            "type": type,
            "name": name,
            "parent_id": str(parent_id) if parent_id else None,
            "position": len(self.channels),
            "permission_overwrites": overwrites or [],
        }
        return channel_id

    def join(
        self, user_id: int, *role_ids: int, bot: bool = False, nick: str | None = None
    ) -> None:
        self.members[user_id] = list(role_ids)
        self.nicks[user_id] = nick
        if bot:
            self.bots.add(user_id)

    def member_role_names(self, user_id: int) -> set[str]:
        return {self.roles[r]["name"] for r in self.members[user_id] if r in self.roles}

    def role(self, name: str) -> dict[str, Any]:
        [role] = [r for r in self.roles.values() if r["name"] == name]
        return role

    def channel(self, name: str, type: int | None = None) -> dict[str, Any]:
        matches = [
            c for c in self.channels.values() if c["name"] == name and type in (None, c["type"])
        ]
        assert len(matches) == 1, f"{len(matches)} channels named {name}"
        return matches[0]

    def overwrite(self, channel: dict[str, Any], target_id: int) -> tuple[int, int] | None:
        for o in channel["permission_overwrites"]:
            if int(o["id"]) == target_id:
                return int(o["allow"]), int(o["deny"])
        return None

    def ranked_ids(self) -> list[int]:
        """Top to bottom as Discord ranks them, @everyone left out: ties go to the lower id."""
        roles = (i for i in self.roles if i != self.id)
        return sorted(roles, key=lambda i: (-int(self.roles[i]["position"]), i))

    def roles_top_down(self) -> list[str]:
        return [r["name"] for r in sorted(self.roles.values(), key=lambda r: -int(r["position"]))]

    def category_names(self) -> list[str]:
        cats = [c for c in self.channels.values() if c["type"] == GUILD_CATEGORY]
        return [c["name"] for c in sorted(cats, key=lambda c: (c["position"], int(c["id"])))]

    def children(self, category: dict[str, Any] | None) -> list[str]:
        parent = category["id"] if category else None
        items = [
            c
            for c in self.channels.values()
            if c["parent_id"] == parent and c["type"] != GUILD_CATEGORY
        ]
        return [c["name"] for c in sorted(items, key=lambda c: (c["position"], int(c["id"])))]


def _member_json(guild: FakeGuild, user_id: int) -> dict[str, Any]:
    user: dict[str, Any] = {"id": str(user_id)}
    if user_id in guild.bots:
        user["bot"] = True
    return {
        "user": user,
        "roles": [str(r) for r in guild.members[user_id]],
        "nick": guild.nicks.get(user_id),
    }


def _require_room(guild: FakeGuild, parent_id: Any, channel_id: int | None = None) -> None:
    """Discord: "400 Bad Request (error code: 50035): Invalid Form Body. In parent-id: Maximum
    number of channels in category reached (50)"."""
    if parent_id is None:
        return
    children = [
        c for i, c in guild.channels.items() if c["parent_id"] == str(parent_id) and i != channel_id
    ]
    if len(children) >= 50:
        raise RuntimeError("Maximum number of channels in category reached (50)")


def _require_below_bot(guild: FakeGuild, role_id: int) -> None:
    """Discord: "403 Forbidden (error code: 50013): Missing Permissions"."""
    bot = guild.roles[guild.bot_role]
    role = guild.roles[role_id]
    if (int(role["position"]), -int(role["id"])) >= (int(bot["position"]), -int(bot["id"])):
        raise RuntimeError("Missing Permissions")


def _refuse(code: int, message: str) -> NoReturn:
    raise discord.HTTPException(
        Mock(status=400, reason="Bad Request"), {"code": code, "message": message}
    )


class FakeDiscord:
    def __init__(self) -> None:
        self._ids = itertools.count(10_000)
        self.servers: dict[int, FakeGuild] = {}
        self.posted: dict[int, dict[int, dict[str, Any]]] = {}
        self.writes: list[tuple[str, Any]] = []
        self.interaction_replies: list[tuple[str, dict[str, Any]]] = []
        self.left: list[int] = []
        self.bot_user_id = BOT_USER_ID
        # Channel id -> seconds Discord holds its renames for; those renames are refused.
        self.rename_waits: dict[int, float] = {}
        # Channel types Discord refuses to create.
        self.refused_types: set[int] = set()
        self.pins: set[tuple[int, int]] = set()

    def add_guild(self, guild_id: int, owner_id: int = 1, name: str = "Server") -> FakeGuild:
        guild = FakeGuild(guild_id, owner_id, self._ids)
        guild.name = name
        self.servers[guild_id] = guild
        return guild

    def _guild_of(self, channel_id: int) -> FakeGuild:
        for guild in self.servers.values():
            if channel_id in guild.channels or channel_id in guild.threads:
                return guild
        raise AssertionError(f"unknown channel {channel_id}")

    def _channel(self, channel_id: int) -> dict[str, Any]:
        guild = self._guild_of(channel_id)
        return guild.channels.get(channel_id) or guild.threads[channel_id]

    def _write(self, kind: str, detail: Any) -> None:
        self.writes.append((kind, detail))

    async def me(self) -> int:
        return BOT_USER_ID

    async def commands(self) -> list[dict[str, Any]]:
        return [{"id": str(i), "name": name} for name, i in COMMAND_IDS.items()]

    async def guilds(self) -> list[dict[str, Any]]:
        return [{"id": str(g.id), "name": g.name, "icon": None} for g in self.servers.values()]

    async def guild(self, guild_id: int) -> dict[str, Any]:
        guild = self.servers[guild_id]
        return {
            "id": str(guild_id),
            "owner_id": str(guild.owner_id),
            "roles": [dict(r) for r in guild.roles.values()],
        }

    async def channels(self, guild_id: int) -> list[dict[str, Any]]:
        return [
            {**c, "permission_overwrites": [dict(o) for o in c["permission_overwrites"]]}
            for c in self.servers[guild_id].channels.values()
        ]

    async def member(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        guild = self.servers[guild_id]
        if user_id not in guild.members:
            return None
        return _member_json(guild, user_id)

    async def members(
        self, guild_id: int, *, after: int = 0, limit: int = 1000
    ) -> list[dict[str, Any]]:
        guild = self.servers[guild_id]
        ids = sorted(i for i in guild.members if i > after)[:limit]
        self._write("list_members", after)
        return [_member_json(guild, i) for i in ids]

    async def add_member_role(self, guild_id: int, user_id: int, role_id: int) -> None:
        guild = self.servers[guild_id]
        if user_id not in guild.members or role_id not in guild.roles:
            return
        _require_below_bot(guild, role_id)
        if role_id not in guild.members[user_id]:
            guild.members[user_id].append(role_id)
        self._write("add_member_role", (user_id, guild.roles[role_id]["name"]))

    async def remove_member_role(self, guild_id: int, user_id: int, role_id: int) -> None:
        guild = self.servers[guild_id]
        _require_below_bot(guild, role_id)
        if role_id in guild.members.get(user_id, []):
            guild.members[user_id].remove(role_id)
        self._write("remove_member_role", (user_id, guild.roles[role_id]["name"]))

    async def edit_member_nick(self, guild_id: int, user_id: int, nick: str) -> bool:
        guild = self.servers[guild_id]
        if user_id == guild.owner_id:
            raise RuntimeError("Missing Permissions")
        for role_id in guild.members[user_id]:
            _require_below_bot(guild, role_id)
        if nick in guild.refused_nicks:
            return False
        guild.nicks[user_id] = nick
        self._write("edit_member_nick", (user_id, nick))
        return True

    async def leave_guild(self, guild_id: int) -> None:
        self.left.append(guild_id)
        self._write("leave_guild", guild_id)

    async def delete_channel(self, channel_id: int) -> None:
        guild = self._guild_of(channel_id)
        channel = guild.channels.pop(channel_id, None) or guild.threads.pop(channel_id)
        self.posted.pop(channel_id, None)
        for child in guild.channels.values():
            if child.get("parent_id") == str(channel_id):
                child["parent_id"] = None
        self._write("delete_channel", channel["name"])

    async def delete_role(self, guild_id: int, role_id: int) -> None:
        guild = self.servers[guild_id]
        role = guild.roles.pop(role_id, None)
        for roles in guild.members.values():
            if role_id in roles:
                roles.remove(role_id)
        for channel in guild.channels.values():
            channel["permission_overwrites"] = [
                o for o in channel["permission_overwrites"] if int(o["id"]) != role_id
            ]
        self._write("delete_role", role["name"] if role else role_id)

    async def create_role(
        self, guild_id: int, *, name: str, permissions: int, hoist: bool = False
    ) -> dict[str, Any]:
        guild = self.servers[guild_id]
        for role in guild.roles.values():
            if int(role["position"]) >= 1 and not guild.tied_positions:
                role["position"] = int(role["position"]) + 1
        role_id = guild.next_id()
        guild.roles[role_id] = {
            "id": str(role_id),
            "name": name,
            "permissions": str(permissions),
            "position": 1,
            "managed": False,
            "hoist": hoist,
        }
        self._write("create_role", name)
        return dict(guild.roles[role_id])

    async def edit_role(self, guild_id: int, role_id: int, **fields: Any) -> dict[str, Any]:
        role = self.servers[guild_id].roles[role_id]
        if "permissions" in fields:
            fields["permissions"] = str(fields["permissions"])
        role.update(fields)
        self._write("edit_role", (role["name"], sorted(fields)))
        return dict(role)

    async def move_roles(self, guild_id: int, positions: list[dict[str, Any]]) -> None:
        """Discord takes any numbers, the bot's own role and roles above it included, as long as
        nothing from the top down to the bot's role changes rank. Otherwise: "400 Bad Request
        (error code: 50013): Missing Permissions"."""
        guild = self.servers[guild_id]
        before = guild.ranked_ids()
        top = before[: before.index(guild.bot_role) + 1]
        moved = {int(entry["id"]): entry["position"] for entry in positions}
        after = sorted(before, key=lambda i: (-int(moved.get(i, guild.roles[i]["position"])), i))
        if after[: len(top)] != top:
            raise RuntimeError("Missing Permissions")
        for role_id, position in moved.items():
            guild.roles[role_id]["position"] = position
        self._write("move_roles", len(positions))

    async def channel(self, channel_id: int) -> dict[str, Any] | None:
        try:
            return dict(self._channel(channel_id))
        except AssertionError:
            return None

    async def active_threads(self, guild_id: int) -> list[dict[str, Any]]:
        return [dict(t) for t in self.servers[guild_id].threads.values() if not t["archived"]]

    async def create_forum_post(self, forum_id: int, **fields: Any) -> dict[str, Any]:
        guild = self._guild_of(forum_id)
        thread_id = guild.next_id()
        guild.threads[thread_id] = {
            "id": str(thread_id),
            "name": fields["name"],
            "parent_id": str(forum_id),
            "owner_id": str(BOT_USER_ID),
            "flags": 0,
            "applied_tags": list(fields.get("applied_tags", [])),
            "archived": False,
            "rate_limit_per_user": fields.get("rate_limit_per_user", 0),
        }
        message = {"id": str(thread_id), "author": {"id": str(BOT_USER_ID)}, **fields["message"]}
        self.posted.setdefault(thread_id, {})[thread_id] = message
        self._write("create_forum_post", fields["name"])
        return dict(guild.threads[thread_id])

    async def pin_message(self, channel_id: int, message_id: int) -> None:
        self.pins.add((channel_id, message_id))
        if channel_id == message_id:
            # Discord's "pinned a message" notice, sent as lobot, when a post's first is pinned.
            self.add_message(channel_id, BOT_USER_ID, type=6)
        self._write("pin_message", channel_id)

    async def create_channel(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        if fields["type"] in self.refused_types:
            _refuse(50024, "Refused")
        guild = self.servers[guild_id]
        _require_room(guild, fields.get("parent_id"))
        channel_id = guild.add_channel(
            fields["name"],
            fields["type"],
            int(fields["parent_id"]) if fields.get("parent_id") else None,
            [dict(o) for o in fields.get("permission_overwrites", [])],
        )
        if "position" in fields:
            guild.channels[channel_id]["position"] = fields["position"]
        self._write("create_channel", fields["name"])
        return dict(guild.channels[channel_id])

    async def edit_channel(self, channel_id: int, **fields: Any) -> dict[str, Any]:
        guild = self._guild_of(channel_id)
        channel = self._channel(channel_id)
        if channel.get("archived") and fields.get("archived") is not False:
            _refuse(50083, "Thread is archived")
        if len(fields.get("available_tags", [])) > 20:
            _refuse(30048, "Maximum number of tags in a forum channel has been reached")
        if fields.get("flags", 0) & PINNED_THREAD and any(
            t["parent_id"] == channel["parent_id"] and t["flags"] & PINNED_THREAD
            for t in guild.threads.values()
            if t is not channel
        ):
            _refuse(30047, "Maximum number of pinned threads in a forum channel has been reached")
        if "available_tags" in fields:
            fields["available_tags"] = [
                {"id": str(guild.next_id()), **t} if "id" not in t else dict(t)
                for t in fields["available_tags"]
            ]
        if fields.get("parent_id") not in (None, channel["parent_id"]):
            _require_room(guild, fields["parent_id"], channel_id)
        if "permission_overwrites" in fields:
            fields["permission_overwrites"] = [dict(o) for o in fields["permission_overwrites"]]
        channel.update(fields)
        self._write("edit_channel", (channel["name"], sorted(fields)))
        return dict(channel)

    async def rename_channel(self, channel_id: int, name: str) -> float | None:
        if channel_id in self.rename_waits:
            return self.rename_waits[channel_id]
        channel = self._channel(channel_id)
        self._write("rename_channel", (channel["name"], name))
        channel["name"] = name
        return None

    async def move_channels(self, guild_id: int, positions: list[dict[str, Any]]) -> None:
        guild = self.servers[guild_id]
        for entry in positions:
            guild.channels[int(entry["id"])]["position"] = entry["position"]
        self._write("move_channels", len(positions))

    async def put_overwrite(
        self, channel_id: int, target_id: int, *, allow: int, deny: int, type: int
    ) -> None:
        channel = self._guild_of(channel_id).channels[channel_id]
        channel["permission_overwrites"] = [
            o for o in channel["permission_overwrites"] if int(o["id"]) != target_id
        ] + [{"id": str(target_id), "type": type, "allow": str(allow), "deny": str(deny)}]
        self._write("put_overwrite", (channel["name"], target_id))

    async def delete_overwrite(self, channel_id: int, target_id: int) -> None:
        channel = self._guild_of(channel_id).channels[channel_id]
        channel["permission_overwrites"] = [
            o for o in channel["permission_overwrites"] if int(o["id"]) != target_id
        ]
        self._write("delete_overwrite", (channel["name"], target_id))

    def add_message(self, channel_id: int, author_id: int, **fields: Any) -> int:
        """A message sent without going through lobot, as by a member."""
        message_id = next(self._ids)
        self.posted.setdefault(channel_id, {})[message_id] = {
            "id": str(message_id),
            "author": {"id": str(author_id)},
            **fields,
        }
        return message_id

    async def message(self, channel_id: int, message_id: int) -> dict[str, Any] | None:
        return self.posted.get(channel_id, {}).get(message_id)

    async def send_message(self, channel_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        message_id = next(self._ids)
        message = {"id": str(message_id), "author": {"id": str(BOT_USER_ID)}, **payload}
        self.posted.setdefault(channel_id, {})[message_id] = message
        self._write("send_message", channel_id)
        return message

    async def messages(self, channel_id: int, limit: int = 50) -> list[dict[str, Any]]:
        return list(reversed(self.posted.get(channel_id, {}).values()))[:limit]

    async def edit_message(
        self, channel_id: int, message_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        message = self.posted[channel_id][message_id]
        message.update(payload)
        self._write("edit_message", channel_id)
        return message

    async def edit_interaction_reply(self, token: str, payload: dict[str, Any]) -> None:
        self.interaction_replies.append((token, payload))
