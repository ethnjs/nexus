"""Building a server, and putting NEXUS's defaults back over admins' edits (/reset).

One routine does both. The planner compares the layout NEXUS wants (layout.py) with the
server's live state and returns a list of actions; the preview describes that list, and the
real run executes the same list. Every Discord id is saved the moment its object exists, so a
build that crashes or is redeployed picks up where it stopped when run again.

Action targets are keys, not ids: an action that needs an object created earlier in the same
run (a channel's category, an event role in its overwrites) resolves the key when it runs.
"""

import asyncio
import base64
import contextlib
import dataclasses
import functools
import hashlib
import logging
import math
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import count
from typing import Any, Literal

from sqlalchemy import ColumnElement, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.discord.help import GUIDE_SLOWMODE_SECONDS, GUIDE_TITLE, guide_post
from app.core.discord.help import GUIDELINES as HELP_GUIDELINES
from app.core.discord.help import TAGS as HELP_TAGS
from app.core.discord.layout import (
    CATEGORY_CAPACITY,
    FIXED_CHANNEL_KEYS,
    FORMAT_PLACES,
    HELP_KEY,
    INFORMATION_KEYS,
    OWNER_KEY,
    VERIFIED_KEY,
    ChannelSpec,
    FixedChannelSpec,
    Layout,
    LayoutEvent,
    LayoutRole,
    LayoutSettings,
    Occupancy,
    Place,
    RoleSpec,
    chunk_key,
    chunk_name,
    chunk_of,
    compute_layout,
    event_name_with_division,
    event_role_key,
)
from app.core.discord.links import NOT_IN_SERVER, mark_removed
from app.core.discord.marks import mark_full, mark_structure_later
from app.core.oauth import frontend_redirect
from app.core.tournament.zones import resolve_track_zones
from app.models.discord import DiscordGuildLink, DiscordManagedChannel, DiscordManagedRole
from app.models.models import (
    Event,
    EventCategory,
    TournamentBuilding,
    TournamentBuildingTrack,
    TournamentEvent,
    TournamentEventTrack,
    TournamentRole,
    TournamentRoom,
    TournamentZone,
    utcnow,
)
from app.services.discord import rest as discord_rest
from app.services.discord.permissions import (
    ADMINISTRATOR,
    EVERYONE_REVOKED,
    POSTING,
    SEND_MESSAGES,
    SEND_MESSAGES_IN_THREADS,
    STAFF_OVERWRITE,
    VERIFY_EVERYONE_ALLOW,
    VERIFY_EVERYONE_DENY,
    VIEW_CHANNEL,
)
from app.services.discord.rest import (
    GUILD_CATEGORY,
    GUILD_FORUM,
    GUILD_TEXT,
    MAX_PINNED_THREADS,
    MEMBER_OVERWRITE,
    PINNED_THREAD,
    ROLE_OVERWRITE,
    DiscordRest,
)

log = logging.getLogger(__name__)

VERIFY_KEY = "verify"
ARCHIVED_KEY = "archived"
VERIFY_CHANNEL_NAME = "verify"
VERIFY_BUTTON_PREFIX = "nexus:verify:"
ARCHIVED_CATEGORY_NAME = "Archived"
PLAN_CHANGED = "The server or NEXUS changed since the preview, so nothing was done. Preview again."
MAX_ROLES = 250
MAX_CHANNELS = 500
MAX_FORUM_TAGS = 20
STALE_BUILD_MINUTES = 2
HEARTBEAT_SECONDS = 30
HELP_RETRY_SECONDS = 60 * 60
GUIDES_URL = "https://docs.ethanshih.com/docs/nexus"
STAFF_GUIDE_URL = f"{GUIDES_URL}/discord"
VOLUNTEER_GUIDE_URL = f"{GUIDES_URL}/volunteer-guides/discord"

CREATE = "Create"
ADOPT = "Adopt"
UNDO = "Undo hand edits"
STAFF = "Staff access"
ARCHIVE = "Archive"
DELETE = "Delete"
GROUP_ORDER = (CREATE, ADOPT, UNDO, STAFF, ARCHIVE, DELETE)
GATE_NOTICE = (
    "Unverified members will no longer see any channel except #verify, and members' nicknames "
    "will be set to their NEXUS names."
)

EVERYONE = "everyone"
TOP = "top"
# target -> (allow, deny). A target is EVERYONE or a role key.
OverwriteSpec = dict[str, tuple[int, int]]


@dataclass(frozen=True)
class Overwrite:
    type: int
    allow: int
    deny: int


# -- What NEXUS manages ------------------------------------------------------------------


@dataclass
class Snapshot:
    link_id: int
    guild_id: int
    tournament_id: int
    built: bool
    layout: Layout
    role_ids: dict[str, int]
    tiers: dict[str, str | None]
    # Live (unarchived) managed categories, event and fixed channels, VERIFY_KEY, and the
    # Archived categories (ARCHIVED_KEY, then "archived:2" and on).
    channel_ids: dict[str, int]
    verify_message_id: int | None
    # The layout again, with channels placed where the server has room (fit_to_server).
    relayout: Callable[[Occupancy], Layout]
    help_post_id: int | None = None

    def role_key_for(self, role_id: int) -> str | None:
        return next((k for k, v in self.role_ids.items() if v == role_id), None)

    def channel_key_for(self, channel_id: int) -> str | None:
        return next((k for k, v in self.channel_ids.items() if v == channel_id), None)


def _building_place(building: TournamentBuilding) -> Place:
    """Named as event locations show it: its short name ("RH") when it has one."""
    return Place(building.id, building.short_name or building.name)


def load_snapshot(db: Session, link_id: int) -> Snapshot:
    link = db.get(DiscordGuildLink, link_id)
    assert link is not None
    roles = [
        LayoutRole(r.id, r.label, r.rank, frozenset(r.permissions or []))
        for r in db.query(TournamentRole).filter(TournamentRole.tournament_id == link.tournament_id)
    ]
    zone_of = resolve_track_zones(db, link.track_id)
    zones = {
        z.id: Place(z.id, z.name)
        for z in db.query(TournamentZone).filter(TournamentZone.track_id == link.track_id)
    }
    events = []
    for placement, event in (
        db.query(TournamentEventTrack, TournamentEvent)
        .join(TournamentEvent, TournamentEvent.id == TournamentEventTrack.tournament_event_id)
        .filter(TournamentEventTrack.track_id == link.track_id)
        .options(
            selectinload(TournamentEventTrack.rooms).joinedload(TournamentRoom.building),
            joinedload(TournamentEvent.event).joinedload(Event.category),
        )
    ):
        zone_id = zone_of.get(event.id)
        building = placement.building
        category = event.event.category if event.event else None
        events.append(
            LayoutEvent(
                id=event.id,
                name=event_name_with_division(event),
                division=event.division,
                catalog_id=event.event_id,
                catalog_name=event.event.name if event.event else None,
                building=_building_place(building) if building else None,
                zone=zones.get(zone_id) if zone_id else None,
                category=Place(category.id, category.name) if category else None,
                format=FORMAT_PLACES.get(event.format or ""),
            )
        )
    if link.category_grouping == "zone":
        places = list(zones.values())
    elif link.category_grouping == "category":
        places = [Place(c.id, c.name) for c in db.query(EventCategory)]
    elif link.category_grouping == "format":
        places = list(FORMAT_PLACES.values())
    else:
        places = [
            _building_place(b)
            for b in db.query(TournamentBuilding)
            .join(
                TournamentBuildingTrack,
                TournamentBuildingTrack.building_id == TournamentBuilding.id,
            )
            .filter(TournamentBuildingTrack.track_id == link.track_id)
        ]
    relayout = functools.partial(
        compute_layout,
        roles,
        events,
        LayoutSettings(link.merge_divisions, link.category_grouping),
        places=places,
    )
    layout = relayout(Occupancy())

    role_ids: dict[str, int] = {}
    tiers: dict[str, str | None] = {OWNER_KEY: "admin", VERIFIED_KEY: None}
    for row in link.managed_roles:
        key = f"{row.kind}:{row.nexus_id}"
        role_ids[key] = row.discord_role_id
        tiers[key] = row.tier
    if link.owner_role_id:
        role_ids[OWNER_KEY] = link.owner_role_id
    if link.verified_role_id:
        role_ids[VERIFIED_KEY] = link.verified_role_id

    channel_ids = {
        row.key: row.discord_channel_id for row in link.managed_channels if not row.archived
    }
    if link.verify_channel_id:
        channel_ids[VERIFY_KEY] = link.verify_channel_id
    if link.archived_category_id:
        channel_ids[ARCHIVED_KEY] = link.archived_category_id

    return Snapshot(
        link_id=link.id,
        guild_id=link.guild_id,
        tournament_id=link.tournament_id,
        built=link.built_at is not None,
        layout=layout,
        role_ids=role_ids,
        tiers=tiers,
        channel_ids=channel_ids,
        verify_message_id=link.verify_message_id,
        relayout=relayout,
        help_post_id=link.help_post_id,
    )


# -- What the server has -----------------------------------------------------------------


@dataclass
class LiveRole:
    id: int
    name: str
    permissions: int
    position: int
    managed: bool


@dataclass
class LiveChannel:
    id: int
    type: int
    name: str
    parent_id: int | None
    position: int
    overwrites: dict[int, Overwrite]
    # A forum's tag names and guidelines.
    tags: frozenset[str] = frozenset()
    topic: str | None = None


@dataclass
class Live:
    guild_id: int
    owner_id: int
    roles: dict[int, LiveRole]
    channels: dict[int, LiveChannel]
    bot_role_ids: set[int]
    bot_permissions: int
    bot_id: int = 0
    verify_message: dict[str, Any] | None = None
    help_post: dict[str, Any] | None = None
    # The guide post's newest messages.
    help_post_messages: list[dict[str, Any]] = field(default_factory=list)

    @property
    def everyone(self) -> LiveRole:
        return self.roles[self.guild_id]

    @property
    def ranked(self) -> list[LiveRole]:
        return ranked_roles(self.roles, self.guild_id)

    def below_bot(self, role_id: int) -> bool:
        """Whether the bot outranks this role, so it can edit, assign and move it."""
        ranked = [r.id for r in self.ranked]
        bot = min((ranked.index(i) for i in self.bot_role_ids if i in ranked), default=-1)
        return role_id in ranked and ranked.index(role_id) > bot >= 0


def parse_roles(data: list[dict[str, Any]]) -> dict[int, LiveRole]:
    return {
        int(r["id"]): LiveRole(
            int(r["id"]), r["name"], int(r["permissions"]), r["position"], bool(r.get("managed"))
        )
        for r in data
    }


