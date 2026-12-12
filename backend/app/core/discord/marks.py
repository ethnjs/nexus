"""Marking servers and members dirty for the leader's drain. A mark is written in the same
transaction as the change that caused it, with a notification that wakes the drain once the
transaction commits.

Marking again an existing mark re-arms it rather than adding a row: `created_at` moves forward,
so a reconcile already running for the older change doesn't delete it on success (see drain.py).
"""

from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.discord.layout import nickname
from app.core.discord.links import CHANNEL
from app.models.discord import DiscordGuildLink, DiscordSyncMark
from app.models.models import (
    OAuthIdentity,
    OAuthProvider,
    Tournament,
    TournamentEvent,
    TournamentMembership,
    TournamentTrackAssignment,
    User,
)


def _upsert(db: Session, marks: Iterable[tuple[int, str, int | None]]) -> None:
    """Writes (link id, kind, Discord user id) marks in one statement. Each must be distinct:
    Postgres refuses an upsert that touches the same row twice. Pass several sorted, so
    concurrent writers lock rows in the same order and can't deadlock."""
    rows = [
        {
            "link_id": link_id,
            "kind": kind,
            "discord_user_id": discord_user_id,
            "attempts": 0,
            "next_attempt_at": func.clock_timestamp(),
            "created_at": func.clock_timestamp(),
        }
        for link_id, kind, discord_user_id in marks
    ]
    if not rows:
        return
    db.execute(
        insert(DiscordSyncMark)
        .values(rows)
        .on_conflict_do_update(
            constraint="uq_discord_sync_mark",
            set_={
                "attempts": 0,
                "next_attempt_at": func.clock_timestamp(),
                "created_at": func.clock_timestamp(),
            },
        )
    )
    db.execute(text("SELECT pg_notify(:channel, '')"), {"channel": CHANNEL})


def _mark(db: Session, link_id: int, kind: str, discord_user_id: int | None) -> None:
    _upsert(db, [(link_id, kind, discord_user_id)])


def mark_member(db: Session, link_id: int, discord_user_id: int) -> None:
    _mark(db, link_id, "member", discord_user_id)


def mark_structure(db: Session, link_id: int) -> None:
    _mark(db, link_id, "structure", None)


def mark_full(db: Session, link_id: int) -> None:
    _mark(db, link_id, "full", None)


def syncing_links(
    db: Session, tournament_id: int, track_ids: Iterable[int] | None = None
) -> list[DiscordGuildLink]:
    """The tournament's built servers the bot is still in; with `track_ids`, only theirs."""
    query = db.query(DiscordGuildLink).filter(
        DiscordGuildLink.tournament_id == tournament_id,
        DiscordGuildLink.built_at.isnot(None),
        DiscordGuildLink.bot_removed_at.is_(None),
    )
    if track_ids is not None:
        query = query.filter(DiscordGuildLink.track_id.in_(list(track_ids)))
    return query.all()


def discord_accounts(db: Session, user_ids: Iterable[int]) -> dict[int, int]:
    """NEXUS user id -> linked Discord user id, for those that have one."""
    rows = db.query(OAuthIdentity.user_id, OAuthIdentity.provider_account_id).filter(
        OAuthIdentity.provider == OAuthProvider.discord,
        OAuthIdentity.user_id.in_(list(user_ids)),
    )
    return {user_id: int(account) for user_id, account in rows}


def mark_servers(db: Session, tournament_id: int, kind: str, track_id: int | None = None) -> None:
    """A structure or full mark on every server of the tournament, or on one track's."""
    links = syncing_links(db, tournament_id, None if track_id is None else [track_id])
    _upsert(db, sorted((link.id, kind, None) for link in links))


def mark_structure_later(db: Session, link_id: int, delay: timedelta) -> None:
    """A structure mark due after `delay`, or sooner if one is already due. Dated now, so the
    sync that writes it doesn't settle it."""
    now = func.clock_timestamp()
    due = now + delay
    db.execute(
        insert(DiscordSyncMark)
        .values(
            link_id=link_id,
            kind="structure",
            discord_user_id=None,
            attempts=0,
            next_attempt_at=due,
            created_at=now,
        )
        .on_conflict_do_update(
            constraint="uq_discord_sync_mark",
            set_={
                "next_attempt_at": func.least(DiscordSyncMark.next_attempt_at, due),
                "created_at": now,
            },
        )
    )


def mark_catalog_rename(db: Session, event_id: int) -> None:
    """A structure mark on every server of a tournament whose events show this catalog event's
    name: those that link it without a name of their own."""
    showing = select(TournamentEvent.tournament_id).where(
        TournamentEvent.event_id == event_id, TournamentEvent.name.is_(None)
    )
    link_ids = db.scalars(
        select(DiscordGuildLink.id).where(
            DiscordGuildLink.tournament_id.in_(showing),
            DiscordGuildLink.built_at.isnot(None),
            DiscordGuildLink.bot_removed_at.is_(None),
        )
    )
    _upsert(db, sorted((link_id, "structure", None) for link_id in link_ids))


def mark_category_grouped(db: Session) -> None:
    """A structure mark on every server whose categories are the event categories, after a
    catalog change to which categories exist or hold which events."""
    link_ids = db.scalars(
        select(DiscordGuildLink.id).where(
            DiscordGuildLink.category_grouping == "category",
            DiscordGuildLink.built_at.isnot(None),
            DiscordGuildLink.bot_removed_at.is_(None),
        )
    )
    _upsert(db, sorted((link_id, "structure", None) for link_id in link_ids))


