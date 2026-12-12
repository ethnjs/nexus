"""The leader's sync loop. It wakes on the `discord_sync` notification that every mark sends, or
every 5 seconds, claims due marks, and reconciles them.

Claiming locks marks with FOR UPDATE SKIP LOCKED and leases them for 10 minutes, so a leader
that dies mid-reconcile leaves them to be retried rather than lost. A reconcile that succeeds
deletes only marks written before its claim: a change made while it ran re-arms its mark and is
picked up next time. A failure backs the marks off exponentially, up to an hour.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Protocol

import psycopg
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.discord import build
from app.core.discord.eligibility import DesiredMember, desired_members
from app.core.discord.guild_members import (
    forget_guild_members,
    record_guild_members,
    replace_guild_members,
)
from app.core.discord.links import CHANNEL, link_for_guild, mark_removed
from app.core.discord.reconcile import (
    all_members,
    apply_member,
    fetch_roles,
    holds_verified,
    plan_structure,
)
from app.models.discord import DiscordGuildLink, DiscordSyncMark
from app.services.discord import rest as discord_rest

log = logging.getLogger(__name__)

LEASE = timedelta(minutes=10)
BUSY_RETRY = timedelta(seconds=30)
MAX_BACKOFF = timedelta(hours=1)
BATCH = 200
# Discord rate-limits each server separately, so servers sync side by side; the cap bounds the
# database connections and threads they hold.
MAX_SERVERS = 5


@dataclass(frozen=True)
class Claimed:
    id: int
    kind: str
    discord_user_id: int | None
    attempts: int


def backoff(attempts: int) -> timedelta:
    return min(timedelta(seconds=5 * 2**attempts), MAX_BACKOFF)


def claim_marks(
    db: Session, limit: int = BATCH, *, skip: Collection[int] = ()
) -> tuple[datetime, dict[int, list[Claimed]]]:
    """Leases the due marks, grouped by server link, and returns them with the claim time. Marks
    of the links in `skip` are left for later."""
    now = db.scalar(select(func.clock_timestamp()))
    assert now is not None
    query = db.query(DiscordSyncMark).filter(DiscordSyncMark.next_attempt_at <= now)
    if skip:
        query = query.filter(DiscordSyncMark.link_id.notin_(list(skip)))
    rows = (
        query.order_by(DiscordSyncMark.next_attempt_at, DiscordSyncMark.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .all()
    )
    by_link: dict[int, list[Claimed]] = {}
    for row in rows:
        row.next_attempt_at = now + LEASE
        by_link.setdefault(row.link_id, []).append(
            Claimed(row.id, row.kind, row.discord_user_id, row.attempts)
        )
    db.commit()
    return now, by_link


def _lock(db: Session, ids: list[int]) -> dict[int, DiscordSyncMark]:
    """Locks marks in the order routes write them (member before structure, each sorted), so a
    route re-marking them mid-sync can't deadlock with the drain."""
    rows = (
        db.query(DiscordSyncMark)
        .filter(DiscordSyncMark.id.in_(ids))
        .order_by(DiscordSyncMark.kind, DiscordSyncMark.link_id, DiscordSyncMark.discord_user_id)
        .with_for_update()
        .populate_existing()
        .all()
    )
    return {row.id: row for row in rows}


def _settle(db: Session, ids: list[int], claimed_at: datetime) -> None:
    _lock(db, ids)
    db.query(DiscordSyncMark).filter(
        DiscordSyncMark.id.in_(ids), DiscordSyncMark.created_at <= claimed_at
    ).delete(synchronize_session=False)


def _retry(
    db: Session, marks: list[Claimed], claimed_at: datetime, delay: timedelta | None = None
) -> None:
    now = db.scalar(select(func.clock_timestamp()))
    assert now is not None
    rows = _lock(db, [m.id for m in marks])
    for mark in marks:
        row = rows.get(mark.id)
        # One rewritten after the claim is a new change: it stays due now with a fresh count.
        if row is None or row.created_at > claimed_at:
            continue
        if delay is None:
            row.attempts = mark.attempts + 1
            row.next_attempt_at = now + backoff(mark.attempts)
        else:
            row.next_attempt_at = now + delay