def parse_channels(data: list[dict[str, Any]]) -> dict[int, LiveChannel]:
    return {
        int(c["id"]): LiveChannel(
            id=int(c["id"]),
            type=c["type"],
            name=c.get("name", ""),
            parent_id=int(c["parent_id"]) if c.get("parent_id") else None,
            position=c.get("position", 0),
            overwrites={
                int(o["id"]): Overwrite(o["type"], int(o["allow"]), int(o["deny"]))
                for o in c.get("permission_overwrites", [])
            },
            tags=frozenset(t["name"] for t in c.get("available_tags", [])),
            topic=c.get("topic"),
        )
        for c in data
    }


async def fetch_live(rest: DiscordRest, snapshot: Snapshot) -> Live:
    guild = await rest.guild(snapshot.guild_id)
    roles = parse_roles(guild["roles"])
    channels = parse_channels(await rest.channels(snapshot.guild_id))
    bot_id = await rest.me()
    me = await rest.member(snapshot.guild_id, bot_id)
    bot_roles = [roles[int(r)] for r in (me or {}).get("roles", []) if int(r) in roles]
    permissions = roles[snapshot.guild_id].permissions
    for role in bot_roles:
        permissions |= role.permissions
    verify_id = snapshot.channel_ids.get(VERIFY_KEY)
    verify = None
    if verify_id and snapshot.verify_message_id and verify_id in channels:
        verify = await rest.message(verify_id, snapshot.verify_message_id)
    post_id = snapshot.help_post_id
    post = None
    if post_id and snapshot.channel_ids.get(HELP_KEY) in channels:
        post = await rest.channel(post_id)
    return Live(
        guild_id=snapshot.guild_id,
        owner_id=int(guild["owner_id"]),
        roles=roles,
        channels=channels,
        bot_role_ids={r.id for r in bot_roles},
        bot_permissions=permissions,
        bot_id=bot_id,
        verify_message=verify,
        help_post=post,
        help_post_messages=await rest.messages(post_id, limit=3) if post and post_id else [],
    )


def fit_to_server(snapshot: Snapshot, live: Live) -> Snapshot:
    """The snapshot with its event channels placed in categories that have room. Discord refuses
    a category's 51st channel, and an adopted category, or one channels were added to since
    the last build, may already hold some."""
    managed_ids = set(snapshot.channel_ids.values())
    category_of = {
        channel_id: key
        for key, channel_id in snapshot.channel_ids.items()
        if channel_id in live.channels and live.channels[channel_id].type == GUILD_CATEGORY
    }
    # A category the build would adopt by name counts as already managed.
    unmanaged: dict[str, list[int]] = {}
    for c in live.channels.values():
        if c.type == GUILD_CATEGORY and c.id not in managed_ids:
            unmanaged.setdefault(c.name, []).append(c.id)
    for spec in snapshot.layout.categories:
        if spec.key not in category_of.values() and len(unmanaged.get(spec.name, [])) == 1:
            category_of[unmanaged[spec.name][0]] = spec.key

    layout_keys = {
        snapshot.channel_ids[c.key]: c.key
        for c in snapshot.layout.channels
        if c.key in snapshot.channel_ids
    }
    # The layout already counts a place's own channel in its first category.
    generals = {
        snapshot.channel_ids[g.key]: g.category_key
        for g in snapshot.layout.general_channels
        if g.key in snapshot.channel_ids
    }
    current: dict[str, str | None] = {}
    taken: Counter[str] = Counter()
    for c in live.channels.values():
        if c.type == GUILD_CATEGORY or c.parent_id is None:
            continue
        category = category_of.get(c.parent_id)
        if (key := layout_keys.get(c.id)) is not None:
            current[key] = category
        elif category is not None and generals.get(c.id) != category:
            taken[category] += 1
    layout = snapshot.relayout(Occupancy(current, taken))
    return dataclasses.replace(snapshot, layout=layout)


def _covered(key: str) -> set[int]:
    return {int(e) for e in key.removeprefix("event:").split(",")}


def match_event_channels(snapshot: Snapshot) -> tuple[Snapshot, list[tuple[str, str]]]:
    """The snapshot with each layout event channel holding the managed channel that covers the
    same events or, failing that, the one sharing most of them, and the (old, new) keys that
    moved. So a channel keeps its history when a division joins or leaves its merged group."""
    layout = {s.key: set(s.event_ids) for s in snapshot.layout.channels}
    managed = {
        k: _covered(k) for k in snapshot.channel_ids if k.startswith("event:") and k not in layout
    }
    wanted = {k: events for k, events in layout.items() if k not in snapshot.channel_ids}
    # Every pairing at once, best first, ties to the lowest event ids: merging keeps the lowest
    # event's channel, and splitting gives it back to that event.
    pairs = sorted(
        (
            (-len(events & want), len(events - want), min(want), min(events)),
            new,
            old,
        )
        for new, want in wanted.items()
        for old, events in managed.items()
        if events & want
    )
    taken: set[str] = set()
    rekeys = []
    for _, new, old in pairs:
        if new not in taken and old not in taken:
            taken |= {new, old}
            rekeys.append((old, new))
    channel_ids = dict(snapshot.channel_ids)
    for old, new in rekeys:
        channel_ids[new] = channel_ids.pop(old)
    return dataclasses.replace(snapshot, channel_ids=channel_ids), rekeys


# -- Actions -----------------------------------------------------------------------------


class Store:
    """Saves what the build creates. Each call commits on its own, so a crash loses nothing that
    already exists in Discord."""

    def __init__(self, session_scope: Callable[[], contextlib.AbstractContextManager[Session]]):
        self._scope = session_scope

    @contextlib.contextmanager
    def _link(self, link_id: int) -> Generator[tuple[Session, DiscordGuildLink]]:
        with self._scope() as db:
            link = db.get(DiscordGuildLink, link_id)
            assert link is not None
            yield db, link
            db.commit()

    def save_role(self, link_id: int, key: str, role_id: int, tier: str | None) -> None:
        with self._link(link_id) as (db, link):
            if key == OWNER_KEY:
                link.owner_role_id = role_id
            elif key == VERIFIED_KEY:
                link.verified_role_id = role_id
            else:
                kind, nexus_id = key.split(":")
                row = (
                    db.query(DiscordManagedRole)
                    .filter_by(link_id=link_id, kind=kind, nexus_id=int(nexus_id))
                    .first()
                )
                if row is None:
                    row = DiscordManagedRole(link_id=link_id, kind=kind, nexus_id=int(nexus_id))
                    db.add(row)
                row.discord_role_id = role_id
                row.tier = tier

    def save_channel(self, link_id: int, key: str, channel_id: int) -> None:
        with self._link(link_id) as (db, link):
            if key == VERIFY_KEY:
                link.verify_channel_id = channel_id
                link.verify_message_id = None
            elif key == ARCHIVED_KEY:
                link.archived_category_id = channel_id
            else:
                row = (
                    db.query(DiscordManagedChannel)
                    .filter_by(link_id=link_id, key=key, archived=False)
                    .first()
                )
                if row is None:
                    if key.startswith("event:"):
                        kind = "event"
                    elif key.startswith("general:"):
                        kind = "general"
                    elif key in FIXED_CHANNEL_KEYS:
                        kind = "channel"
                    else:
                        kind = "category"
                    row = DiscordManagedChannel(link_id=link_id, key=key, kind=kind)
                    db.add(row)
                row.discord_channel_id = channel_id

    def forget_channel(self, link_id: int, key: str) -> None:
        """Stops managing a channel: it's archived, or its key left the layout."""
        with self._link(link_id) as (db, link):
            if key == ARCHIVED_KEY:
                link.archived_category_id = None
            for row in db.query(DiscordManagedChannel).filter_by(
                link_id=link_id, key=key, archived=False
            ):
                row.archived = True

    def rekey_channel(self, link_id: int, old_key: str, new_key: str) -> None:
        """A managed event channel now covers a different set of events."""
        with self._link(link_id) as (db, _link):
            row = (
                db.query(DiscordManagedChannel)
                .filter_by(link_id=link_id, key=old_key, archived=False)
                .first()
            )
            if row is not None:
                row.key = new_key

    def forget_role(self, link_id: int, key: str) -> None:
        with self._link(link_id) as (db, link):
            if key == OWNER_KEY:
                link.owner_role_id = None
            elif key == VERIFIED_KEY:
                link.verified_role_id = None
            else:
                kind, nexus_id = key.split(":")
                db.query(DiscordManagedRole).filter_by(
                    link_id=link_id, kind=kind, nexus_id=int(nexus_id)
                ).delete()

    def heartbeat(self, link_id: int) -> None:
        """Shows the build is still alive, so claim_build doesn't take it for dead."""
        with self._link(link_id) as (_db, link):
            link.last_build_at = utcnow()

    def save_verify_message(self, link_id: int, message_id: int) -> None:
        with self._link(link_id) as (_db, link):
            link.verify_message_id = message_id

    def save_help_post(self, link_id: int, post_id: int) -> None:
        with self._link(link_id) as (_db, link):
            link.help_post_id = post_id

    def sync_later(self, link_id: int, seconds: float) -> None:
        with self._link(link_id) as (db, _link):
            mark_structure_later(db, link_id, timedelta(seconds=seconds))


@dataclass
class Context:
    rest: DiscordRest
    store: Store
    snapshot: Snapshot
    live: Live
    role_ids: dict[str, int]
    channel_ids: dict[str, int]
    # Seconds until Discord allows the renames it refused, so a later sync can make them.
    renames_after: float | None = None
    # Channels moved into Archived in this run, in order, to go after what's already there.
    archived: list[int] = field(default_factory=list)
    # Why Discord refused to create the #help forum.
    help_refused: str | None = None
    # What lobot couldn't set up in #help, for the sync's warning.
    help_problems: list[str] = field(default_factory=list)

    @property
    def guild_id(self) -> int:
        return self.snapshot.guild_id

    def managed_role_ids(self) -> set[int]:
        return set(self.role_ids.values())

    def resolve(self, spec: OverwriteSpec) -> dict[int, Overwrite]:
        result = {}
        for target, (allow, deny) in spec.items():
            target_id = self.guild_id if target == EVERYONE else self.role_ids.get(target)
            if target_id is not None:
                result[target_id] = Overwrite(ROLE_OVERWRITE, allow, deny)
        return result

    def merged(self, channel_id: int | None, spec: OverwriteSpec) -> list[dict[str, Any]]:
        """The default overwrites, plus whatever the channel has for unmanaged roles and for
        individual members, which NEXUS never touches. A role deleted earlier in the run still
        counts as managed, so its stale overwrite isn't sent back."""
        managed = self.managed_role_ids() | set(self.snapshot.role_ids.values()) | {self.guild_id}
        kept = {}
        if channel_id is not None and channel_id in self.live.channels:
            kept = {
                target: o
                for target, o in self.live.channels[channel_id].overwrites.items()
                if o.type == MEMBER_OVERWRITE or target not in managed
            }
        overwrites = kept | self.resolve(spec)
        return [
            {"id": str(t), "type": o.type, "allow": str(o.allow), "deny": str(o.deny)}
            for t, o in overwrites.items()
        ]

    def parent_id(self, parent: str) -> int | None:
        return None if parent == TOP else self.channel_ids.get(parent)

    async def save(self, fn: Callable[..., None], *args: Any) -> None:
        await asyncio.to_thread(fn, self.snapshot.link_id, *args)


