"""Answers to slash commands, button clicks, and forms. Nothing here changes NEXUS data; the
only writes are to the Discord tables (sync marks, build status, and help requests)."""

import asyncio
import logging
import math
import threading
import time
import weakref
from asyncio import sleep
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.core.discord import build as discord_build
from app.core.discord import help as discord_help
from app.core.discord.build import (
    ALREADY_BUILT,
    ARCHIVED_TARGET,
    STAFF_GUIDE_URL,
    VERIFY_BUTTON_PREFIX,
    BuildClaim,
    Target,
    claim_build,
)
from app.core.discord.eligibility import is_eligible
from app.core.discord.layout import HELP_KEY, event_name_with_division
from app.core.discord.links import link_for_guild, user_label
from app.core.discord.marks import mark_full, mark_member
from app.core.discord.previews import (
    NOTHING_TO_CHANGE,
    PreviewExpired,
    PreviewToken,
    discord_summary,
    sign,
    verify,
)
from app.core.oauth import frontend_redirect
from app.core.tournament import tournament_display_name
from app.core.tournament.memberships import get_membership_by_user
from app.core.tournament.permissions import MANAGE_DISCORD, has_permission
from app.models.discord import DiscordGuildLink, DiscordHelpRequest, DiscordManagedChannel
from app.models.models import (
    OAuthIdentity,
    OAuthProvider,
    TournamentEvent,
    TournamentMembership,
    TournamentTrackAssignment,
    User,
    utcnow,
)
from app.services.discord import commands as discord_commands
from app.services.discord import rest as discord_rest
from app.services.discord.commands import mention
from app.services.discord.interactions import (
    APPLICATION_COMMAND,
    DANGER_STYLE,
    MESSAGE_COMPONENT,
    MODAL_SUBMIT,
    PRIMARY_STYLE,
    SECONDARY_STYLE,
    button,
    deferred_reply,
    deferred_update,
    form_values,
    link_button,
    modal,
    reply,
    update,
)
from app.services.discord.interactions import row as action_row
from app.services.discord.permissions import ADMINISTRATOR, MANAGE_THREADS

log = logging.getLogger(__name__)

STAFF_COMMANDS = {"sync", "setup", "reset", "delete-archived"}
VERIFY_COOLDOWN_SECONDS = 10
COMMAND_IDS_RETRY_SECONDS = 300
HELP_COOLDOWN_SECONDS = 30
PROGRESS_INTERVAL_SECONDS = 3

# (guild id, Discord user id) -> when they last clicked Verify, for the last cooldown's worth of
# clicks. Per worker, which is enough to stop a burst of clicks from writing a mark each.
_verify_clicks: dict[tuple[int, int], float] = {}
# (guild id, Discord user id) -> when they last submitted a help request, likewise.
_help_posts: dict[tuple[int, int], float] = {}
# (guild id, Discord user id) -> when an edit of theirs last pinged runners, likewise.
_help_moves: dict[tuple[int, int], float] = {}
# The interactions route is sync, so requests reach the cooldowns from FastAPI's thread pool.
_cooldowns_lock = threading.Lock()
# Posts with a rename waiting out Discord's limit, so later edits don't queue more.
_renames_pending: set[int] = set()
# Post -> the lock its redraws and renames take turns on. Weak, so a lock goes once nothing holds it.
_redraw_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()

# When this process may next try to look up the command ids, after a failed lookup.
_command_ids_retry_at = 0.0

# Runs a coroutine after the response is sent: FastAPI's BackgroundTasks.add_task.
Schedule = Callable[..., None]


def _link_row() -> list[dict[str, Any]]:
    return [link_button("Link your NEXUS account", frontend_redirect("/connect/discord"))]


def _nexus_user(db: Session, discord_user_id: str) -> User | None:
    identity = (
        db.query(OAuthIdentity)
        .filter(
            OAuthIdentity.provider == OAuthProvider.discord,
            OAuthIdentity.provider_account_id == discord_user_id,
        )
        .first()
    )
    return identity.user if identity else None


def _inactive(user: User) -> dict[str, Any] | None:
    if user.status == "active":
        return None
    return reply(f"Your NEXUS account ({user_label(user)}) isn't active.")


def _unusable(link: DiscordGuildLink | None) -> str | None:
    """Why commands can't run in this server, if they can't."""
    if link is None:
        return "This server isn't linked to a NEXUS track."
    if link.bot_removed_at is not None:
        return "lobot was removed from this server. Add it back from NEXUS first."
    if link.tournament.is_archived:
        return "This tournament is archived."
    if link.track.is_archived:
        return "This track is being deleted."
    return None


