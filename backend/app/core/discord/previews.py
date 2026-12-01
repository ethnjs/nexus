"""Confirming a build preview. Confirm carries a signed token naming the server's link, the kind
of build, who asked, and the plan's digest, so only they can confirm it, only for 10 minutes, and
only while the plan is the one they saw. Compact, because a Discord button's custom_id holds at
most 100 characters."""

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass

from app.core.config import get_settings
from app.core.discord.build import Plan, Target

EXPIRY_SECONDS = 600
TARGET_KINDS = {kind[0]: kind for kind in ("role", "channel", "archived")}
DISCORD_ITEMS_PER_GROUP = 10
DISCORD_MESSAGE_LIMIT = 2000


@dataclass(frozen=True)
class PreviewToken:
    link_id: int
    reset: bool
    target: Target | None
    # "u<NEXUS user id>" from NEXUS, "d<Discord user id>" from Discord.
    actor: str
    digest: str
    issued_at: int


def _signature(message: str) -> str:
    key = get_settings().oauth_state_secret.encode()
    digest = hmac.new(key, f"discord-build|{message}".encode(), hashlib.sha256).digest()[:12]
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def sign(link_id: int, reset: bool, target: Target | None, actor: str, plan: Plan) -> str:
    scope = f"{target.kind[0]}{target.id}" if target else ""
    message = f"{link_id}.{int(reset)}.{scope}.{actor}.{plan.digest()}.{int(time.time())}"
    return f"{message}.{_signature(message)}"


class PreviewExpired(Exception):
    pass


def verify(token: str) -> PreviewToken | None:
    """The token's contents, or None if it was tampered with. Raises PreviewExpired if it's
    genuine but older than 10 minutes."""
    message, _, signature = token.rpartition(".")
    if not message or not hmac.compare_digest(signature, _signature(message)):
        return None
    try:
        link_id, reset, scope, actor, digest, issued_at = message.split(".")
        target = None
        if scope:
            target = Target(TARGET_KINDS[scope[0]], int(scope[1:]))
        parsed = PreviewToken(int(link_id), reset == "1", target, actor, digest, int(issued_at))
    except (ValueError, KeyError):
        return None
    if time.time() - parsed.issued_at > EXPIRY_SECONDS:
        raise PreviewExpired
    return parsed


NOTHING_TO_CHANGE = "Nothing to change. This server already matches NEXUS."


def discord_summary(plan: Plan, title: str, settings_url: str | None, guide_url: str) -> str:
    """The preview as one Discord message, in the settings page's order: what stops or limits the
    build first, so a long list of changes can't push it past the length limit, then the changes:
    up to 10 a heading when `settings_url`, where NEXUS shows the full list, is given, and
    otherwise as many as fit."""
    lines = [f"**{title}**"]
    if plan.blockers:
        lines.append("\n**Can't continue**")
        lines.extend(f"• {b}" for b in plan.blockers)
    if plan.warnings:
        lines.append("\n**Warnings**")
        lines.extend(f"• {w}" for w in plan.warnings)
    groups = plan.groups()
    if not groups and not plan.blockers:
        lines.append(f"\n{NOTHING_TO_CHANGE}")
    # Angle brackets stop Discord from unfurling the guide into an embed.
    full_list = f"\nFull list in NEXUS: {settings_url}" if settings_url else ""
    footer = f"\n{full_list}\nHow this works: <{guide_url}>"
    if settings_url:
        for heading, items in groups:
            lines.append(f"\n**{heading}**")
            lines.extend(f"• {item}" for item in items[:DISCORD_ITEMS_PER_GROUP])
            if len(items) > DISCORD_ITEMS_PER_GROUP:
                lines.append(f"…and {len(items) - DISCORD_ITEMS_PER_GROUP} more")
    else:
        _add_while_room(lines, groups, DISCORD_MESSAGE_LIMIT - len(footer))
    text = "\n".join(lines)
    if len(text) + len(footer) > DISCORD_MESSAGE_LIMIT:
        text = text[: DISCORD_MESSAGE_LIMIT - len(footer) - 2] + "…"
    return text + footer


def _add_while_room(lines: list[str], groups: list[tuple[str, list[str]]], room: int) -> None:
    """Adds the groups' headings and items while `lines` stays within `room` characters, saving
    space for "…and N more" for whatever doesn't fit."""
    hidden = sum(len(items) for _, items in groups)
    reserve = len(f"\n…and {hidden} more")
    size = len("\n".join(lines))
    for heading, items in groups:
        for n, line in enumerate((f"\n**{heading}**", *(f"• {item}" for item in items))):
            is_last = n > 0 and hidden == 1
            if size + 1 + len(line) + (0 if is_last else reserve) > room:
                lines.append(f"…and {hidden} more")
                return
            lines.append(line)
            size += 1 + len(line)
            hidden -= n > 0
