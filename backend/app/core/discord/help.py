"""The #help forum: volunteers post requests through a form, and lobot pings the zone runners for
the request's event. The build keeps the forum's tags and pinned guide post; the buttons and
forms are answered in interactions.py with what's here."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core.discord.layout import event_name_with_division, nickname
from app.core.rooms import room_sort_key
from app.core.tournament.zones import resolve_track_zones
from app.models.discord import DiscordGuildLink, DiscordHelpRequest
from app.models.models import (
    OAuthIdentity,
    OAuthProvider,
    TournamentEvent,
    TournamentEventTrack,
    TournamentMembership,
    TournamentTrackAssignment,
    User,
)
from app.services.discord.commands import mention
from app.services.discord.interactions import (
    COMPONENTS_V2,
    SECONDARY_STYLE,
    SUCCESS_STYLE,
    button,
    container,
    labeled,
    row,
    separator,
    string_select,
    text_display,
    text_input,
)

URGENCIES = {"non-urgent": "Non-urgent", "semi-urgent": "Semi-urgent", "urgent": "Urgent"}
RESOLVED = "Resolved"
# Post edge colors: Discord's green, yellow, red, and gray, and blurple for the guide post.
COLORS = {"non-urgent": 0x57F287, "semi-urgent": 0xFEE75C, "urgent": 0xED4245}
RESOLVED_COLOR = 0x80848E
GUIDE_COLOR = 0x5865F2
# Forum tags, name -> emoji. Moderated, so only lobot and staff can change a post's tags.
TAGS = {"Non-urgent": "🟢", "Semi-urgent": "🟡", "Urgent": "🔴", RESOLVED: "✅"}
OTHER = "other"
OTHER_LABEL = "Other"
# A select holds 25 options, and Other takes one.
MAX_EVENTS = 24
MAX_TITLE = 80
MAX_DETAILS = 1500
# Discord pings at most 100 users a message.
MAX_PINGS = 100
MAX_MESSAGE = 2000
# A COMPONENTS_V2 message holds this much text across its text displays.
MAX_LAYOUT_TEXT = 4000

# The forum's guidelines, shown above its posts while the New Post button is grayed out.
GUIDELINES = (
    "To ask for help, open the pinned post at the top and click **Create Request**. "
    "lobot posts your request here and pings the zone runners for your event."
)

OPEN_BUTTON = "nexus:help:open"
RESOLVE_BUTTON = "nexus:help:resolve"
REOPEN_BUTTON = "nexus:help:reopen"
EDIT_BUTTON = "nexus:help:edit"
NEW_FORM = "nexus:help:new"
EDIT_FORM = "nexus:help:save"

GUIDE_TITLE = "📝 Click here to create a request."
# Discord's maximum. lobot isn't held by slowmode.
GUIDE_SLOWMODE_SECONDS = 21600


def guide_post() -> dict[str, Any]:
    """The pinned post with the Create Request button, as create_forum_post's fields."""
    text = (
        "Click **Create Request** below to post a request. lobot will create a post for you and "
        "ping the zone runners for your event. Anyone verified can reply in your post.\n\n"
        "Please do not send messages in this post."
    )
    # No mention(): command ids resolve per process, so the text would flip between "/name" and
    # "</name:id>" and sync would recreate the post each time.
    return {
        "name": GUIDE_TITLE,
        "rate_limit_per_user": GUIDE_SLOWMODE_SECONDS,
        "message": {
            "flags": COMPONENTS_V2,
            "components": [
                container(
                    [text_display(text), row(button("Create Request", OPEN_BUTTON))], GUIDE_COLOR
                )
            ],
            "allowed_mentions": {"parse": []},
        },
    }


@dataclass(frozen=True)
class Runner:
    user_id: int
    name: str | None
    discord_id: int | None


def requester_events(db: Session, link: DiscordGuildLink, user_id: int) -> list[TournamentEvent]:
    """The events someone is assigned to on the server's track, by name, at most MAX_EVENTS."""
    events = (
        db.query(TournamentEvent)
        .join(
            TournamentTrackAssignment,
            TournamentTrackAssignment.tournament_event_id == TournamentEvent.id,
        )
        .join(
            TournamentMembership,
            TournamentMembership.id == TournamentTrackAssignment.membership_id,
        )
        .filter(
            TournamentMembership.user_id == user_id,
            TournamentMembership.tournament_id == link.tournament_id,
            TournamentTrackAssignment.tournament_track_id == link.track_id,
        )
        .distinct()
        .all()
    )
    return sorted(events, key=event_name_with_division)[:MAX_EVENTS]