def handle(db: Session, payload: dict[str, Any], schedule: Schedule) -> dict[str, Any]:
    guild_id = payload.get("guild_id")
    member = payload.get("member")
    if guild_id is None or member is None:
        return reply("lobot's commands work only inside servers.")
    discord_user_id = str(member["user"]["id"])
    custom_id = payload.get("data", {}).get("custom_id", "")

    # Answered before any database query: verified members click it by habit.
    if payload["type"] == MESSAGE_COMPONENT and custom_id.startswith(VERIFY_BUTTON_PREFIX):
        if custom_id.removeprefix(VERIFY_BUTTON_PREFIX) in member.get("roles", []):
            return reply("You're already verified.")
        wait = _cooldown(
            _verify_clicks, (int(guild_id), int(discord_user_id)), VERIFY_COOLDOWN_SECONDS
        )
        if wait:
            return reply(f"Try again in {wait} s.")

    _load_command_ids(schedule)
    link = link_for_guild(db, int(guild_id))
    problem = _unusable(link)
    if problem is not None:
        return reply(problem)
    assert link is not None

    if payload["type"] == MESSAGE_COMPONENT:
        if custom_id.startswith(VERIFY_BUTTON_PREFIX):
            return _verify(db, link, discord_user_id)
        if custom_id == "nexus:cancel":
            return update("Cancelled. Nothing changed.")
        if custom_id.startswith("nexus:go:"):
            token = custom_id.removeprefix("nexus:go:")
            return _confirm(db, link, discord_user_id, token, payload, schedule)
        if custom_id == discord_help.OPEN_BUTTON:
            return _open_help_form(db, link, discord_user_id)
        if custom_id in HELP_POST_BUTTONS:
            return _help_post_button(db, link, payload, custom_id, schedule)
        return reply("This button doesn't do anything any more.")
    if payload["type"] == MODAL_SUBMIT:
        if custom_id == discord_help.NEW_FORM:
            return _post_help_request(db, link, discord_user_id, payload, schedule)
        if custom_id.startswith(discord_help.EDIT_FORM):
            return _save_help_request(db, link, payload, custom_id, schedule)
        return reply("This form doesn't do anything any more.")
    if payload["type"] != APPLICATION_COMMAND:
        return reply("lobot doesn't know how to answer that.")

    data = payload["data"]
    name = data["name"]
    if name == "link":
        return reply("Link your Discord account to NEXUS:", components=_link_row())
    if name == "whoami":
        return _whoami(db, link, discord_user_id)
    if name == "request":
        return _open_help_form(db, link, discord_user_id)
    if name in ("reopen", "resolve", "edit"):
        request = _help_request(db, link, payload)
        if request is None:
            forum_id = _help_forum_id(db, link)
            where = f"<#{forum_id}>" if forum_id else "#help"
            return reply(f"Run {mention(name)} in a help request's post in {where}.")
        if name == "edit":
            return _edit_form(db, link, payload, request)
        resolved = name == "resolve"
        if (request.resolved_at is not None) == resolved:
            return reply(f"This request is already {'resolved' if resolved else 'open'}.")
        return _set_request_resolved(db, link, payload, request, resolved, schedule) or reply(
            "Resolved." if resolved else "Reopened."
        )
    if name in STAFF_COMMANDS:
        options = {o["name"]: o.get("value") for o in data.get("options", [])}
        return _staff_command(db, link, discord_user_id, name, options, payload, schedule)
    return reply("lobot doesn't know that command.")


def _load_command_ids(schedule: Schedule) -> None:
    """Looks up lobot's command ids in the background, once per process, so later replies can
    show clickable commands. A failed lookup is retried a few minutes later."""
    global _command_ids_retry_at
    with _cooldowns_lock:
        if discord_commands.ids_known() or time.monotonic() < _command_ids_retry_at:
            return
        _command_ids_retry_at = time.monotonic() + COMMAND_IDS_RETRY_SECONDS
    schedule(_fetch_command_ids)


async def _fetch_command_ids() -> None:
    try:
        discord_commands.remember_ids(await discord_rest.get_rest().commands())
    except Exception:
        discord_rest.log_failure(log, "Couldn't look up lobot's command ids")


def _cooldown(clicks: dict[tuple[int, int], float], key: tuple[int, int], seconds: int) -> int:
    """Seconds before this person may do it again; 0 means go ahead, and records it."""
    with _cooldowns_lock:
        now = time.monotonic()
        last = clicks.get(key)
        if last is not None and now - last < seconds:
            return int(seconds - (now - last)) + 1
        for old in [k for k, t in clicks.items() if now - t >= seconds]:
            del clicks[old]
        clicks[key] = now
        return 0