@dataclass
class Action:
    group: str | None
    label: str

    async def run(self, ctx: Context) -> None:
        raise NotImplementedError


@dataclass
class CreateRole(Action):
    spec: RoleSpec

    async def run(self, ctx: Context) -> None:
        role = await ctx.rest.create_role(
            ctx.guild_id,
            name=self.spec.name,
            permissions=self.spec.permissions,
            hoist=self.spec.hoist,
        )
        ctx.role_ids[self.spec.key] = int(role["id"])
        await ctx.save(ctx.store.save_role, self.spec.key, int(role["id"]), self.spec.tier)


@dataclass
class SetUpRole(Action):
    """Adopts an unmanaged role, or puts back a managed one's permissions, name and tier."""

    key: str
    role_id: int
    fields: dict[str, Any]
    tier: str | None

    async def run(self, ctx: Context) -> None:
        if self.fields:
            await ctx.rest.edit_role(ctx.guild_id, self.role_id, **self.fields)
        ctx.role_ids[self.key] = self.role_id
        await ctx.save(ctx.store.save_role, self.key, self.role_id, self.tier)


@dataclass
class SetEveryonePermissions(Action):
    permissions: int

    async def run(self, ctx: Context) -> None:
        await ctx.rest.edit_role(ctx.guild_id, ctx.guild_id, permissions=self.permissions)


@dataclass
class CreateChannel(Action):
    key: str
    name: str
    type: int
    parent: str
    overwrites: OverwriteSpec
    position: int | None = None

    async def run(self, ctx: Context) -> None:
        fields: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "permission_overwrites": ctx.merged(None, self.overwrites),
        }
        if (parent_id := ctx.parent_id(self.parent)) is not None:
            fields["parent_id"] = str(parent_id)
        if self.position is not None:
            fields["position"] = self.position
        try:
            channel = await ctx.rest.create_channel(ctx.guild_id, **fields)
        except Exception as exc:
            # A refused forum leaves the rest of the server to build; the sync tries again.
            if self.type != GUILD_FORUM or not discord_rest.refused(exc):
                raise
            ctx.help_refused = str(exc)
            # A forum deleted by hand leaves its old id, which SetUpHelp and Create Request would use.
            ctx.channel_ids.pop(self.key, None)
            await ctx.save(ctx.store.forget_channel, self.key)
            return
        ctx.channel_ids[self.key] = int(channel["id"])
        await ctx.save(ctx.store.save_channel, self.key, int(channel["id"]))


@dataclass
class SetUpChannel(Action):
    """Adopts an unmanaged channel or category, or puts back a managed one's defaults. Each of
    name, parent and overwrites is set only when given. The name goes on its own, last, as
    Discord may refuse it for a while."""

    key: str
    channel_id: int
    name: str | None = None
    parent: str | None = None
    overwrites: OverwriteSpec | None = None

    async def run(self, ctx: Context) -> None:
        fields: dict[str, Any] = {}
        if self.parent is not None:
            parent_id = ctx.parent_id(self.parent)
            fields["parent_id"] = str(parent_id) if parent_id is not None else None
        if self.overwrites is not None:
            fields["permission_overwrites"] = ctx.merged(self.channel_id, self.overwrites)
        if fields:
            await ctx.rest.edit_channel(self.channel_id, **fields)
        if self.name is not None:
            wait = await ctx.rest.rename_channel(self.channel_id, self.name)
            if wait is not None:
                ctx.renames_after = max(ctx.renames_after or 0, wait)
        ctx.channel_ids[self.key] = self.channel_id
        await ctx.save(ctx.store.save_channel, self.key, self.channel_id)


@dataclass
class ArchiveChannel(Action):
    """Moves a channel into Archived with Archived's overwrites, so only staff still see it.
    Overwrites for unmanaged roles and members stay."""

    key: str
    channel_id: int
    category_key: str
    overwrites: OverwriteSpec

    async def run(self, ctx: Context) -> None:
        archived = ctx.channel_ids.get(self.category_key)
        assert archived is not None
        await ctx.rest.edit_channel(
            self.channel_id,
            parent_id=str(archived),
            permission_overwrites=ctx.merged(self.channel_id, self.overwrites),
        )
        ctx.archived.append(self.channel_id)
        await ctx.save(ctx.store.forget_channel, self.key)


@dataclass
class ForgetChannel(Action):
    key: str

    async def run(self, ctx: Context) -> None:
        await ctx.save(ctx.store.forget_channel, self.key)


@dataclass
class DeleteChannel(Action):
    """Deletes an empty managed category that left the layout, an Archived category, or a
    channel in one (`key` None, as lobot doesn't manage it)."""

    key: str | None
    channel_id: int

    async def run(self, ctx: Context) -> None:
        await ctx.rest.delete_channel(self.channel_id)
        if self.key is not None:
            ctx.channel_ids.pop(self.key, None)
            await ctx.save(ctx.store.forget_channel, self.key)


@dataclass
class RekeyChannel(Action):
    old_key: str
    new_key: str

    async def run(self, ctx: Context) -> None:
        ctx.channel_ids[self.new_key] = ctx.channel_ids.pop(self.old_key)
        await ctx.save(ctx.store.rekey_channel, self.old_key, self.new_key)


@dataclass
class DeleteRole(Action):
    key: str
    role_id: int

    async def run(self, ctx: Context) -> None:
        await ctx.rest.delete_role(ctx.guild_id, self.role_id)
        ctx.role_ids.pop(self.key, None)
        await ctx.save(ctx.store.forget_role, self.key)


@dataclass
class ForgetRole(Action):
    key: str

    async def run(self, ctx: Context) -> None:
        ctx.role_ids.pop(self.key, None)
        await ctx.save(ctx.store.forget_role, self.key)


@dataclass
class AddOverwrite(Action):
    """Gives a managed role its overwrite on a channel, resolving the role's id when it runs."""

    channel_id: int
    role_key: str
    allow: int
    deny: int = 0

    async def run(self, ctx: Context) -> None:
        role_id = ctx.role_ids.get(self.role_key)
        if role_id is not None:
            await ctx.rest.put_overwrite(
                self.channel_id, role_id, allow=self.allow, deny=self.deny, type=ROLE_OVERWRITE
            )


@dataclass
class RemoveOverwrite(Action):
    channel_id: int
    role_id: int

    async def run(self, ctx: Context) -> None:
        await ctx.rest.delete_overwrite(self.channel_id, self.role_id)


def staff_allow(channel_key: str | None) -> int:
    """What a staff role's overwrite allows on the channel with this key: staff post in
    Information."""
    return STAFF_OVERWRITE | POSTING if channel_key in INFORMATION_KEYS else STAFF_OVERWRITE


def _staff_overwrite(
    group: str | None, label: str, channel_id: int, channel_key: str | None, role_key: str
) -> AddOverwrite:
    return AddOverwrite(group, label, channel_id, role_key, staff_allow(channel_key))


@dataclass
class RemoveStaffAllow(Action):
    """Takes a former staff role's allows off a channel. Its denies stay."""

    channel_id: int
    role_id: int
    current: Overwrite
    staff_allow: int

    async def run(self, ctx: Context) -> None:
        allow = self.current.allow & ~self.staff_allow
        if allow == 0 and self.current.deny == 0:
            await ctx.rest.delete_overwrite(self.channel_id, self.role_id)
        else:
            await ctx.rest.put_overwrite(
                self.channel_id,
                self.role_id,
                allow=allow,
                deny=self.current.deny,
                type=ROLE_OVERWRITE,
            )


@dataclass
class PostVerifyMessage(Action):
    """Posts the Verify message, or brings lobot's own earlier one up to date: after unlinking
    and adding lobot back, or a send that timed out after Discord posted it."""

    async def run(self, ctx: Context) -> None:
        channel_id = ctx.channel_ids[VERIFY_KEY]
        payload = verify_message(ctx.role_ids.get(VERIFIED_KEY))
        bot_id = await ctx.rest.me()
        earlier = next(
            (m for m in await ctx.rest.messages(channel_id) if _is_verify_message(m, bot_id)),
            None,
        )
        if earlier is None:
            message = await ctx.rest.send_message(channel_id, payload)
        elif not _shows(earlier, payload):
            message = await ctx.rest.edit_message(channel_id, int(earlier["id"]), payload)
        else:
            message = earlier
        await ctx.save(ctx.store.save_verify_message, int(message["id"]))


