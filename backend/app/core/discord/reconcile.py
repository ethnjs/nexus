"""Keeping a built server in step with NEXUS between builds. The structure step plans with the
build's planner in its sync mode (build.py): managed roles and channels exist, carry NEXUS's
names, sit in their categories in order, and channels whose events are gone are archived.
Configuration (permissions, tiers, overwrites, role order) is /reset's. The member step gives
each member their managed roles and nickname.
"""

import logging

from app.core.discord.build import Live, Plan, Snapshot, parse_roles, plan_server
from app.core.discord.eligibility import DesiredMember
from app.core.discord.layout import VERIFIED_KEY
from app.services.discord.rest import DiscordRest

log = logging.getLogger(__name__)

MEMBERS_PAGE = 1000


def plan_structure(snapshot: Snapshot, live: Live) -> tuple[Plan, set[str]]:
    """The structure reconcile's actions, and the names of managed roles above the bot."""
    plan, planner = plan_server(snapshot, live, "sync")
    return plan, planner.skipped_names


async def fetch_roles(rest: DiscordRest, snapshot: Snapshot) -> Live:
    """The roles half of the live state, all a member reconcile needs."""
    guild = await rest.guild(snapshot.guild_id)
    roles = parse_roles(guild["roles"])
    me = await rest.member(snapshot.guild_id, await rest.me())
    bot_roles = {int(r) for r in (me or {}).get("roles", []) if int(r) in roles}
    return Live(
        guild_id=snapshot.guild_id,
        owner_id=int(guild["owner_id"]),
        roles=roles,
        channels={},
        bot_role_ids=bot_roles,
        bot_permissions=0,
    )


async def apply_member(
    rest: DiscordRest,
    snapshot: Snapshot,
    live: Live,
    member: dict,
    desired: DesiredMember | None,
    above_bot: set[str],
) -> bool:
    """Gives one member the managed roles and nickname in `desired`, or none of the managed roles
    if None, and takes away every other managed role, one role per call so roles NEXUS doesn't
    manage are never touched. Bots are left alone, and roles above the bot are skipped and added
    to `above_bot`. Returns whether the member holds Verified afterwards."""
    if member["user"].get("bot"):
        return False
    user_id = int(member["user"]["id"])
    managed = {role_id for role_id in snapshot.role_ids.values() if role_id in live.roles}
    keys = desired.role_keys if desired else set()
    wanted = {snapshot.role_ids[k] for k in keys if snapshot.role_ids.get(k) in managed}
    held = {int(r) for r in member["roles"]}
    holds = set(held)
    for role_id in sorted(wanted - held):
        if live.below_bot(role_id):
            await rest.add_member_role(snapshot.guild_id, user_id, role_id)
            holds.add(role_id)
        else:
            above_bot.add(live.roles[role_id].name)
    for role_id in sorted((held & managed) - wanted):
        if live.below_bot(role_id):
            await rest.remove_member_role(snapshot.guild_id, user_id, role_id)
            holds.discard(role_id)
        else:
            above_bot.add(live.roles[role_id].name)
    nick = desired.nick if desired else None
    # Discord lets no bot rename the server owner, or anyone holding a role at or above its own.
    renamable = user_id != live.owner_id and all(live.below_bot(r) for r in held if r in live.roles)
    if nick is not None and member.get("nick") != nick and renamable:
        # A name Discord refuses mustn't fail the sync for everyone else in the server.
        if not await rest.edit_member_nick(snapshot.guild_id, user_id, nick):
            log.warning("Discord refused the nickname for %s in server %s", user_id, live.guild_id)
    return holds_verified(snapshot, holds)


def holds_verified(snapshot: Snapshot, role_ids: set[int]) -> bool:
    return snapshot.role_ids.get(VERIFIED_KEY) in role_ids


async def all_members(rest: DiscordRest, guild_id: int) -> list[dict]:
    members: list[dict] = []
    after = 0
    while True:
        page = await rest.members(guild_id, after=after, limit=MEMBERS_PAGE)
        members.extend(page)
        if len(page) < MEMBERS_PAGE:
            return members
        after = int(page[-1]["user"]["id"])