def _verify(db: Session, link: DiscordGuildLink, discord_user_id: str) -> dict[str, Any]:
    user = _nexus_user(db, discord_user_id)
    if user is None:
        return reply(
            "Link your Discord account to NEXUS first. Once it's linked, you're verified "
            "automatically.",
            components=_link_row(),
        )
    inactive = _inactive(user)
    if inactive is not None:
        return inactive
    if not is_eligible(db, link, user):
        where = f"{tournament_display_name(link.tournament)} ({link.track.name})"
        membership = get_membership_by_user(db, link.tournament_id, user.id)
        if membership is not None and membership.is_pending:
            return reply(
                f"You haven't accepted your invitation to {where} yet. Once you accept it in "
                "NEXUS, you're verified automatically."
            )
        return reply(
            f"Your NEXUS account ({user_label(user)}) doesn't have a role or assignment in {where}. "
            "Contact the tournament director."
        )
    if link.built_at is None:
        # The drain skips an unbuilt server; the build's closing full sync verifies everyone.
        return reply(
            "lobot hasn't finished setting up this server yet. You'll be verified automatically "
            "once it has."
        )
    mark_member(db, link.id, int(discord_user_id))
    db.commit()
    return reply("You're verified. Your channels will appear in a few seconds.")


def _staff_refusal(
    db: Session, link: DiscordGuildLink, discord_user_id: str
) -> dict[str, Any] | None:
    user = _nexus_user(db, discord_user_id)
    if user is None:
        return reply("Link your NEXUS account first.", components=_link_row())
    inactive = _inactive(user)
    if inactive is not None:
        return inactive
    if not has_permission(user, link.tournament_id, MANAGE_DISCORD, db):
        return reply("You need the Manage Discord permission in NEXUS to run this.")
    return None


def _staff_command(
    db: Session,
    link: DiscordGuildLink,
    discord_user_id: str,
    name: str,
    options: dict[str, Any],
    payload: dict[str, Any],
    schedule: Schedule,
) -> dict[str, Any]:
    refusal = _staff_refusal(db, link, discord_user_id)
    if refusal is not None:
        return refusal
    if name == "reset" and len(options) > 1:
        return reply("Pick a role or a channel to reset, not both.")
    if name != "setup" and link.built_at is None:
        return reply(f"Run {mention('setup')} first.")
    if name == "setup" and link.built_at is not None:
        return reply(ALREADY_BUILT)
    if name == "sync":
        mark_full(db, link.id)
        db.commit()
        message = "Sync queued. The server catches up with NEXUS in a few seconds."
        if link.last_sync_error:
            message += f"\nThe last sync failed: {link.last_sync_error}"
        elif link.last_sync_warning:
            message += f"\nThe last sync finished with a warning: {link.last_sync_warning}"
        return reply(message)

    target = None
    if name == "delete-archived":
        target = ARCHIVED_TARGET
    elif "role" in options:
        target = Target("role", int(options["role"]))
    elif "channel" in options:
        target = Target("channel", int(options["channel"]))
    title = f"/reset {target.kind}" if name == "reset" and target else f"/{name}"
    schedule(
        _send_preview,
        link.id,
        name != "setup",
        target,
        f"d{discord_user_id}",
        title,
        payload["token"],
    )
    return deferred_reply()


def settings_url(tournament_id: int) -> str:
    return frontend_redirect(f"/dashboard/tournaments/{tournament_id}/settings/discord")


async def _edit(token: str, payload: dict[str, Any]) -> None:
    payload.setdefault("allowed_mentions", {"parse": []})
    try:
        await discord_rest.get_rest().edit_interaction_reply(token, payload)
    except discord_rest.InteractionReplyError as exc:
        log.warning("%s", exc)