@dataclass
class SetUpHelp(Action):
    """Adds #help's missing tags and, if it has none, its guidelines; then posts and pins its
    guide post, takes back lobot's own after lobot is added back, or replaces it when it isn't
    intact, and puts back its pin and slowmode."""

    async def run(self, ctx: Context) -> None:
        forum_id = ctx.channel_ids.get(HELP_KEY)
        if forum_id is None:
            return
        forum = await ctx.rest.channel(forum_id) or {}
        tags = forum.get("available_tags", [])
        have = {t["name"] for t in tags}
        missing = [name for name in HELP_TAGS if name not in have]
        room = max(0, MAX_FORUM_TAGS - len(tags))
        if skipped := missing[room:]:
            ctx.help_problems.append(
                f"#help has no room for lobot's {', '.join(skipped)} tags, since a forum holds "
                f"{MAX_FORUM_TAGS}. Remove some of its other tags."
            )
        fields: dict[str, Any] = {}
        if added := missing[:room]:
            fields["available_tags"] = [
                *tags,
                *({"name": n, "emoji_name": HELP_TAGS[n], "moderated": True} for n in added),
            ]
        if not forum.get("topic"):
            fields["topic"] = HELP_GUIDELINES
        if fields:
            await ctx.rest.edit_channel(forum_id, **fields)
        saved_id = ctx.snapshot.help_post_id
        bot_id = await ctx.rest.me()
        post = await ctx.rest.channel(saved_id) if saved_id else None
        if post is None:
            post = next(
                (
                    t
                    for t in await ctx.rest.active_threads(ctx.guild_id)
                    if int(t.get("parent_id") or 0) == forum_id
                    and int(t.get("owner_id") or 0) == bot_id
                    # The name tells it from request posts, which lobot also owns.
                    and t.get("name") == GUIDE_TITLE
                ),
                None,
            )
        if post is not None:
            messages = await ctx.rest.messages(int(post["id"]), limit=3)
            if not guide_intact(post, messages, forum_id, bot_id):
                # Deleted first: a forum pins one post, so a new one's pin would be refused.
                await ctx.rest.delete_channel(int(post["id"]))
                post = None
        if post is None:
            post = await ctx.rest.create_forum_post(forum_id, **guide_post())
            # Saved before pinning, so a failed pin can't leave a post the next sync won't find.
            await ctx.save(ctx.store.save_help_post, int(post["id"]))
            # Pinned inside the post too, like a request's first message.
            try:
                await ctx.rest.pin_message(int(post["id"]), int(post["id"]))
            except Exception:
                discord_rest.log_failure(log, "Couldn't pin the #help guide's message")
        elif int(post["id"]) != saved_id:
            await ctx.save(ctx.store.save_help_post, int(post["id"]))
        if not _pinned(post):
            await self._pin(ctx, int(post["id"]))
        if post.get("rate_limit_per_user") != GUIDE_SLOWMODE_SECONDS:
            await ctx.rest.edit_channel(
                int(post["id"]), rate_limit_per_user=GUIDE_SLOWMODE_SECONDS, archived=False
            )

    async def _pin(self, ctx: Context, post_id: int) -> None:
        try:
            # An unpinned post may have auto-archived, and Discord won't edit an archived one.
            await ctx.rest.edit_channel(post_id, flags=PINNED_THREAD, archived=False)
        except Exception as exc:
            if not discord_rest.refused(exc):
                raise
            ctx.help_problems.append(
                "#help already has a pinned post, and Discord allows only one. Unpin it so lobot "
                "can pin its Create Request post."
                if getattr(exc, "code", None) == MAX_PINNED_THREADS
                else f"Discord wouldn't pin lobot's Create Request post in #help ({exc})."
            )


def _pinned(thread: dict[str, Any] | None) -> bool:
    return bool(thread and thread.get("flags", 0) & PINNED_THREAD)


def _shows(message: dict[str, Any] | None, payload: dict[str, Any]) -> bool:
    """Whether a fetched message shows what `payload` sends: every field lobot sets, at every
    depth. Fields Discord adds, like component ids, are ignored."""
    # Every field lobot sends must come back from Discord unchanged, or sync rewrites it each time.
    return message is not None and all(
        _same(sent, message.get(key))
        for key, sent in payload.items()
        if key not in ("allowed_mentions", "flags")
    )


def _same(sent: Any, shown: Any) -> bool:
    if isinstance(sent, dict):
        return isinstance(shown, dict) and all(_same(v, shown.get(k)) for k, v in sent.items())
    if isinstance(sent, list):
        return (
            isinstance(shown, list)
            and len(sent) == len(shown)
            and all(_same(a, b) for a, b in zip(sent, shown, strict=True))
        )
    return sent == shown


def guide_intact(
    post: dict[str, Any] | None, messages: list[dict[str, Any]], forum_id: int, bot_id: int
) -> bool:
    """Whether the post is lobot's guide post as guide_post() makes it, with nothing in it but
    lobot's own messages. `messages` is its newest 3: a clean post has at most 2 (the pin notice
    and the first message), so a stray message shows up or pushes the first one out."""
    if post is None or int(post.get("parent_id") or 0) != forum_id:
        return False
    first = next((m for m in messages if m["id"] == post["id"]), None)
    return (
        post.get("name") == GUIDE_TITLE
        and _shows(first, guide_post()["message"])
        and all(int(m["author"]["id"]) == bot_id for m in messages)
    )


def guide_settled(post: dict[str, Any] | None) -> bool:
    return _pinned(post) and (post or {}).get("rate_limit_per_user") == GUIDE_SLOWMODE_SECONDS


def _is_verify_message(message: dict[str, Any], bot_id: int) -> bool:
    return int(message["author"]["id"]) == bot_id and any(
        button.get("custom_id", "").startswith(VERIFY_BUTTON_PREFIX)
        for row in message.get("components", [])
        for button in row.get("components", [])
    )


@dataclass
class OrderRoles(Action):
    """Puts the managed roles directly below the bot's own, in layout order."""

    keys: list[str]

    async def run(self, ctx: Context) -> None:
        roles = parse_roles((await ctx.rest.guild(ctx.guild_id))["roles"])
        ranked = ranked_roles(roles, ctx.guild_id)
        bot_index = next((i for i, r in enumerate(ranked) if r.id in ctx.live.bot_role_ids), None)
        if bot_index is None:
            return
        top = [r.id for r in ranked[: bot_index + 1]]
        below = [r.id for r in ranked[bot_index + 1 :]]
        managed = [ctx.role_ids[k] for k in self.keys if ctx.role_ids.get(k) in below]
        order = top + managed + [i for i in below if i not in managed]
        if order == [r.id for r in ranked]:
            return
        # Every role, as the client sends on a drag. Discord accepts any numbers as long as
        # nothing at or above the bot's highest role changes rank, even where a new server
        # reports every role at one position.
        await ctx.rest.move_roles(
            ctx.guild_id,
            [{"id": str(i), "position": len(order) - n} for n, i in enumerate(order)],
        )


def ranked_roles(roles: dict[int, LiveRole], guild_id: int) -> list[LiveRole]:
    """Top to bottom, @everyone left out. Discord allows equal positions; among those, the role
    with the lower id ranks higher."""
    return sorted(
        (r for r in roles.values() if r.id != guild_id), key=lambda r: (-r.position, r.id)
    )


@dataclass
class OrderChannels(Action):
    """Managed categories after the admins' own, in layout order, then Archived; #verify first
    among channels outside a category; managed channels first within their category, and
    channels archived in this run last, so Archived lists the newest at the bottom."""

    category_keys: list[str]
    channel_keys: list[str]

    async def run(self, ctx: Context) -> None:
        channels = parse_channels(await ctx.rest.channels(ctx.guild_id))

        def ids(keys: list[str]) -> list[int]:
            return [ctx.channel_ids[k] for k in keys if ctx.channel_ids.get(k) in channels]

        def current(items: list[LiveChannel]) -> list[int]:
            return [c.id for c in sorted(items, key=lambda c: (c.position, c.id))]

        categories = [c for c in channels.values() if c.type == GUILD_CATEGORY]
        managed_categories = ids(self.category_keys)
        archived = ids(
            sorted(
                filter(is_archive_key, ctx.channel_ids),
                key=lambda k: chunk_of(k, ARCHIVED_KEY) or 0,
            )
        )
        order = [
            *(i for i in current(categories) if i not in managed_categories and i not in archived),
            *managed_categories,
            *archived,
        ]
        wanted = {channel_id: n for n, channel_id in enumerate(order)}

        managed_channels = ids(self.channel_keys)
        by_parent: dict[int | None, list[LiveChannel]] = {}
        for c in channels.values():
            if c.type != GUILD_CATEGORY:
                by_parent.setdefault(c.parent_id, []).append(c)
        first = ids([VERIFY_KEY])
        for parent_id, items in by_parent.items():
            existing = current(items)
            head = [
                i for i in (managed_channels if parent_id is not None else first) if i in existing
            ]
            tail = [i for i in ctx.archived if i in existing]
            rest = [i for i in existing if i not in head and i not in tail]
            for n, channel_id in enumerate(head + rest + tail):
                wanted[channel_id] = n

        positions = [
            {"id": str(channel_id), "position": n}
            for channel_id, n in wanted.items()
            if channels[channel_id].position != n
        ]
        if positions:
            await ctx.rest.move_channels(ctx.guild_id, positions)


def verify_message(verified_role_id: int | None) -> dict[str, Any]:
    # The Verified role's id rides in the button, so a click from someone who already has it is
    # answered without a database query.
    return {
        "content": (
            "**Welcome!** This server's channels are for tournament staff.\n"
            "Click **Verify** to get access. You need a NEXUS account linked to your Discord "
            "account, and a role or assignment in this tournament."
        ),
        "components": [
            {
                "type": 1,
                "components": [
                    {
                        "type": 2,
                        "style": 1,
                        "label": "Verify",
                        "custom_id": f"{VERIFY_BUTTON_PREFIX}{verified_role_id or 0}",
                    },
                    {
                        "type": 2,
                        "style": 5,
                        "label": "Link your NEXUS account",
                        "url": frontend_redirect("/connect/discord"),
                    },
                    {"type": 2, "style": 5, "label": "Help", "url": VOLUNTEER_GUIDE_URL},
                ],
            }
        ],
        "allowed_mentions": {"parse": []},
    }


# -- Planning ----------------------------------------------------------------------------


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    gate: bool = False

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    @property
    def empty(self) -> bool:
        return not self.actions and not self.blockers

    def groups(self) -> list[tuple[str, list[str]]]:
        """The preview: changes under headings, empty headings left out."""
        groups = [
            (title, [a.label for a in self.actions if a.group == title]) for title in GROUP_ORDER
        ]
        result = [(title, items) for title, items in groups if items]
        if self.gate:
            result.append(("Gate", [GATE_NOTICE]))
        return result

    def digest(self) -> str:
        """Fingerprints what the preview shows, so Confirm can tell whether the plan changed.
        Sorted, since the planner's order within a heading follows query order."""
        shown = sorted((title, item) for title, items in self.groups() for item in items)
        text = repr((shown, sorted(self.warnings)))
        return base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()[:6]).decode()


def _event_channel_overwrites(spec: ChannelSpec, staff: list[str]) -> OverwriteSpec:
    return {
        EVERYONE: (0, VIEW_CHANNEL),
        **{event_role_key(e): (VIEW_CHANNEL, 0) for e in spec.event_ids},
        **{k: (STAFF_OVERWRITE, 0) for k in staff},
    }


def _category_overwrites(key: str, staff: list[str]) -> OverwriteSpec:
    """A category's overwrites, which the fixed channels in it share."""
    everyone: OverwriteSpec = {EVERYONE: (0, POSTING)} if key in INFORMATION_KEYS else {}
    return everyone | {k: (staff_allow(key), 0) for k in staff}


def _fixed_overwrites(spec: FixedChannelSpec, staff: list[str]) -> OverwriteSpec:
    """A fixed channel's category's overwrites; in the #help forum, only lobot starts posts and
    everyone replies."""
    overwrites = _category_overwrites(spec.category_key, staff)
    if spec.forum:
        overwrites[EVERYONE] = (SEND_MESSAGES_IN_THREADS, SEND_MESSAGES)
    return overwrites