def _runners(db: Session, link: DiscordGuildLink, zone_id: int | None) -> list[Runner]:
    """Active members assigned to the zone on the server's track, or to any zone with None."""
    query = (
        db.query(User.id, User.first_name, User.last_name, OAuthIdentity.provider_account_id)
        .join(TournamentMembership, TournamentMembership.user_id == User.id)
        .join(
            TournamentTrackAssignment,
            TournamentTrackAssignment.membership_id == TournamentMembership.id,
        )
        .outerjoin(
            OAuthIdentity,
            (OAuthIdentity.user_id == User.id) & (OAuthIdentity.provider == OAuthProvider.discord),
        )
        .filter(
            TournamentMembership.tournament_id == link.tournament_id,
            TournamentTrackAssignment.tournament_track_id == link.track_id,
            User.status == "active",
        )
    )
    if zone_id is None:
        query = query.filter(TournamentTrackAssignment.zone_id.isnot(None))
    else:
        query = query.filter(TournamentTrackAssignment.zone_id == zone_id)
    return sorted(
        {
            Runner(user_id, nickname(first, last), int(account) if account else None)
            for user_id, first, last, account in query
        },
        key=lambda r: (r.name or "", r.user_id),
    )


def _pinged(
    db: Session, link: DiscordGuildLink, event_id: int | None
) -> tuple[int | None, list[Runner]]:
    """The zone whose runners a request about this event pings, with its runners; or None and no
    one, for every runner on the track, when it has no zone or none of its runners is on
    Discord."""
    zone_id = resolve_track_zones(db, link.track_id).get(event_id) if event_id else None
    if zone_id is not None:
        runners = _runners(db, link, zone_id)
        if any(r.discord_id for r in runners):
            return zone_id, runners
    return None, []


def pinged_zone(db: Session, link: DiscordGuildLink, event_id: int | None) -> int | None:
    return _pinged(db, link, event_id)[0]


def runners_for(db: Session, link: DiscordGuildLink, event_id: int | None) -> list[Runner]:
    """Who a request about this event pings."""
    return _pinged(db, link, event_id)[1] or _runners(db, link, None)


def event_label(event: TournamentEvent | None) -> str:
    return event_name_with_division(event) if event else OTHER_LABEL


def thread_name(event: TournamentEvent | None, title: str) -> str:
    return (f"[{event_label(event)}] {title}" if event else title)[:100].rstrip()


def location(db: Session, link: DiscordGuildLink, event: TournamentEvent | None) -> str | None:
    """Where the event is on the server's track, as event locations show it: "RH 101, 102",
    with the building's short name when it has one."""
    if event is None:
        return None
    placement = (
        db.query(TournamentEventTrack)
        .filter_by(tournament_event_id=event.id, track_id=link.track_id)
        .first()
    )
    building = placement.building if placement else None
    if placement is None or building is None:
        return None
    rooms = sorted(placement.rooms, key=lambda room: room_sort_key(room.name))
    return " ".join(
        filter(None, [building.short_name or building.name, ", ".join(r.name for r in rooms)])
    )


def _named(runners: list[Runner]) -> list[str]:
    return [
        f"<@{r.discord_id}>" if r.discord_id else f"{r.name} (not on Discord)"
        for r in runners
        if r.discord_id or r.name
    ]


def post_message(
    request: DiscordHelpRequest,
    event: TournamentEvent | None,
    where: str | None,
    runners: list[Runner],
    resolved: bool = False,
) -> tuple[dict[str, Any], bool]:
    """The post's first message, without allowed_mentions, and whether it lists the runners.
    When they don't fit, it counts them, and they're pinged in a message of their own."""
    named = _named(runners)

    def summary(runners_line: str) -> str:
        state = RESOLVED if resolved else URGENCIES[request.urgency]
        return "\n".join(
            [
                f"### [{state}] {event_label(event)}",
                *([f"**Where:** {where}"] if where else []),
                f"**Requested by:** <@{request.requester_discord_id}>",
                f"**Zone runners:** {runners_line}",
            ]
        )

    head = summary(" ".join(named) or "none")
    listed = len(head) + len(request.details) <= MAX_LAYOUT_TEXT
    if not listed:
        head = summary(f"{len(named)}, too many to list here")
    layout = [
        text_display(head),
        separator(),
        # Only very long event or building names leave too little room for the details.
        text_display(request.details[: MAX_LAYOUT_TEXT - len(head)]),
        *post_buttons(resolved),
    ]
    color = RESOLVED_COLOR if resolved else COLORS[request.urgency]
    return {"flags": COMPONENTS_V2, "components": [container(layout, color)]}, listed