async def _send_preview(
    link_id: int, reset: bool, target: Target | None, actor: str, title: str, token: str
) -> None:
    try:
        plan, snapshot, _ = await discord_build.prepare(
            link_id, reset=reset, target=target, session_scope=discord_build.default_session_scope
        )
    except Exception:
        log.exception("Couldn't preview a build for link %s", link_id)
        await _edit(token, {"content": "lobot couldn't read this server. Try again."})
        return
    if plan.empty and not plan.warnings:
        await _edit(token, {"content": NOTHING_TO_CHANGE})
        return
    if target == ARCHIVED_TARGET:
        guide = f"{STAFF_GUIDE_URL}#delete-archived-channels"
    elif reset:
        guide = f"{STAFF_GUIDE_URL}#reset-to-defaults"
    else:
        guide = f"{STAFF_GUIDE_URL}#build-the-server"
    # NEXUS has no page for deleting Archived, so that preview can't point to a full list.
    full_list = None if target == ARCHIVED_TARGET else settings_url(snapshot.tournament_id)
    content = discord_summary(plan, f"Preview of {title}", full_list, guide)
    buttons = [button("Cancel", "nexus:cancel", SECONDARY_STYLE)]
    if not plan.blocked and not plan.empty:
        custom_id = "nexus:go:" + sign(link_id, reset, target, actor, plan)
        buttons.insert(0, button("Confirm", custom_id, DANGER_STYLE if reset else PRIMARY_STYLE))
    await _edit(token, {"content": content, "components": [action_row(*buttons)]})


def _confirm(
    db: Session,
    link: DiscordGuildLink,
    discord_user_id: str,
    token: str,
    payload: dict[str, Any],
    schedule: Schedule,
) -> dict[str, Any]:
    try:
        preview = verify(token)
    except PreviewExpired:
        return update("This preview expired. Run the command again.")
    if preview is None or preview.link_id != link.id:
        return update("This preview isn't valid. Run the command again.")
    if preview.actor != f"d{discord_user_id}":
        return reply("Only the person who ran the command can confirm it.")
    refusal = _staff_refusal(db, link, discord_user_id)
    if refusal is not None:
        return refusal
    if not preview.reset and link.built_at is not None:
        return update(ALREADY_BUILT)
    claim = claim_build(db, link.id)
    if claim is None:
        return update("lobot is already building or syncing this server. Try again in a moment.")
    schedule(_run_and_report, claim, preview, payload["token"])
    return update(f"{_doing(preview)}… This can take a few minutes.")


def _doing(preview: PreviewToken) -> str:
    return "Deleting" if preview.target == ARCHIVED_TARGET else "Building"


async def _run_and_report(claim: BuildClaim, preview: PreviewToken, token: str) -> None:
    last = 0.0

    async def progress(done: int, total: int) -> None:
        nonlocal last
        now = time.monotonic()
        if done < total and now - last >= PROGRESS_INTERVAL_SECONDS:
            last = now
            await _edit(token, {"content": f"{_doing(preview)}… {done} of {total} steps done."})

    error, outcome = await discord_build.run_build(
        claim.link_id,
        reset=preview.reset,
        target=preview.target,
        session_scope=discord_build.default_session_scope,
        previewed=preview.digest,
        claim=claim,
        progress=progress,
    )
    if error == discord_build.PLAN_CHANGED:
        content = (
            "The server or NEXUS changed since the preview, so nothing was done. "
            "Run the command again for a new preview."
        )
    elif error:
        content = f"The build stopped: {error}\nRun the command again to pick up where it left off."
    elif preview.target == ARCHIVED_TARGET:
        content = "Done. lobot makes a new Archived category the next time it archives a channel."
    else:
        content = "Done. Members' roles will update over the next few seconds."
    if not error and (warning := discord_build.sync_warning(set(), outcome)):
        content += f"\n{warning}"
    await _edit(token, {"content": content[:2000]})


def _whoami(db: Session, link: DiscordGuildLink, discord_user_id: str) -> dict[str, Any]:
    user = _nexus_user(db, discord_user_id)
    if user is None:
        return reply("Your Discord account isn't linked to NEXUS.", components=_link_row())
    inactive = _inactive(user)
    if inactive is not None:
        return inactive
    tournament = link.tournament
    track = link.track
    where = f"{tournament_display_name(tournament)} ({track.name})"
    lines = [f"You're linked to NEXUS as **{user_label(user)}**."]
    if tournament.owner_id == user.id:
        lines.append(f"You own {where}.")

    membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == user.id,
            TournamentMembership.tournament_id == tournament.id,
        )
        .first()
    )
    if membership is not None and membership.is_pending:
        lines.append(f"You haven't accepted your invitation to {where} yet.")
        return reply("\n".join(lines))
    rows = [
        row
        for row in (membership.track_assignments if membership else [])
        if row.is_tournament_wide or row.tournament_track_id == track.id
    ]
    if not rows:
        if tournament.owner_id != user.id:
            lines.append(f"You don't have a role or assignment in {where}.")
        return reply("\n".join(lines))

    lines.append(f"**Roles** in {where}: {_role_summary(rows)}")
    events = _event_lines(rows)
    if events:
        lines.append("**Events:**")
        lines.extend(events)
    return reply("\n".join(lines))