def _verify_overwrites(staff: list[str]) -> OverwriteSpec:
    return {
        EVERYONE: (VERIFY_EVERYONE_ALLOW, VERIFY_EVERYONE_DENY),
        VERIFIED_KEY: (0, VIEW_CHANNEL),
        **{k: (STAFF_OVERWRITE, 0) for k in staff},
    }


def _desired_ids(
    spec: OverwriteSpec, roles: dict[str, int | None], everyone: int
) -> dict[int, Overwrite] | None:
    """The overwrites `spec` resolves to now, or None if a role it names isn't created yet."""
    result = {}
    for target, (allow, deny) in spec.items():
        target_id = everyone if target == EVERYONE else roles.get(target)
        if target_id is None:
            if target in roles:
                return None
            continue
        result[target_id] = Overwrite(ROLE_OVERWRITE, allow, deny)
    return result


def overwrites_differ(
    channel: LiveChannel, spec: OverwriteSpec, roles: dict[str, int | None], everyone: int
) -> bool:
    """Whether the channel's overwrites for @everyone and the roles in `roles` (key to id, or
    None while being created) differ from `spec`."""
    desired = _desired_ids(spec, roles, everyone)
    if desired is None:
        return True
    managed = {i for i in roles.values() if i is not None} | {everyone}
    current = {
        target: o
        for target, o in channel.overwrites.items()
        if o.type == ROLE_OVERWRITE and target in managed
    }
    return current != desired


def is_archive_key(key: str) -> bool:
    return chunk_of(key, ARCHIVED_KEY) is not None


def _archived_overwrites(staff: list[str]) -> OverwriteSpec:
    return {EVERYONE: (0, VIEW_CHANNEL), **{k: (STAFF_OVERWRITE, 0) for k in staff}}


def archive_actions(
    categories: dict[str, int],
    live: Live,
    archive: list[tuple[str, LiveChannel]],
    staff: list[str],
    *,
    create_group: str | None,
    archive_group: str | None,
) -> list[Action]:
    """Moves each channel into the first Archived category with room, making "Archived (2)" and
    on as they fill and remaking any that were deleted. `categories` are the Archived ones
    lobot has now, by key."""
    ready = {k for k, i in categories.items() if i in live.channels}
    key_of = {categories[k]: k for k in ready}
    load = Counter(key_of[c.parent_id] for c in live.channels.values() if c.parent_id in key_of)
    actions: list[Action] = []
    for key, channel in archive:
        for n in count(1):
            target = chunk_key(ARCHIVED_KEY, n)
            if target not in ready:
                ready.add(target)
                name = chunk_name(ARCHIVED_CATEGORY_NAME, n)
                actions.append(
                    CreateChannel(
                        create_group,
                        f"Category: {name}",
                        target,
                        name,
                        GUILD_CATEGORY,
                        TOP,
                        _archived_overwrites(staff),
                    )
                )
            if load[target] < CATEGORY_CAPACITY:
                break
        load[target] += 1
        actions.append(
            ArchiveChannel(
                archive_group,
                f"#{channel.name}",
                key,
                channel.id,
                target,
                _archived_overwrites(staff),
            )
        )
    return actions


ABOVE_BOT_NAMED = 3
MOVE_ABOVE_LOBOT = "In Discord, under Server Settings → Roles, move lobot's role above"


def above_bot_message(names: set[str]) -> str | None:
    """The warning for managed roles above lobot's, or None if there are none. It names only a
    few, since lobot added back to a server starts below every one of its old roles."""
    if not names:
        return None
    ordered = sorted(names)
    rest = len(ordered) - ABOVE_BOT_NAMED
    if rest > 0:
        listed = f"{', '.join(ordered[:ABOVE_BOT_NAMED])}, and {rest} more"
    elif len(ordered) > 2:
        listed = f"{', '.join(ordered[:-1])}, and {ordered[-1]}"
    else:
        listed = " and ".join(ordered)
    pronoun = "it" if len(ordered) == 1 else "them"
    return f"{MOVE_ABOVE_LOBOT} {listed}. lobot can't give or remove {pronoun}."


@dataclass(frozen=True)
class Outcome:
    """What a run left for a later sync: the seconds until Discord allows the renames it
    refused, why it refused to create the #help forum, and what else #help is missing."""

    renames_after: float | None = None
    help_refused: str | None = None
    help_problems: tuple[str, ...] = ()


def sync_warning(above_bot: set[str], outcome: Outcome | None) -> str | None:
    """The warning a whole-server sync leaves: roles above lobot's, and what Discord refused
    for now."""
    parts = [above_bot_message(above_bot)]
    if outcome is not None and outcome.renames_after is not None:
        minutes = max(1, math.ceil(outcome.renames_after / 60))
        parts.append(
            "Discord limits how often a channel can be renamed, so lobot will finish renaming "
            f"channels in about {minutes} minute{'' if minutes == 1 else 's'}."
        )
    if outcome is not None and outcome.help_refused is not None:
        parts.append(
            f"Discord wouldn't create the #help forum ({outcome.help_refused}), so help "
            "requests are off. lobot will try again within an hour."
        )
    if outcome is not None:
        parts.extend(outcome.help_problems)
    return " ".join(p for p in parts if p) or None


Mode = Literal["build", "sync", "reset"]