def runner_pings(lead: str, runners: list[Runner]) -> dict[str, Any]:
    """A message that pings the runners on Discord, after `lead`, as many as fit."""
    content = lead
    for name in _named([r for r in runners if r.discord_id]):
        if len(content) + 1 + len(name) > MAX_MESSAGE:
            break
        content += f" {name}"
    return {"content": content, "allowed_mentions": {"parse": [], "users": pings(runners)}}


def pings(runners: list[Runner]) -> list[str]:
    return [str(r.discord_id) for r in runners if r.discord_id][:MAX_PINGS]


def status_line(actor: int, resolved: bool) -> str:
    """Posted in the request when it's resolved or reopened."""
    if not resolved:
        return f"<@{actor}> reopened this request."
    return (
        f"<@{actor}> marked this request resolved. The original poster, the zone runners, or "
        f"staff can run {mention('reopen')} here to reopen it."
    )


def post_buttons(resolved: bool) -> list[dict[str, Any]]:
    if resolved:
        return [row(button("Reopen", REOPEN_BUTTON, SECONDARY_STYLE))]
    return [
        row(
            button("Mark Resolved", RESOLVE_BUTTON, SUCCESS_STYLE),
            button("Edit Request", EDIT_BUTTON, SECONDARY_STYLE),
        )
    ]


def edit_form_id(request: DiscordHelpRequest) -> str:
    """The edit form's custom_id, new each time the request changes, so the client can't restore
    a draft from before someone else's edit, and a stale form can be refused."""
    return f"{EDIT_FORM}:{int(request.updated_at.timestamp() * 1000)}"


def form(
    events: list[TournamentEvent], current: DiscordHelpRequest | None = None
) -> list[dict[str, Any]]:
    """The request form's fields, filled in from `current` when editing."""
    chosen = None
    if current is not None:
        chosen = str(current.tournament_event_id) if current.tournament_event_id else OTHER
    event_options = [
        {"label": event_label(e)[:100], "value": str(e.id), "default": str(e.id) == chosen}
        for e in events
    ]
    event_options.append(
        {
            "label": OTHER_LABEL,
            "value": OTHER,
            "description": "Not about one of your events",
            "default": chosen == OTHER,
        }
    )
    urgency_options = [
        {"label": label, "value": key, "default": current is not None and current.urgency == key}
        for key, label in URGENCIES.items()
    ]
    return [
        labeled("Urgency", string_select("urgency", urgency_options)),
        labeled("Event", string_select("event", event_options)),
        labeled(
            "Title",
            text_input("title", max_length=MAX_TITLE, value=current.title if current else None),
        ),
        labeled(
            "Details",
            text_input(
                "details",
                paragraph=True,
                max_length=MAX_DETAILS,
                value=current.details if current else None,
            ),
        ),
    ]


@dataclass(frozen=True)
class Answers:
    urgency: str
    event_id: int | None
    title: str
    details: str


def read_form(values: dict[str, str | None], events: list[TournamentEvent]) -> Answers | str:
    """The submitted answers, or why they can't be used. Only the requester's own events (or
    the request's current one, in `events`) can be picked."""
    urgency = values.get("urgency")
    event = values.get("event")
    title = " ".join((values.get("title") or "").split())[:MAX_TITLE]
    details = (values.get("details") or "").strip()[:MAX_DETAILS]
    if urgency not in URGENCIES:
        return "Pick an urgency."
    allowed = {str(e.id): e.id for e in events}
    if event != OTHER and event not in allowed:
        return "That event can't be picked any more. Open the form again."
    if not title or not details:
        return "Fill in a title and details."
    # Sync and the gateway take lobot's post with this name for the guide post.
    if title == GUIDE_TITLE:
        return "Pick a different title."
    return Answers(urgency, allowed.get(event or ""), title, details)