def _role_summary(rows: list[TournamentTrackAssignment]) -> str:
    wide = {row.role_id for row in rows if row.is_tournament_wide}
    roles = sorted(
        {row.role_id: row.role for row in rows}.values(), key=lambda r: (r.rank, r.label)
    )
    return ", ".join(
        f"{role.label} (tournament-wide)" if role.id in wide else role.label for role in roles
    )


def _event_lines(rows: list[TournamentTrackAssignment]) -> list[str]:
    events = [
        (event, row.tournament_shift) for row in rows if (event := row.tournament_event) is not None
    ]
    events.sort(
        key=lambda pair: (
            pair[1].start.timestamp() if pair[1] else 0.0,
            event_name_with_division(pair[0]),
        )
    )
    lines = []
    for event, shift in events:
        line = f"• {event_name_with_division(event)}"
        if shift is not None:
            # Discord renders <t:...> in each reader's own time zone.
            start, end = int(shift.start.timestamp()), int(shift.end.timestamp())
            line += f", {shift.label}: <t:{start}:f> to <t:{end}:t>"
        lines.append(line)
    return lines


# -- #help ---------------------------------------------------------------------------------

HELP_POST_BUTTONS = {
    discord_help.RESOLVE_BUTTON,
    discord_help.REOPEN_BUTTON,
    discord_help.EDIT_BUTTON,
}


def _volunteer(db: Session, link: DiscordGuildLink, discord_user_id: str) -> User | dict[str, Any]:
    """The NEXUS user asking for help, or the reply refusing them."""
    user = _nexus_user(db, discord_user_id)
    if user is None:
        return reply("Link your NEXUS account first.", components=_link_row())
    inactive = _inactive(user)
    if inactive is not None:
        return inactive
    if not is_eligible(db, link, user):
        return reply("You need a role or assignment in this tournament to request help.")
    return user


def _help_forum_id(db: Session, link: DiscordGuildLink) -> int | None:
    return (
        db.query(DiscordManagedChannel.discord_channel_id)
        .filter_by(link_id=link.id, key=HELP_KEY, archived=False)
        .scalar()
    )


def _open_help_form(db: Session, link: DiscordGuildLink, discord_user_id: str) -> dict[str, Any]:
    user = _volunteer(db, link, discord_user_id)
    if not isinstance(user, User):
        return user
    # Checked before the form too, so no one fills it in for nothing.
    if _help_forum_id(db, link) is None:
        return reply("#help isn't set up in this server yet.")
    events = discord_help.requester_events(db, link, user.id)
    return modal(discord_help.NEW_FORM, "Create Request", discord_help.form(events))


def _post_help_request(
    db: Session,
    link: DiscordGuildLink,
    discord_user_id: str,
    payload: dict[str, Any],
    schedule: Schedule,
) -> dict[str, Any]:
    user = _volunteer(db, link, discord_user_id)
    if not isinstance(user, User):
        return user
    events = discord_help.requester_events(db, link, user.id)
    answers = discord_help.read_form(form_values(payload["data"]), events)
    if isinstance(answers, str):
        return reply(answers)
    forum_id = _help_forum_id(db, link)
    if forum_id is None:
        return reply("#help isn't set up in this server yet.")
    cooldown_key = (link.guild_id, int(discord_user_id))
    wait = _cooldown(_help_posts, cooldown_key, HELP_COOLDOWN_SECONDS)
    if wait:
        return reply(f"You just posted a request. Try again in {wait} s.")

    request = DiscordHelpRequest(
        link_id=link.id,
        requester_discord_id=int(discord_user_id),
        tournament_event_id=answers.event_id,
        urgency=answers.urgency,
        title=answers.title,
        details=answers.details,
    )
    event = next((e for e in events if e.id == answers.event_id), None)
    runners = discord_help.runners_for(db, link, answers.event_id)
    message, listed = discord_help.post_message(
        request, event, discord_help.location(db, link, event), runners
    )
    # The requester is pinged too, and the runners here only when the post lists them. Discord
    # refuses a repeated id, as when the requester is a runner.
    pinged = dict.fromkeys([discord_user_id, *(discord_help.pings(runners) if listed else [])])
    message["allowed_mentions"] = {"parse": [], "users": list(pinged)[: discord_help.MAX_PINGS]}
    overflow = None if listed else discord_help.runner_pings("**Zone runners:**", runners)
    schedule(
        _create_help_post,
        request,
        forum_id,
        discord_help.thread_name(event, answers.title),
        message,
        overflow,
        payload["token"],
        cooldown_key,
    )
    return deferred_reply()