class _Planner:
    """One plan for a server. Every mode creates what's missing and keeps names, categories,
    and channel order in step with NEXUS; a first build also sets the gate, and a reset also
    restores permissions, tiers, role order, and overwrites. The sync adopts an unmanaged object
    only if it's already set up as a create would set it up, so it never changes configuration."""

    def __init__(self, snapshot: Snapshot, live: Live, plan: Plan, *, mode: Mode) -> None:
        self.s = snapshot
        self.live = live
        self.plan = plan
        self.first = not snapshot.built
        self.reset = mode == "reset"
        self.sync = mode == "sync"
        # Role keys with a Discord id now, or None while their creation is pending.
        self.roles: dict[str, int | None] = {}
        self.tiers: dict[str, str | None] = {}
        self.skipped: set[str] = set()
        self.skipped_names: set[str] = set()
        self.channels: dict[str, int | None] = {}
        # Channels whose overwrites this plan sets in full, so staff access leaves them alone.
        self.overwritten: set[int] = set()
        # Channels this plan moves out of their category.
        self.leaving: set[int] = set()
        # Archived categories found by name, by key.
        self.adopted_archives: dict[str, int] = {}
        self.claimed: set[int] = set()
        # Live managed channels whose overwrites this plan leaves as they are, with their defaults.
        self.untouched: list[tuple[LiveChannel, OverwriteSpec]] = []
        self.creates = 0
        self.role_creates = 0

    @property
    def staff_keys(self) -> list[str]:
        return [k for k, t in self.tiers.items() if t == "staff" and k in self.roles]

    def add(self, action: Action) -> None:
        self.plan.actions.append(action)

    def _unmanaged(self, items: list[Any], managed: set[int]) -> dict[str, list[Any]]:
        by_name: dict[str, list[Any]] = {}
        for item in items:
            if item.id not in managed and item.id not in self.claimed:
                by_name.setdefault(item.name, []).append(item)
        return by_name

    def plan_roles(self) -> None:
        candidates = self._unmanaged(
            [r for r in self.live.roles.values() if r.id != self.live.guild_id and not r.managed],
            set(self.s.role_ids.values()),
        )
        for spec in self.s.layout.roles:
            role_id = self.s.role_ids.get(spec.key)
            live = self.live.roles.get(role_id) if role_id else None
            if live is None:
                named = [r for r in candidates.get(spec.name, []) if r.id not in self.claimed]
                self._plan_missing_role(spec, named)
                continue

            self.roles[spec.key] = live.id
            if not self.live.below_bot(live.id):
                self._skip(spec.key, live.name)
                self.tiers[spec.key] = self.s.tiers.get(spec.key)
                continue
            tier = spec.tier if self.reset else self.s.tiers.get(spec.key, spec.tier)
            self.tiers[spec.key] = tier
            fields: dict[str, Any] = {}
            changes = []
            if live.name != spec.name:
                fields["name"] = spec.name
                changes.append(f"renamed from {live.name}")
            if self.reset and live.permissions != spec.permissions:
                fields["permissions"] = spec.permissions
                changes.append("permissions")
            if fields or self.s.tiers.get(spec.key) != tier:
                group = UNDO if fields else None
                label = f"{spec.name}: {', '.join(changes)}" if changes else spec.name
                self.add(SetUpRole(group, label, spec.key, live.id, fields, tier))
        self._plan_gone_roles()

    def _plan_missing_role(self, spec: RoleSpec, named: list[LiveRole]) -> None:
        self.tiers[spec.key] = spec.tier
        above = [r for r in named if not self.live.below_bot(r.id)]
        if above:
            # lobot can't adopt a role from below, and a create would duplicate it. Once lobot is
            # moved above it, it's adopted.
            self._skip(spec.key, above[0].name)
            return
        if len(named) == 1 and not (self.sync and named[0].permissions != spec.permissions):
            [role] = named
            self.claimed.add(role.id)
            self.roles[spec.key] = role.id
            # Only what differs: after lobot is added back, its old roles are already right.
            same = role.permissions == spec.permissions
            fields = {} if same else {"permissions": spec.permissions}
            self.add(SetUpRole(ADOPT, f"Role: {spec.name}", spec.key, role.id, fields, spec.tier))
            return
        self.roles[spec.key] = None
        self.role_creates += 1
        self.add(CreateRole(CREATE, f"Role: {spec.name}", spec))

    def _plan_gone_roles(self) -> None:
        """Managed roles whose NEXUS role or event is gone."""
        layout_keys = {spec.key for spec in self.s.layout.roles}
        for key, role_id in self.s.role_ids.items():
            if key in layout_keys:
                continue
            role = self.live.roles.get(role_id)
            if role is None:
                self.add(ForgetRole(None, key, key))
            elif self.live.below_bot(role_id):
                self.add(DeleteRole(DELETE, f"Role: {role.name}", key, role_id))
            else:
                self.skipped_names.add(role.name)

    def _skip(self, key: str, name: str) -> None:
        self.skipped.add(key)
        self.skipped_names.add(name)

    def plan_gate(self) -> None:
        if self.first:
            self.plan.gate = True
        everyone = self.live.everyone
        held = [name for bit, name in EVERYONE_REVOKED.items() if everyone.permissions & bit]
        if (self.first or self.reset) and held:
            self.add(
                SetEveryonePermissions(
                    None if self.first else UNDO,
                    f"@everyone: {', '.join(held)}",
                    everyone.permissions & ~sum(EVERYONE_REVOKED),
                )
            )

    def plan_object(
        self,
        key: str,
        name: str,
        type: int,
        parent: str,
        overwrites: OverwriteSpec,
        *,
        label: str,
        position: int | None = None,
        in_place: bool = False,
    ) -> None:
        """One category or channel: create it, adopt it, or bring it in line. With `in_place`,
        only a channel already in its category is adopted."""
        channel_id = self.s.channel_ids.get(key)
        live = self.live.channels.get(channel_id) if channel_id else None
        if live is not None and live.type == type:
            self.channels[key] = live.id
            self.align_object(key, live, name, parent, overwrites, label=label)
            return
        adopted = self._adoptable(name, type, parent, overwrites, in_place=in_place)
        if adopted is None:
            self.channels[key] = None
            self.creates += 1
            self.add(CreateChannel(CREATE, label, key, name, type, parent, overwrites, position))
            return
        self._adopt(key, adopted, parent, overwrites, label)

    def _adopt(
        self, key: str, channel: LiveChannel, parent: str, overwrites: OverwriteSpec, label: str
    ) -> None:
        """Takes over an unmanaged channel or category. Outside the sync it's set up as a create
        would set it up, sending only what differs: after lobot is added back, its old channels
        are already right."""
        self.claimed.add(channel.id)
        self.channels[key] = channel.id
        if self.sync:
            self.add(SetUpChannel(None, label, key, channel.id))
            return
        parent_id = None if parent == TOP else self.channels.get(parent)
        moved = (parent != TOP and parent_id is None) or channel.parent_id != parent_id
        differs = overwrites_differ(channel, overwrites, self.roles, self.live.guild_id)
        if differs:
            self.overwritten.add(channel.id)
        self.add(
            SetUpChannel(
                ADOPT,
                label,
                key,
                channel.id,
                None,
                parent if moved else None,
                overwrites if differs else None,
            )
        )

    def _adoptable(
        self, name: str, type: int, parent: str, overwrites: OverwriteSpec, *, in_place: bool
    ) -> LiveChannel | None:
        """The one unmanaged channel of this name and type, or of several, the one in its
        category. The sync takes it only where a create would put it
        and with the overwrites a create would give it, as when a create timed out after Discord
        made it."""
        managed = set(self.s.channel_ids.values())
        live = list(self.live.channels.values())
        matches = [c for c in self._unmanaged(live, managed).get(name, []) if c.type == type]
        parent_id = None if parent == TOP else self.channels.get(parent)
        placed = parent == TOP or parent_id is not None
        if in_place or len(matches) > 1:
            matches = [c for c in matches if placed and c.parent_id == parent_id]
        if len(matches) != 1:
            return None
        [channel] = matches
        if not self.sync:
            return channel
        if not placed or channel.parent_id != parent_id:
            return None
        if overwrites_differ(channel, overwrites, self.roles, self.live.guild_id):
            return None
        return channel

    def align_object(
        self,
        key: str,
        live: LiveChannel,
        name: str,
        parent: str,
        overwrites: OverwriteSpec,
        *,
        label: str,
    ) -> None:
        """Puts a managed channel's name and category back, and on a reset its overwrites."""
        changes = []
        action = SetUpChannel(UNDO, "", key, live.id)
        if live.name != name:
            action.name = name
            changes.append(f"renamed from {_display(live)}")
        wanted_parent = (
            None if parent == TOP else self.channels.get(parent, self.s.channel_ids.get(parent))
        )
        if (parent != TOP and wanted_parent is None) or live.parent_id != wanted_parent:
            action.parent = parent
            self.leaving.add(live.id)
            current = self.live.channels.get(live.parent_id) if live.parent_id else None
            changes.append(f"moved from {current.name}" if current else "category")
        if not self.reset:
            self.untouched.append((live, overwrites))
            if key.startswith(("event:", "general:")):
                self._drop_event_access(live, overwrites, label)
        elif overwrites_differ(live, overwrites, self.roles, self.live.guild_id):
            action.overwrites = overwrites
            self.overwritten.add(live.id)
            changes.insert(0, "overwrites")
        if changes:
            action.label = f"{label}: {', '.join(changes)}"
            self.add(action)

    def _drop_event_access(
        self, channel: LiveChannel, overwrites: OverwriteSpec, label: str
    ) -> None:
        """Takes event roles off a channel whose events they no longer are, as when an event
        moves to another building: who sees an event's channels follows NEXUS."""
        for key, role_id in self.roles.items():
            if key.startswith("event:") and key not in overwrites and role_id in channel.overwrites:
                role = self.live.roles.get(role_id)
                name = role.name if role else key
                self.add(RemoveOverwrite(UNDO, f"{label}: {name} removed", channel.id, role_id))

    def plan_categories(self) -> None:
        for spec in self.s.layout.categories:
            self.plan_object(
                spec.key,
                spec.name,
                GUILD_CATEGORY,
                TOP,
                _category_overwrites(spec.key, self.staff_keys),
                label=f"Category: {spec.name}",
            )

    def plan_fixed_channels(self) -> None:
        for spec in self.s.layout.fixed_channels:
            self.plan_object(
                spec.key,
                spec.name,
                GUILD_FORUM if spec.forum else GUILD_TEXT,
                spec.category_key,
                _fixed_overwrites(spec, self.staff_keys),
                label=f"#{spec.name}",
            )

    def plan_help(self) -> None:
        forum_id = self.channels.get(HELP_KEY)
        forum = self.live.channels.get(forum_id) if forum_id else None
        ready = forum is not None and set(HELP_TAGS) <= forum.tags and bool(forum.topic)
        live = self.live
        intact = guide_intact(live.help_post, live.help_post_messages, forum_id or 0, live.bot_id)
        if not ready or not intact or not guide_settled(live.help_post):
            self.add(SetUpHelp(CREATE, "#help tags, guidelines, and pinned post"))

    def plan_general_channels(self) -> None:
        for spec in self.s.layout.general_channels:
            self.plan_object(
                spec.key,
                spec.name,
                GUILD_TEXT,
                spec.category_key,
                _event_channel_overwrites(spec, self.staff_keys),
                label=f"#{spec.name}",
                in_place=True,
            )

    def plan_channels(self) -> None:
        for spec in self.s.layout.channels:
            self.plan_object(
                spec.key,
                spec.name,
                GUILD_TEXT,
                spec.category_key,
                _event_channel_overwrites(spec, self.staff_keys),
                label=f"#{spec.name}",
            )

    def plan_verify(self) -> None:
        before = self.s.channel_ids.get(VERIFY_KEY)
        self.plan_object(
            VERIFY_KEY,
            VERIFY_CHANNEL_NAME,
            GUILD_TEXT,
            TOP,
            _verify_overwrites(self.staff_keys),
            label=f"#{VERIFY_CHANNEL_NAME}",
            position=0,
        )
        replaced = self.channels.get(VERIFY_KEY) != before or before is None
        payload = verify_message(self.roles.get(VERIFIED_KEY))
        if replaced or not _shows(self.live.verify_message, payload):
            self.add(PostVerifyMessage(CREATE, "#verify message"))

    def plan_archived_categories(self) -> None:
        """Takes back lobot's Archived categories by name, as after unlinking and adding lobot
        back, so they stay last instead of counting as the admins' own."""
        overwrites = _archived_overwrites(self.staff_keys)
        for n in count(1):
            key = chunk_key(ARCHIVED_KEY, n)
            if self.s.channel_ids.get(key) in self.live.channels:
                continue
            name = chunk_name(ARCHIVED_CATEGORY_NAME, n)
            adopted = self._adoptable(name, GUILD_CATEGORY, TOP, overwrites, in_place=False)
            if adopted is None:
                return
            self.adopted_archives[key] = adopted.id
            self._adopt(key, adopted, TOP, overwrites, f"Category: {name}")

    def plan_archive(self) -> None:
        """Archives event channels whose events are gone, deletes managed categories left empty,
        and forgets the rest of what left the layout."""
        layout_keys = {
            c.key
            for c in (
                *self.s.layout.channels,
                *self.s.layout.general_channels,
                *self.s.layout.categories,
                *self.s.layout.fixed_channels,
            )
        }
        archive = []
        categories = []
        for key, channel_id in self.s.channel_ids.items():
            if key == VERIFY_KEY or is_archive_key(key) or key in layout_keys:
                continue
            live = self.live.channels.get(channel_id)
            if live is None:
                self.add(ForgetChannel(None, key, key))
            elif key.startswith(("event:", "general:")):
                archive.append((key, live))
            elif live.type == GUILD_CATEGORY:
                categories.append((key, live))
            else:
                self.add(ForgetChannel(None, key, key))
        archived = {k: i for k, i in self.s.channel_ids.items() if is_archive_key(k)}
        archived |= self.adopted_archives
        for action in archive_actions(
            archived,
            self.live,
            archive,
            self.staff_keys,
            create_group=CREATE,
            archive_group=ARCHIVE,
        ):
            self.creates += isinstance(action, CreateChannel)
            self.add(action)
        self.leaving |= {channel.id for _, channel in archive}
        for key, category in categories:
            kept = any(
                c.parent_id == category.id and c.id not in self.leaving
                for c in self.live.channels.values()
            )
            if kept:
                self.add(ForgetChannel(None, key, key))
            else:
                self.add(DeleteChannel(DELETE, f"Category: {category.name}", key, category.id))

    def plan_missing_overwrites(self) -> None:
        """A managed role with no overwrite at all on a managed channel that should have one gets
        it back, as after an admin deletes the role and a build recreates it. Existing
        overwrites are /reset's to change. Staff overwrites are left to plan_staff_access."""
        names = {spec.key: spec.name for spec in self.s.layout.roles}
        staff = set(self.staff_keys)
        for channel, spec in self.untouched:
            for target, (allow, deny) in spec.items():
                if target == EVERYONE or target in staff or target not in self.roles:
                    continue
                role_id = self.roles[target]
                if role_id is None or role_id not in channel.overwrites:
                    self.add(
                        AddOverwrite(
                            CREATE,
                            f"{names.get(target, target)} on {_display(channel)}",
                            channel.id,
                            target,
                            allow,
                            deny,
                        )
                    )

    def plan_staff_access(self) -> None:
        names = {spec.key: spec.name for spec in self.s.layout.roles}
        channel_keys = {v: k for k, v in self.channels.items() if v is not None}
        for channel in self.live.channels.values():
            if channel.id in self.overwritten:
                continue
            for key in self.staff_keys:
                role_id = self.roles.get(key)
                if role_id is None or role_id not in channel.overwrites:
                    self.add(
                        _staff_overwrite(
                            STAFF,
                            f"Add {names.get(key, key)} to {_display(channel)}",
                            channel.id,
                            channel_keys.get(channel.id),
                            key,
                        )
                    )
        if not self.reset:
            return
        for key, old_tier in self.s.tiers.items():
            role_id = self.roles.get(key)
            if old_tier != "staff" or self.tiers.get(key) == "staff" or role_id is None:
                continue
            for channel in self.live.channels.values():
                current = channel.overwrites.get(role_id)
                if channel.id in self.overwritten or current is None:
                    continue
                if current.allow & STAFF_OVERWRITE:
                    self.add(
                        RemoveStaffAllow(
                            STAFF,
                            f"Remove {names.get(key, key)} from {_display(channel)}",
                            channel.id,
                            role_id,
                            current,
                            staff_allow(channel_keys.get(channel.id)),
                        )
                    )

    def plan_order(self) -> None:
        """Channel order always; role order, which also ranks permissions, on a build or reset."""
        if self.first or self.reset:
            role_keys = [spec.key for spec in self.s.layout.roles if spec.key not in self.skipped]
            roles_added = any(
                isinstance(a, CreateRole) or a.group == ADOPT for a in self.plan.actions
            )
            roles_moved = self._out_of_order(role_keys, self.roles, self.live.roles, reverse=True)
            if self.first or roles_added or roles_moved:
                group = UNDO if roles_moved and not self.first else None
                self.add(OrderRoles(group, "Role order", role_keys))

        category_keys = [c.key for c in self.s.layout.categories]
        channels = [
            *self.s.layout.fixed_channels,
            *self.s.layout.general_channels,
            *self.s.layout.channels,
        ]
        channel_keys = [c.key for c in channels]
        channels_added = any(
            isinstance(a, CreateChannel | ArchiveChannel)
            or (isinstance(a, SetUpChannel) and a.parent is not None)
            for a in self.plan.actions
        )
        channels_moved = self._out_of_order(
            category_keys, self.channels, self.live.channels
        ) or any(
            self._out_of_order(
                [c.key for c in channels if c.category_key == category],
                self.channels,
                self.live.channels,
            )
            for category in category_keys
        )
        if self.first or channels_added or channels_moved:
            group = UNDO if channels_moved and not self.first else None
            self.add(OrderChannels(group, "Channel order", category_keys, channel_keys))

    @staticmethod
    def _out_of_order(
        keys: list[str], ids: dict[str, int | None], live: dict[int, Any], *, reverse: bool = False
    ) -> bool:
        """Whether the live objects for `keys` sit in a different relative order than `keys`.
        Roles count down from the top (`reverse`); channels count up."""
        present = [(k, i) for k in keys if (i := ids.get(k)) is not None and i in live]
        # Equal positions break by id; for roles the lower id ranks higher.
        sign = -1 if reverse else 1
        current = sorted(present, key=lambda pair: (sign * live[pair[1]].position, pair[1]))
        return current != present

    def plan_capacity(self) -> None:
        roles = len(self.live.roles) + self.role_creates
        if roles > MAX_ROLES:
            self.plan.blockers.append(
                f"This would make {roles} roles, over Discord's limit of {MAX_ROLES}. "
                f"Remove {roles - MAX_ROLES} roles from the server first."
            )
        channels = len(self.live.channels) + self.creates
        if channels > MAX_CHANNELS:
            self.plan.blockers.append(
                f"This would make {channels} channels and categories, over Discord's limit of "
                f"{MAX_CHANNELS}. Remove {channels - MAX_CHANNELS} first."
            )