class Syncer:
    """Reconciles claimed marks, each server in its own task, so a server waiting out a rate
    limit doesn't hold up the others. Database work runs in threads, never on the event loop."""

    def __init__(
        self,
        session_scope: build.SessionScope = build.default_session_scope,
        *,
        max_servers: int = MAX_SERVERS,
    ) -> None:
        self._scope = session_scope
        self._slots = asyncio.Semaphore(max_servers)
        self._running: dict[int, asyncio.Task[None]] = {}

    async def _in_db[T](self, fn: Callable[[Session], T]) -> T:
        def run() -> T:
            with self._scope() as db:
                result = fn(db)
                db.commit()
                return result

        return await asyncio.to_thread(run)

    async def start_pending(self) -> None:
        """Starts a sync for every server with due marks. A server already syncing keeps its new
        marks until it finishes, so no server ever has two syncs at once."""
        while True:
            claim = partial(claim_marks, skip=set(self._running))
            claimed_at, by_link = await self._in_db(claim)
            for link_id, marks in by_link.items():
                self._running[link_id] = asyncio.create_task(
                    self._sync_in_slot(link_id, marks, claimed_at)
                )
            if sum(len(m) for m in by_link.values()) < BATCH:
                return

    async def run_pending(self) -> None:
        """Syncs every server with due marks, and returns once they're all done."""
        await self.start_pending()
        await asyncio.gather(*self._running.values())

    async def stop(self) -> None:
        tasks = list(self._running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _sync_in_slot(self, link_id: int, marks: list[Claimed], claimed_at: datetime) -> None:
        try:
            async with self._slots:
                await self.sync_link(link_id, marks, claimed_at)
        except Exception:
            # Only the database failing gets here; the marks' lease runs out and they're retried.
            log.exception("Discord sync for link %s failed", link_id)
        finally:
            self._running.pop(link_id, None)

    async def sync_link(self, link_id: int, marks: list[Claimed], claimed_at: datetime) -> None:
        state = await self._in_db(lambda db: _link_state(db, link_id))
        if state == "gone":
            return
        if state == "skip":
            # Builds, unarchiving and cancelled track deletions write a full mark to catch up.
            await self._in_db(lambda db: _settle(db, [m.id for m in marks], claimed_at))
            return
        if state == "busy":
            await self._in_db(lambda db: _retry(db, marks, claimed_at, BUSY_RETRY))
            return

        kinds = {m.kind for m in marks}
        try:
            if "full" in kinds or "structure" in kinds:
                synced = await self._sync_structure(link_id)
                if synced is None:
                    await self._in_db(lambda db: _retry(db, marks, claimed_at, BUSY_RETRY))
                    return
                above_bot, outcome = synced
                if "full" in kinds:
                    await self._sync_everyone(link_id, above_bot)
                else:
                    accounts = [m.discord_user_id for m in marks if m.kind == "member"]
                    await self._sync_members(link_id, accounts, above_bot)
        except Exception as exc:
            if discord_rest.unknown_guild(exc):
                await self._in_db(lambda db: _gone(db, link_id, marks, claimed_at))
                return
            discord_rest.log_failure(log, "Discord sync for link %s failed", link_id)
            error = exc
            await self._in_db(lambda db: _fail(db, link_id, marks, claimed_at, error))
            return

        if "full" in kinds or "structure" in kinds:

            def done(db: Session) -> None:
                if "full" in kinds:
                    # Claimed and retrying marks. A mark dated before the claim but still due
                    # committed after it, possibly after the sync read NEXUS, so it stays.
                    ids = [
                        i
                        for (i,) in db.query(DiscordSyncMark.id).filter(
                            DiscordSyncMark.link_id == link_id,
                            DiscordSyncMark.next_attempt_at > claimed_at,
                        )
                    ]
                else:
                    ids = [m.id for m in marks]
                _settle(db, ids, claimed_at)
                warning = build.sync_warning(above_bot, outcome)
                _succeeded(db, link_id, warning, whole_server=True)

            await self._in_db(done)
            return
        await self._sync_member_marks(link_id, marks, claimed_at)

    async def _sync_member_marks(
        self, link_id: int, marks: list[Claimed], claimed_at: datetime
    ) -> None:
        above_bot: set[str] = set()
        failed: list[Claimed] = []
        errors: list[Exception] = []
        try:
            snapshot, live, desired = await self._member_context(
                link_id, [m.discord_user_id for m in marks if m.discord_user_id is not None]
            )
        except Exception as exc:
            if discord_rest.unknown_guild(exc):
                await self._in_db(lambda db: _gone(db, link_id, marks, claimed_at))
                return
            discord_rest.log_failure(log, "Discord member sync for link %s failed", link_id)
            error = exc
            await self._in_db(lambda db: _fail(db, link_id, marks, claimed_at, error))
            return
        rest = discord_rest.get_rest()
        present: dict[int, bool] = {}
        absent: set[int] = set()
        for i, mark in enumerate(marks):
            assert mark.discord_user_id is not None
            try:
                member = await rest.member(snapshot.guild_id, mark.discord_user_id)
                # Not in the server, which is the usual case right after linking.
                if member is None:
                    absent.add(mark.discord_user_id)
                elif not member["user"].get("bot"):
                    # Recorded first, so a member whose sync fails still counts as in the server.
                    present[mark.discord_user_id] = holds_verified(snapshot, _role_ids(member))
                    wanted = desired.get(mark.discord_user_id)
                    present[mark.discord_user_id] = await apply_member(
                        rest, snapshot, live, member, wanted, above_bot
                    )
            except discord_rest.DiscordWaitTooLong as exc:
                # Every later member would wait too, so they all back off with this one.
                log.warning("Discord member sync for link %s stopped: %s", link_id, exc)
                failed.extend(marks[i:])
                errors.append(exc)
                break
            except Exception as exc:
                discord_rest.log_failure(log, "Discord member sync for link %s failed", link_id)
                failed.append(mark)
                errors.append(exc)

        def done(db: Session) -> None:
            record_guild_members(db, link_id, present)
            forget_guild_members(db, link_id, absent)
            # Settled and failed marks together, so they're locked in one sorted pass.
            _lock(db, [m.id for m in marks])
            _settle(db, [m.id for m in marks if m not in failed], claimed_at)
            if failed:
                _fail(db, link_id, failed, claimed_at, errors[-1])
            elif above_bot or not _retrying(db, link_id):
                _succeeded(db, link_id, build.above_bot_message(above_bot), whole_server=False)

        await self._in_db(done)

    async def _member_context(
        self, link_id: int, accounts: list[int | None]
    ) -> tuple[build.Snapshot, build.Live, dict[int, DesiredMember]]:
        def load(db: Session) -> tuple[build.Snapshot, dict[int, DesiredMember]]:
            link = db.get(DiscordGuildLink, link_id)
            assert link is not None
            ids = [a for a in accounts if a is not None]
            return build.load_snapshot(db, link_id), desired_members(db, link, ids)

        snapshot, desired = await self._in_db(load)
        live = await fetch_roles(discord_rest.get_rest(), snapshot)
        return snapshot, live, desired

    async def _sync_structure(self, link_id: int) -> tuple[set[str], build.Outcome | None] | None:
        """The roles above the bot's and what Discord refused for now, or None if a build started
        and holds the link."""
        claim = await self._in_db(lambda db: build.claim_sync(db, link_id))
        if claim is None:
            return None

        def refresh(_link_id: int) -> None:
            with self._scope() as db:
                build.refresh_sync(db, claim)

        store = build.Store(self._scope)
        try:
            async with build.kept_alive(link_id, refresh):
                snapshot = await self._in_db(lambda db: build.load_snapshot(db, link_id))
                rest = discord_rest.get_rest()
                live = await build.fetch_live(rest, snapshot)
                plan, above_bot = plan_structure(snapshot, live)
                outcome = None
                if plan.actions:
                    outcome = await build.execute(plan, snapshot, live, rest, store)
                return above_bot, outcome
        finally:
            await self._in_db(lambda db: build.release_sync(db, claim))

    async def _sync_members(
        self, link_id: int, accounts: list[int | None], above_bot: set[str]
    ) -> None:
        if not accounts:
            return
        snapshot, live, desired = await self._member_context(link_id, accounts)
        rest = discord_rest.get_rest()
        present: dict[int, bool] = {}
        absent: set[int] = set()

        async def sync(account: int | None) -> None:
            assert account is not None
            member = await rest.member(snapshot.guild_id, account)
            if member is None:
                absent.add(account)
            elif not member["user"].get("bot"):
                # Recorded first, so a member whose sync fails still counts as in the server.
                present[account] = holds_verified(snapshot, _role_ids(member))
                present[account] = await apply_member(
                    rest, snapshot, live, member, desired.get(account), above_bot
                )

        def record(db: Session) -> None:
            record_guild_members(db, link_id, present)
            forget_guild_members(db, link_id, absent)

        try:
            await _each_member(link_id, accounts, sync)
        finally:
            await self._in_db(record)

    async def _sync_everyone(self, link_id: int, above_bot: set[str]) -> None:
        snapshot = await self._in_db(lambda db: build.load_snapshot(db, link_id))
        rest = discord_rest.get_rest()
        live = await fetch_roles(rest, snapshot)
        members = await all_members(rest, snapshot.guild_id)
        ids = [int(m["user"]["id"]) for m in members if not m["user"].get("bot")]
        # Starts from the roles members hold, so a member whose sync fails is still recorded.
        verified = {
            int(m["user"]["id"]): holds_verified(snapshot, _role_ids(m))
            for m in members
            if not m["user"].get("bot")
        }

        def desired_for(db: Session) -> dict[int, DesiredMember]:
            link = db.get(DiscordGuildLink, link_id)
            assert link is not None
            return desired_members(db, link, ids)

        desired = await self._in_db(desired_for)

        async def sync(member: dict) -> None:
            user_id = int(member["user"]["id"])
            wanted = desired.get(user_id)
            is_verified = await apply_member(rest, snapshot, live, member, wanted, above_bot)
            if user_id in verified:
                verified[user_id] = is_verified

        try:
            await _each_member(link_id, members, sync)
        finally:
            await self._in_db(lambda db: replace_guild_members(db, link_id, verified))


def _role_ids(member: dict) -> set[int]:
    return {int(r) for r in member["roles"]}


async def _each_member[T](
    link_id: int, members: Iterable[T], sync: Callable[[T], Awaitable[None]]
) -> None:
    """Syncs every member even if some fail, then raises the last failure so the marks back off
    and the error is reported. A long rate-limit wait stops it at once: every later call would
    wait too."""
    error: Exception | None = None
    for member in members:
        try:
            await sync(member)
        except discord_rest.DiscordWaitTooLong:
            raise
        except Exception as exc:
            discord_rest.log_failure(log, "Discord sync of one member for link %s failed", link_id)
            error = exc
    if error is not None:
        raise error


def _link_state(db: Session, link_id: int) -> str:
    link = db.get(DiscordGuildLink, link_id)
    if link is None:
        return "gone"
    if (
        link.built_at is None
        or link.bot_removed_at is not None
        or link.tournament.is_archived
        or link.track.is_archived
    ):
        return "skip"
    if build.build_running(link):
        return "busy"
    return "sync"


def _succeeded(db: Session, link_id: int, warning: str | None, *, whole_server: bool) -> None:
    """Clears the failure. A whole-server sync also replaces the warning. A member sync saw just
    a few members, so it sets one only where there's none, never shortening a fuller list."""
    link = db.get(DiscordGuildLink, link_id)
    if link is None:
        return
    link.last_sync_error = None
    if whole_server or link.last_sync_warning is None:
        link.last_sync_warning = warning


def _retrying(db: Session, link_id: int) -> bool:
    """Whether a mark for this link is backing off after a failure, whose error should stay."""
    return (
        db.query(DiscordSyncMark.id)
        .filter(DiscordSyncMark.link_id == link_id, DiscordSyncMark.attempts > 0)
        .first()
        is not None
    )


def _fail(
    db: Session, link_id: int, marks: list[Claimed], claimed_at: datetime, exc: Exception
) -> None:
    _retry(db, marks, claimed_at)
    link = db.get(DiscordGuildLink, link_id)
    if link is not None:
        link.last_sync_error = (str(exc) or type(exc).__name__)[:2000]


def _gone(db: Session, link_id: int, marks: list[Claimed], claimed_at: datetime) -> None:
    """Discord says lobot isn't in the server: it was removed, or the server deleted, while no
    gateway was there to see it."""
    log.info("lobot is no longer in the server for link %s; syncing stops", link_id)
    _settle(db, [m.id for m in marks], claimed_at)
    link = db.get(DiscordGuildLink, link_id)
    if link is not None:
        mark_removed(db, link)


class Leaver(Protocol):
    async def leave_guild(self, guild_id: int) -> None: ...


class PendingSync(Protocol):
    async def start_pending(self) -> None: ...
    async def stop(self) -> None: ...


class Drain:
    def __init__(
        self,
        dsn: str,
        gateway: Leaver,
        *,
        wait: float = 5.0,
        syncer: PendingSync | None = None,
        session_scope: build.SessionScope = build.default_session_scope,
    ) -> None:
        self._dsn = dsn
        self._gateway = gateway
        self._wait = wait
        self._scope = session_scope
        self._syncer: PendingSync = syncer or Syncer()

    async def run(self) -> None:
        conn: psycopg.Connection | None = None
        try:
            while True:
                try:
                    if conn is None:
                        conn = await asyncio.to_thread(self._listen)
                    payloads = await asyncio.to_thread(self._receive, conn)
                except psycopg.Error:
                    log.exception("Lost the %s listener connection; reconnecting", CHANNEL)
                    if conn is not None:
                        await asyncio.to_thread(conn.close)
                    conn = None
                    await asyncio.sleep(5)
                    continue
                for payload in payloads:
                    try:
                        await self._handle(payload)
                    except Exception:
                        log.exception("Couldn't act on the %s notification %r", CHANNEL, payload)
                try:
                    await self._syncer.start_pending()
                except Exception:
                    log.exception("The Discord sync loop failed")
        finally:
            await self._syncer.stop()
            if conn is not None:
                await asyncio.to_thread(conn.close)

    async def _handle(self, payload: str) -> None:
        if payload.startswith("leave:"):
            guild_id = int(payload.removeprefix("leave:"))
            # A server linked again since the leave was queued keeps the bot.
            if not await asyncio.to_thread(self._is_live, guild_id):
                await self._gateway.leave_guild(guild_id)

    def _is_live(self, guild_id: int) -> bool:
        """Whether a link lobot is still in holds the server: one marked removed doesn't."""
        with self._scope() as db:
            link = link_for_guild(db, guild_id)
            return link is not None and link.bot_removed_at is None

    def _listen(self) -> psycopg.Connection:
        # Keepalives notice a connection dropped without an error, which LISTEN alone never would.
        conn = psycopg.connect(
            self._dsn,
            autocommit=True,
            connect_timeout=10,
            application_name="nexus-discord-sync",
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=3,
        )
        conn.execute(f"LISTEN {CHANNEL}")
        return conn

    def _receive(self, conn: psycopg.Connection) -> list[str]:
        # stop_after returns as soon as one arrives; without it this waits out the whole timeout.
        return [n.payload for n in conn.notifies(timeout=self._wait, stop_after=1)]