async def _help_tags(forum_id: int) -> dict[str, str]:
    forum = await discord_rest.get_rest().channel(forum_id) or {}
    return {t["name"]: t["id"] for t in forum.get("available_tags", [])}


def _applied(tags: dict[str, str], urgency: str, resolved: bool) -> list[str]:
    # A resolved post drops its urgency tag, so filtering by urgency finds only open requests.
    name = discord_help.RESOLVED if resolved else discord_help.URGENCIES[urgency]
    return [tags[name]] if name in tags else []


UNPINGED = "lobot couldn't ping the zone runners, so let them know."


async def _create_help_post(
    request: DiscordHelpRequest,
    forum_id: int,
    name: str,
    message: dict[str, Any],
    overflow: dict[str, Any] | None,
    token: str,
    cooldown_key: tuple[int, int],
) -> None:
    """Posts the request, then `overflow`, the runners' pings when the post can't list them."""
    rest = discord_rest.get_rest()
    try:
        tags = await _help_tags(forum_id)
        post = await rest.create_forum_post(
            forum_id,
            name=name,
            message=message,
            applied_tags=_applied(tags, request.urgency, resolved=False),
            # The longest Discord allows: an archived post's buttons don't work for most members.
            auto_archive_duration=10080,
        )
    except Exception:
        discord_rest.log_failure(log, "Couldn't post a help request for link %s", request.link_id)
        await _help_post_failed(token, cooldown_key)
        return
    thread_id = request.thread_id = int(post["id"])

    def save() -> None:
        with discord_build.default_session_scope() as db:
            db.add(request)
            db.commit()

    # The commit expires `request` and the session then closes, so it can't be read after this.
    try:
        await asyncio.to_thread(save)
    except Exception:
        # A post with no row would answer every button with "no record", so it goes too.
        discord_rest.log_failure(log, "Couldn't save help request %s", thread_id)
        try:
            await rest.delete_channel(thread_id)
        except Exception:
            discord_rest.log_failure(log, "Couldn't delete unsaved help request %s", thread_id)
        await _help_post_failed(token, cooldown_key)
        return
    content = f"Posted: <#{thread_id}>"
    if overflow is not None:
        try:
            await rest.send_message(thread_id, overflow)
        except Exception:
            discord_rest.log_failure(
                log, "Couldn't ping the runners for help request %s", thread_id
            )
            content += f". {UNPINGED}"
    try:
        await rest.pin_message(thread_id, thread_id)
    except Exception:
        discord_rest.log_failure(log, "Couldn't pin help request %s", thread_id)
    await _edit(token, {"content": content})


async def _help_post_failed(token: str, cooldown_key: tuple[int, int]) -> None:
    with _cooldowns_lock:
        _help_posts.pop(cooldown_key, None)
    await _edit(token, {"content": "lobot couldn't post your request. Try again."})


def _help_request(
    db: Session, link: DiscordGuildLink, payload: dict[str, Any]
) -> DiscordHelpRequest | None:
    return (
        db.query(DiscordHelpRequest)
        .filter_by(link_id=link.id, thread_id=int(payload["channel_id"]))
        .first()
    )


def _is_staff(payload: dict[str, Any]) -> bool:
    # The member's permissions in this channel, as Discord computed them.
    return bool(int(payload["member"].get("permissions", 0)) & (ADMINISTRATOR | MANAGE_THREADS))


def _is_requester(payload: dict[str, Any], request: DiscordHelpRequest) -> bool:
    return int(payload["member"]["user"]["id"]) == request.requester_discord_id


def _runs_request(
    db: Session, link: DiscordGuildLink, payload: dict[str, Any], request: DiscordHelpRequest
) -> bool:
    """Whether the clicker is one of the runners the request pinged."""
    user = _nexus_user(db, str(payload["member"]["user"]["id"]))
    if user is None or user.status != "active":
        return False
    runners = discord_help.runners_for(db, link, request.tournament_event_id)
    return any(r.user_id == user.id for r in runners)


def _form_events(
    db: Session, link: DiscordGuildLink, request: DiscordHelpRequest
) -> list[TournamentEvent]:
    """The events an edit can pick: the requester's own, and the request's current one."""
    requester = _nexus_user(db, str(request.requester_discord_id))
    events = discord_help.requester_events(db, link, requester.id) if requester else []
    if request.event is not None and request.event not in events:
        events = [*events[: discord_help.MAX_EVENTS - 1], request.event]
    return events