def _display(channel: LiveChannel) -> str:
    return channel.name if channel.type == GUILD_CATEGORY else f"#{channel.name}"


def _require_administrator(live: Live, plan: Plan) -> bool:
    if live.bot_permissions & ADMINISTRATOR:
        return True
    plan.blockers.append(
        "lobot doesn't have the Administrator permission. Give its role Administrator "
        "in Server Settings → Roles, then try again."
    )
    return False


def plan_server(snapshot: Snapshot, live: Live, mode: Mode) -> tuple[Plan, _Planner]:
    """The plan shared by a build, a reset, and the sync's structure step."""
    plan = Plan()
    snapshot, rekeys = match_event_channels(snapshot)
    planner = _Planner(fit_to_server(snapshot, live), live, plan, mode=mode)
    for old, new in rekeys:
        planner.add(RekeyChannel(None, new, old, new))
    planner.plan_roles()
    planner.plan_gate()
    planner.plan_categories()
    planner.plan_channels()
    planner.plan_fixed_channels()
    planner.plan_help()
    planner.plan_general_channels()
    planner.plan_verify()
    planner.plan_archived_categories()
    planner.plan_archive()
    planner.plan_missing_overwrites()
    planner.plan_staff_access()
    planner.plan_order()
    return plan, planner


def plan_build(snapshot: Snapshot, live: Live, *, reset: bool) -> Plan:
    if not _require_administrator(live, plan := Plan()):
        return plan
    plan, planner = plan_server(snapshot, live, "reset" if reset else "build")
    if warning := above_bot_message(planner.skipped_names):
        plan.warnings.append(warning)
    planner.plan_capacity()
    return plan


@dataclass(frozen=True)
class Target:
    """What a build is limited to: a scoped /reset's one role, or channel or category, or, for
    /delete-archived, the Archived categories (kind "archived", id 0)."""

    kind: str
    id: int


ARCHIVED_TARGET = Target("archived", 0)
NO_ARCHIVED = "There's no Archived category to delete."
DELETE_ARCHIVED_WARNING = (
    "This deletes these channels and every message in them for good. It can't be undone."
)


def plan_delete_archived(snapshot: Snapshot, live: Live) -> Plan:
    """Deletes lobot's Archived categories and every channel in them, whoever put it there."""
    plan = Plan()
    if not _require_administrator(live, plan):
        return plan
    categories = sorted(
        (
            (key, live.channels[channel_id])
            for key, channel_id in snapshot.channel_ids.items()
            if is_archive_key(key) and channel_id in live.channels
        ),
        key=lambda pair: chunk_of(pair[0], ARCHIVED_KEY) or 0,
    )
    if not categories:
        plan.blockers.append(NO_ARCHIVED)
        return plan
    for key, category in categories:
        children = sorted(
            (c for c in live.channels.values() if c.parent_id == category.id),
            key=lambda c: (c.position, c.id),
        )
        plan.actions.extend(DeleteChannel(DELETE, f"#{c.name}", None, c.id) for c in children)
        plan.actions.append(DeleteChannel(DELETE, f"Category: {category.name}", key, category.id))
    plan.warnings.append(DELETE_ARCHIVED_WARNING)
    return plan


NOT_MANAGED = "lobot doesn't manage this."
ALREADY_BUILT = (
    "This server is already built, and lobot keeps it in step with NEXUS on its own. To undo "
    "hand edits to permissions, reset it."
)


# Plain /sync, not a mention: a blocker can end up in last_build_error, which NEXUS shows.
NOT_IN_LAYOUT = (
    "NEXUS's layout no longer has a place for this channel. lobot's next sync moves or archives "
    "it; run /sync to do that now."
)


def plan_scoped_reset(snapshot: Snapshot, live: Live, target: Target) -> Plan:
    plan = Plan()
    if not _require_administrator(live, plan):
        return plan
    snapshot = fit_to_server(snapshot, live)
    planner = _Planner(snapshot, live, plan, mode="reset")
    for key, role_id in snapshot.role_ids.items():
        if role_id in live.roles:
            planner.roles[key] = role_id
            planner.tiers[key] = snapshot.tiers.get(key)
    for key, channel_id in snapshot.channel_ids.items():
        if channel_id in live.channels:
            planner.channels[key] = channel_id

    if target.kind == "role":
        _plan_role_reset(planner, snapshot, live, target.id)
    else:
        _plan_channel_reset(planner, snapshot, live, target.id)
    return plan


def _plan_role_reset(planner: _Planner, snapshot: Snapshot, live: Live, role_id: int) -> None:
    plan = planner.plan
    key = snapshot.role_key_for(role_id)
    spec = next((r for r in snapshot.layout.roles if r.key == key), None)
    if key is None or role_id not in live.roles:
        plan.blockers.append(NOT_MANAGED)
        return
    if spec is None:
        plan.blockers.append(
            "This role's NEXUS role or event no longer exists. The next sync removes it."
        )
        return
    role = live.roles[role_id]
    if not live.below_bot(role_id):
        plan.blockers.append(f"{MOVE_ABOVE_LOBOT} {role.name}.")
        return
    old_tier = snapshot.tiers.get(key)
    planner.tiers[key] = spec.tier
    fields = {"permissions": spec.permissions} if role.permissions != spec.permissions else {}
    if fields or old_tier != spec.tier:
        planner.add(
            SetUpRole(
                UNDO if fields else None,
                f"{spec.name}: permissions" if fields else spec.name,
                key,
                role_id,
                fields,
                spec.tier,
            )
        )
    channel_keys = {v: k for k, v in snapshot.channel_ids.items()}
    for channel in live.channels.values():
        current = channel.overwrites.get(role_id)
        channel_key = channel_keys.get(channel.id)
        allow = staff_allow(channel_key)
        if spec.tier == "staff":
            restore = channel_key is not None and current != Overwrite(ROLE_OVERWRITE, allow, 0)
            if current is None or restore:
                planner.add(
                    _staff_overwrite(
                        STAFF,
                        f"Add {spec.name} to {_display(channel)}",
                        channel.id,
                        channel_key,
                        key,
                    )
                )
        elif old_tier == "staff" and current is not None and current.allow & STAFF_OVERWRITE:
            planner.add(
                RemoveStaffAllow(
                    STAFF,
                    f"Remove {spec.name} from {_display(channel)}",
                    channel.id,
                    role_id,
                    current,
                    allow,
                )
            )