def _mark_users_on_tracks(
    db: Session, tournament_id: int, tracks_by_user: dict[int, set[int | None]]
) -> None:
    """Member marks for each user in the servers of their tracks, a None track meaning every
    server. Three queries at most, however many users."""
    if not tracks_by_user:
        return
    links = syncing_links(db, tournament_id)
    if not links:
        return
    accounts = discord_accounts(db, tracks_by_user)
    marks = {
        (link.id, "member", account)
        for user_id, account in accounts.items()
        for link in links
        if None in tracks_by_user[user_id] or link.track_id in tracks_by_user[user_id]
    }
    _upsert(db, sorted(marks))


def mark_users(
    db: Session, tournament_id: int, user_ids: Iterable[int], track_ids: Iterable[int | None]
) -> None:
    """Member marks for these users in the servers of these tracks. A None track means a
    tournament-wide row, which counts in every server of the tournament."""
    tracks = set(track_ids)
    if tracks:
        _mark_users_on_tracks(db, tournament_id, {user_id: tracks for user_id in user_ids})


def mark_memberships(
    db: Session, tournament_id: int, scopes: Iterable[tuple[int, int | None]]
) -> None:
    """Member marks from assignment rows, as (membership id, track id or None if tournament-wide)."""
    by_membership: dict[int, set[int | None]] = {}
    for membership_id, track_id in scopes:
        by_membership.setdefault(membership_id, set()).add(track_id)
    if not by_membership:
        return
    users = db.query(TournamentMembership.id, TournamentMembership.user_id).filter(
        TournamentMembership.id.in_(list(by_membership))
    )
    tracks_by_user: dict[int, set[int | None]] = {}
    for membership_id, user_id in users:
        if user_id is None:  # a guest, with no account to sync
            continue
        tracks_by_user.setdefault(user_id, set()).update(by_membership[membership_id])
    _mark_users_on_tracks(db, tournament_id, tracks_by_user)


def row_scope(row: TournamentTrackAssignment) -> tuple[int, int | None]:
    return row.membership_id, None if row.is_tournament_wide else row.tournament_track_id


def mark_role_holders(db: Session, tournament_id: int, role_id: int) -> None:
    rows = db.query(TournamentTrackAssignment).filter(TournamentTrackAssignment.role_id == role_id)
    mark_memberships(db, tournament_id, (row_scope(r) for r in rows))


def mark_event_staff(
    db: Session, tournament_id: int, event_id: int, track_ids: Iterable[int] | None = None
) -> None:
    """Member marks for everyone assigned to this event, on these tracks or all of them."""
    query = db.query(TournamentTrackAssignment).filter(
        TournamentTrackAssignment.tournament_event_id == event_id
    )
    if track_ids is not None:
        query = query.filter(TournamentTrackAssignment.tournament_track_id.in_(list(track_ids)))
    mark_memberships(db, tournament_id, (row_scope(r) for r in query))


def _account_marks(
    db: Session, user_id: int, discord_user_id: int
) -> list[tuple[int, str, int | None]]:
    """Member marks for one Discord account in every server where its NEXUS user counts: tracks
    they hold a role on, every server of a tournament where they hold a tournament-wide role or
    which they own. Member lists are never scanned."""
    rows = (
        db.query(
            TournamentMembership.tournament_id,
            TournamentTrackAssignment.tournament_track_id,
            TournamentTrackAssignment.is_tournament_wide,
        )
        .join(
            TournamentTrackAssignment,
            TournamentTrackAssignment.membership_id == TournamentMembership.id,
        )
        .filter(TournamentMembership.user_id == user_id)
        .distinct()
        .all()
    )
    wide = {t for t, _, is_wide in rows if is_wide}
    wide |= {t for (t,) in db.query(Tournament.id).filter(Tournament.owner_id == user_id)}
    tracks = {track for t, track, is_wide in rows if not is_wide and t not in wide and track}
    query = db.query(DiscordGuildLink).filter(
        DiscordGuildLink.built_at.isnot(None),
        DiscordGuildLink.bot_removed_at.is_(None),
        or_(
            DiscordGuildLink.tournament_id.in_(list(wide)),
            DiscordGuildLink.track_id.in_(list(tracks)),
        ),
    )
    return [(link.id, "member", discord_user_id) for link in query]


def mark_account_everywhere(db: Session, user_id: int, discord_user_id: int) -> None:
    _upsert(db, sorted(_account_marks(db, user_id, discord_user_id)))


def mark_user_everywhere(db: Session, user_id: int) -> None:
    """mark_account_everywhere for the user's own linked account, if any."""
    mark_users_everywhere(db, [user_id])


def mark_users_everywhere(db: Session, user_ids: Iterable[int]) -> None:
    """mark_account_everywhere for each user's linked account, written in one sorted pass."""
    accounts = discord_accounts(db, user_ids)
    marks = (
        m for user_id, account in accounts.items() for m in _account_marks(db, user_id, account)
    )
    _upsert(db, sorted(marks))


def renames(user: User, updates: Mapping[str, Any]) -> bool:
    """Whether applying `updates` would change the user's Discord nickname."""
    first = updates.get("first_name", user.first_name)
    last = updates.get("last_name", user.last_name)
    return nickname(first, last) != nickname(user.first_name, user.last_name)


def mark_if_renamed(db: Session, user: User, updates: Mapping[str, Any]) -> None:
    """Marks the user everywhere if applying `updates` would change their Discord nickname.
    Call before applying them."""
    if renames(user, updates):
        mark_user_everywhere(db, user.id)