def _help_post_button(
    db: Session,
    link: DiscordGuildLink,
    payload: dict[str, Any],
    custom_id: str,
    schedule: Schedule,
) -> dict[str, Any]:
    request = _help_request(db, link, payload)
    if request is None:
        return reply("lobot has no record of this request.")
    if custom_id == discord_help.EDIT_BUTTON:
        return _edit_form(db, link, payload, request)
    resolved = custom_id == discord_help.RESOLVE_BUTTON
    return _set_request_resolved(db, link, payload, request, resolved, schedule) or (
        deferred_update()
    )


def _edit_form(
    db: Session, link: DiscordGuildLink, payload: dict[str, Any], request: DiscordHelpRequest
) -> dict[str, Any]:
    if not (_is_requester(payload, request) or _is_staff(payload)):
        return reply("Only the original poster, or staff, can edit this request.")
    if request.resolved_at is not None:
        return reply("Reopen this request before editing it.")
    fields = discord_help.form(_form_events(db, link, request), request)
    return modal(discord_help.edit_form_id(request), "Edit Request", fields)


def _set_request_resolved(
    db: Session,
    link: DiscordGuildLink,
    payload: dict[str, Any],
    request: DiscordHelpRequest,
    resolved: bool,
    schedule: Schedule,
) -> dict[str, Any] | None:
    """Resolves or reopens the request for a button or command, or returns the refusal."""
    allowed = (
        _is_requester(payload, request)
        or _is_staff(payload)
        or _runs_request(db, link, payload, request)
    )
    if not allowed:
        return reply("Only the original poster, the zone runners, or staff can do that.")
    status = None
    if (request.resolved_at is not None) != resolved:
        request.resolved_at = utcnow() if resolved else None
        db.commit()
        status = discord_help.status_line(int(payload["member"]["user"]["id"]), resolved)
    # Scheduled even when nothing changed, so a click repairs a post that missed an update.
    schedule(_show_resolved, request.id, request.thread_id, status)
    return None


class _PostGone(Exception):
    pass


def _post_view(request_id: int) -> tuple[dict[str, Any], str, str, bool] | None:
    """The request's post as its row stands: first message, title, urgency, and whether it's
    resolved."""
    with discord_build.default_session_scope() as db:
        request = db.get(DiscordHelpRequest, request_id)
        if request is None:
            return None
        link, event = request.link, request.event
        resolved = request.resolved_at is not None
        message, _ = discord_help.post_message(
            request,
            event,
            discord_help.location(db, link, event),
            discord_help.runners_for(db, link, request.tournament_event_id),
            resolved,
        )
        return message, discord_help.thread_name(event, request.title), request.urgency, resolved


async def _show_post(request_id: int, thread_id: int) -> float | None:
    """Redraws the post from its row, one redraw per post at a time. Returns how long Discord
    holds the rename, if it does."""
    async with _post_lock(thread_id):
        return await _redraw(request_id, thread_id)


def _post_lock(thread_id: int) -> asyncio.Lock:
    return _redraw_locks.setdefault(thread_id, asyncio.Lock())


async def _redraw(request_id: int, thread_id: int) -> float | None:
    rest = discord_rest.get_rest()
    view = await asyncio.to_thread(_post_view, request_id)
    thread = await rest.channel(thread_id)
    if view is None or thread is None:
        raise _PostGone
    message, name, urgency, resolved = view
    tags = await _help_tags(int(thread["parent_id"]))
    ours = {tags[tag] for tag in discord_help.TAGS if tag in tags}
    # applied_tags replaces them all, so staff's own tags stay, within Discord's 5 a post.
    applied = _applied(tags, urgency, resolved)
    kept = [t for t in thread.get("applied_tags", []) if t not in ours][: 5 - len(applied)]
    await rest.edit_channel(thread_id, applied_tags=[*kept, *applied], archived=False)
    await rest.edit_message(thread_id, thread_id, {**message, "allowed_mentions": {"parse": []}})
    if thread.get("name") != name:
        return await rest.rename_channel(thread_id, name)
    return None


async def _show_resolved(request_id: int, thread_id: int, status: str | None) -> None:
    """Redraws the post, then posts `status` even if the redraw failed, since a later repair has
    no status to post; then waits out a rename Discord holds."""
    wait = None
    try:
        wait = await _show_post(request_id, thread_id)
    except _PostGone:
        return
    except Exception:
        discord_rest.log_failure(log, "Couldn't update help request %s", thread_id)
    if status is not None:
        try:
            await discord_rest.get_rest().send_message(
                thread_id, {"content": status, "allowed_mentions": {"parse": []}}
            )
        except Exception:
            discord_rest.log_failure(log, "Couldn't post the status of help request %s", thread_id)
    if wait is not None:
        await _rename_later(request_id, thread_id, wait)