def _plan_channel_reset(planner: _Planner, snapshot: Snapshot, live: Live, channel_id: int) -> None:
    plan = planner.plan
    key = snapshot.channel_key_for(channel_id)
    channel = live.channels.get(channel_id)
    if key is None or is_archive_key(key) or channel is None:
        plan.blockers.append(NOT_MANAGED)
        return
    staff = planner.staff_keys
    if key == VERIFY_KEY:
        planner.align_object(
            key, channel, VERIFY_CHANNEL_NAME, TOP, _verify_overwrites(staff), label="#verify"
        )
        return
    channels = {c.key: c for c in (*snapshot.layout.channels, *snapshot.layout.general_channels)}
    fixed = {c.key: c for c in snapshot.layout.fixed_channels}
    categories = {c.key: c for c in snapshot.layout.categories}
    if key in channels:
        _reset_event_channel(planner, channels[key], channel)
        return
    if key in fixed:
        _reset_fixed_channel(planner, fixed[key], channel)
        return
    if key not in categories:
        plan.blockers.append(NOT_IN_LAYOUT)
        return
    category = categories[key]
    planner.align_object(
        key,
        channel,
        category.name,
        TOP,
        _category_overwrites(key, staff),
        label=f"Category: {category.name}",
    )
    layout = snapshot.layout
    for spec in (*layout.general_channels, *layout.channels, *layout.fixed_channels):
        child = live.channels.get(snapshot.channel_ids.get(spec.key, 0))
        if child is None or child.parent_id != channel_id:
            continue
        if isinstance(spec, ChannelSpec):
            _reset_event_channel(planner, spec, child)
        else:
            _reset_fixed_channel(planner, spec, child)


def _reset_event_channel(planner: _Planner, spec: ChannelSpec, channel: LiveChannel) -> None:
    if planner.channels.get(spec.category_key) is None:
        planner.plan.blockers.append(NOT_IN_LAYOUT)
        return
    planner.align_object(
        spec.key,
        channel,
        spec.name,
        spec.category_key,
        _event_channel_overwrites(spec, planner.staff_keys),
        label=f"#{spec.name}",
    )


def _reset_fixed_channel(planner: _Planner, spec: FixedChannelSpec, channel: LiveChannel) -> None:
    if planner.channels.get(spec.category_key) is None:
        planner.plan.blockers.append(NOT_IN_LAYOUT)
        return
    planner.align_object(
        spec.key,
        channel,
        spec.name,
        spec.category_key,
        _fixed_overwrites(spec, planner.staff_keys),
        label=f"#{spec.name}",
    )


# -- Running -----------------------------------------------------------------------------

Progress = Callable[[int, int], Awaitable[None]]
SessionScope = Callable[[], contextlib.AbstractContextManager[Session]]


def default_session_scope() -> Session:
    from app.db.session import SessionLocal

    return SessionLocal()


async def execute(
    plan: Plan,
    snapshot: Snapshot,
    live: Live,
    rest: DiscordRest,
    store: Store,
    progress: Progress | None = None,
) -> Outcome:
    """Runs the plan's actions in order. A rename Discord refuses for now is left to a sync once
    it allows it, and a refused #help forum to a sync within the hour."""
    ctx = Context(
        rest=rest,
        store=store,
        snapshot=snapshot,
        live=live,
        role_ids=dict(snapshot.role_ids),
        channel_ids=dict(snapshot.channel_ids),
    )
    total = len(plan.actions)
    for done, action in enumerate(plan.actions, start=1):
        await action.run(ctx)
        if progress is not None:
            await progress(done, total)
    later = [ctx.renames_after, HELP_RETRY_SECONDS if ctx.help_refused else None]
    if waits := [s for s in later if s is not None]:
        await ctx.save(store.sync_later, min(waits))
    return Outcome(ctx.renames_after, ctx.help_refused, tuple(ctx.help_problems))


@contextlib.asynccontextmanager
async def kept_alive(link_id: int, heartbeat: Callable[[int], None]) -> AsyncGenerator[None]:
    """Calls `heartbeat` every 30 seconds while the body runs, so the claim it refreshes holds
    even while a request waits out a rate limit."""

    async def beat() -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            # One failed write mustn't end the heartbeats: the claim would go stale mid-run.
            try:
                await asyncio.to_thread(heartbeat, link_id)
            except Exception:
                discord_rest.log_failure(log, "Heartbeat for link %s failed", link_id)

    beating = asyncio.create_task(beat())
    try:
        yield
    finally:
        beating.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beating


def build_running(link: DiscordGuildLink) -> bool:
    if link.last_build_status != "running" or link.last_build_at is None:
        return False
    return utcnow() - link.last_build_at < timedelta(minutes=STALE_BUILD_MINUTES)


def sync_running(link: DiscordGuildLink) -> bool:
    if link.sync_started_at is None:
        return False
    return utcnow() - link.sync_started_at < timedelta(minutes=STALE_BUILD_MINUTES)


def _no_build_running(now: datetime) -> ColumnElement[bool]:
    return or_(
        DiscordGuildLink.last_build_status.is_distinct_from("running"),
        DiscordGuildLink.last_build_at < now - timedelta(minutes=STALE_BUILD_MINUTES),
    )


def _no_sync_running(now: datetime) -> ColumnElement[bool]:
    return or_(
        DiscordGuildLink.sync_started_at.is_(None),
        DiscordGuildLink.sync_started_at < now - timedelta(minutes=STALE_BUILD_MINUTES),
    )


@dataclass(frozen=True)
class BuildClaim:
    """A build's hold on a link, with the build status it replaced, which release_build puts
    back when the build turns out to do nothing."""

    link_id: int
    status: str | None
    at: datetime | None
    error: str | None


def claim_build(db: Session, link_id: int) -> BuildClaim | None:
    """Marks the link as building unless another build, or the sync's structure step, holds it.
    Builds can run on any backend process, so this is the only thing stopping two at once. Both
    refresh their claim every 30 seconds, so one silent for 2 minutes was interrupted and is
    retaken."""
    now = utcnow()
    link = (
        db.query(DiscordGuildLink)
        .filter(
            DiscordGuildLink.id == link_id,
            _no_build_running(now),
            _no_sync_running(now),
        )
        .with_for_update()
        .populate_existing()
        .first()
    )
    if link is None:
        db.rollback()
        return None
    claim = BuildClaim(link_id, link.last_build_status, link.last_build_at, link.last_build_error)
    link.last_build_status = "running"
    link.last_build_at = now
    link.last_build_error = None
    db.commit()
    return claim


def release_build(db: Session, claim: BuildClaim) -> None:
    """Puts back the build status the claim replaced, for a build that changed nothing."""
    db.query(DiscordGuildLink).filter(
        DiscordGuildLink.id == claim.link_id, DiscordGuildLink.last_build_status == "running"
    ).update(
        {
            "last_build_status": claim.status,
            "last_build_at": claim.at,
            "last_build_error": claim.error,
        },
        synchronize_session=False,
    )
    db.commit()


@dataclass
class SyncClaim:
    """A sync's hold on a link, known by the `sync_started_at` it last wrote. Once another sync
    takes it over after it went quiet, refreshing or releasing it changes nothing."""

    link_id: int
    at: datetime


def claim_sync(db: Session, link_id: int) -> SyncClaim | None:
    """Lets the sync change roles and channels unless a build, or another leader's sync during a
    leadership handover, holds the link. Without it, both could plan from the same snapshot and
    both create a missing role."""
    now = utcnow()
    claimed = (
        db.query(DiscordGuildLink)
        .filter(DiscordGuildLink.id == link_id, _no_build_running(now), _no_sync_running(now))
        .update({"sync_started_at": now}, synchronize_session=False)
    )
    db.commit()
    return SyncClaim(link_id, now) if claimed == 1 else None


def _held(claim: SyncClaim) -> ColumnElement[bool]:
    return (DiscordGuildLink.id == claim.link_id) & (DiscordGuildLink.sync_started_at == claim.at)


def refresh_sync(db: Session, claim: SyncClaim) -> None:
    """Shows the sync is still alive, so claim_build doesn't take it for dead."""
    now = utcnow()
    if (
        db.query(DiscordGuildLink)
        .filter(_held(claim))
        .update({"sync_started_at": now}, synchronize_session=False)
    ):
        claim.at = now
    db.commit()


def release_sync(db: Session, claim: SyncClaim) -> None:
    db.query(DiscordGuildLink).filter(_held(claim)).update(
        {"sync_started_at": None}, synchronize_session=False
    )
    db.commit()


def finish_build(db: Session, link_id: int, error: str | None) -> None:
    link = db.get(DiscordGuildLink, link_id)
    if link is None:
        return
    link.last_build_at = utcnow()
    link.last_build_status = "failed" if error else "succeeded"
    link.last_build_error = error[:2000] if error else None
    if error is None:
        link.built_at = link.built_at or utcnow()
        # Verifies everyone already in the server.
        mark_full(db, link_id)
    db.commit()


async def prepare(
    link_id: int, *, reset: bool, target: Target | None, session_scope: SessionScope
) -> tuple[Plan, Snapshot, Live]:
    """Reads both sides and plans. This is the preview, and the first half of a real run."""

    def load() -> Snapshot:
        with session_scope() as db:
            return load_snapshot(db, link_id)

    snapshot = await asyncio.to_thread(load)
    live = await fetch_live(discord_rest.get_rest(), snapshot)
    if target == ARCHIVED_TARGET:
        plan = plan_delete_archived(snapshot, live)
    elif target is not None:
        plan = plan_scoped_reset(snapshot, live, target)
    else:
        plan = plan_build(snapshot, live, reset=reset)
    return plan, snapshot, live


async def run_build(
    link_id: int,
    *,
    reset: bool,
    target: Target | None,
    session_scope: SessionScope,
    previewed: str | None = None,
    claim: BuildClaim | None = None,
    progress: Progress | None = None,
) -> tuple[str | None, Outcome | None]:
    """Runs a build the caller already claimed, and records how it ended. Returns the error, if
    it failed, and what execute left for a later sync, if it ran. With `previewed`, a preview's
    Plan.digest, it does nothing if the plan changed, and with the `claim` too it leaves the last
    build's status as it was, since nothing ran."""
    error = None
    outcome = None
    gone = False
    store = Store(session_scope)
    try:
        async with kept_alive(link_id, store.heartbeat):
            plan, snapshot, live = await prepare(
                link_id, reset=reset, target=target, session_scope=session_scope
            )
            if plan.blocked:
                error = " ".join(plan.blockers)
            elif previewed is not None and plan.digest() != previewed:
                error = PLAN_CHANGED
            else:
                outcome = await execute(
                    plan, snapshot, live, discord_rest.get_rest(), store, progress
                )
    except Exception as exc:
        gone = discord_rest.unknown_guild(exc)
        if gone:
            error = NOT_IN_SERVER
        else:
            discord_rest.log_failure(log, "Discord build for link %s failed", link_id)
            error = str(exc) or type(exc).__name__

    def finish() -> None:
        with session_scope() as db:
            if error == PLAN_CHANGED and claim is not None:
                release_build(db, claim)
                return
            finish_build(db, link_id, error)
            link = db.get(DiscordGuildLink, link_id)
            if gone and link is not None:
                mark_removed(db, link)

    await asyncio.to_thread(finish)
    return error, outcome