def _save_help_request(
    db: Session,
    link: DiscordGuildLink,
    payload: dict[str, Any],
    custom_id: str,
    schedule: Schedule,
) -> dict[str, Any]:
    request = _help_request(db, link, payload)
    if request is None:
        return reply("lobot has no record of this request.")
    if not (_is_requester(payload, request) or _is_staff(payload)):
        return reply("Only the original poster, or staff, can edit this request.")
    if request.resolved_at is not None:
        return reply("Reopen this request before editing it.")
    if custom_id != discord_help.edit_form_id(request):
        return reply("This request changed since you opened the form. Open it again.")
    events = _form_events(db, link, request)
    answers = discord_help.read_form(form_values(payload["data"]), events)
    if isinstance(answers, str):
        return reply(answers)
    event = next((e for e in events if e.id == answers.event_id), None)
    # Edits don't ping, so a request moved to another zone pings that zone's runners. A request
    # that pinged every runner on the track, as Other does, already reached them.
    notice = None
    if answers.event_id != request.tournament_event_id:
        moved = f"This request is now about **{discord_help.event_label(event)}**."
        notice = {"content": moved, "allowed_mentions": {"parse": []}}
        old_zone = discord_help.pinged_zone(db, link, request.tournament_event_id)
        new_zone = discord_help.pinged_zone(db, link, answers.event_id)
        if old_zone is not None and new_zone != old_zone:
            runners = discord_help.runners_for(db, link, answers.event_id)
            notice = discord_help.runner_pings(f"{moved} Zone runners:", runners)
            editor = (link.guild_id, int(payload["member"]["user"]["id"]))
            wait = _cooldown(_help_moves, editor, HELP_COOLDOWN_SECONDS)
            if wait:
                return reply(f"You just moved a request. Try again in {wait} s.")
    request.urgency = answers.urgency
    request.tournament_event_id = answers.event_id
    request.title = answers.title
    request.details = answers.details
    db.commit()
    schedule(_update_help_post, request.id, request.thread_id, notice, payload["token"])
    return deferred_reply()


async def _update_help_post(
    request_id: int, thread_id: int, notice: dict[str, Any] | None, token: str
) -> None:
    """Redraws the post, then sends `notice`, the event change and any pings, since an edit's new
    mentions don't notify anyone."""
    wait = None
    try:
        wait = await _show_post(request_id, thread_id)
    except _PostGone:
        await _edit(token, {"content": "This post was deleted."})
        return
    except Exception:
        discord_rest.log_failure(log, "Couldn't edit help request %s", thread_id)
        message = "lobot couldn't update your post. Try again."
    else:
        message = "Saved."
        if wait is not None:
            minutes = max(1, math.ceil(wait / 60))
            message += (
                " Discord limits how often a post can be renamed, so the new title shows in "
                f"about {minutes} minute{'' if minutes == 1 else 's'}."
            )
    # A retry finds the event already saved and pings no one, so a failed redraw can't skip these.
    if notice is not None:
        try:
            await discord_rest.get_rest().send_message(thread_id, notice)
        except Exception:
            discord_rest.log_failure(log, "Couldn't post the move of help request %s", thread_id)
            if notice["allowed_mentions"].get("users"):
                message += f" {UNPINGED}"
    await _edit(token, {"content": message})
    if wait is not None:
        await _rename_later(request_id, thread_id, wait)


async def _rename_later(request_id: int, thread_id: int, wait: float) -> None:
    """Renames the post once Discord allows, to the title saved by then, so the last edit's
    title wins. In process only: a restart drops it, and the next edit, resolve, or reopen
    renames the post."""
    with _cooldowns_lock:
        if thread_id in _renames_pending:
            return
        _renames_pending.add(thread_id)
    rest = discord_rest.get_rest()
    try:
        held: float | None = wait
        while held is not None:
            await sleep(held)
            # Takes turns with redraws, so a newer edit's rename can't land before this one.
            async with _post_lock(thread_id):
                view = await asyncio.to_thread(_post_view, request_id)
                thread = await rest.channel(thread_id)
                if view is None or thread is None or thread.get("name") == view[1]:
                    return
                held = await rest.rename_channel(thread_id, view[1])
    except Exception:
        discord_rest.log_failure(log, "Couldn't rename help request %s", thread_id)
    finally:
        with _cooldowns_lock:
            _renames_pending.discard(thread_id)
