"""Who is in each linked server, for the roster. The full sync replaces a server's rows, member
syncs and gateway joins and leaves update them between syncs. Nothing watches role changes (the
member cache is off), so a hand edit to Verified shows only after the next sync, which reverts it.
"""

from collections.abc import Mapping
from typing import Literal

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, joinedload

from app.models.discord import DiscordGuildLink, DiscordGuildMember
from app.models.models import OAuthIdentity, OAuthProvider, TournamentMembership
from app.schemas.tournament.membership import MembershipDiscordServerRead


def record_guild_members(db: Session, link_id: int, verified: Mapping[int, bool]) -> None:
    if not verified:
        return
    stmt = insert(DiscordGuildMember).values(
        [
            {"link_id": link_id, "discord_user_id": user_id, "verified": is_verified}
            for user_id, is_verified in verified.items()
        ]
    )
    db.execute(
        stmt.on_conflict_do_update(
            constraint="uq_discord_guild_member", set_={"verified": stmt.excluded.verified}
        )
    )


def forget_guild_members(db: Session, link_id: int, user_ids: set[int]) -> None:
    if user_ids:
        db.query(DiscordGuildMember).filter(
            DiscordGuildMember.link_id == link_id,
            DiscordGuildMember.discord_user_id.in_(user_ids),
        ).delete(synchronize_session=False)


def replace_guild_members(db: Session, link_id: int, verified: Mapping[int, bool]) -> None:
    db.query(DiscordGuildMember).filter(
        DiscordGuildMember.link_id == link_id,
        DiscordGuildMember.discord_user_id.not_in(verified.keys()),
    ).delete(synchronize_session=False)
    record_guild_members(db, link_id, verified)


def roster_links(db: Session, tournament_id: int) -> list[DiscordGuildLink]:
    """The tournament's servers whose members the roster shows: built, with the bot still in
    them. Only those sync, so only they have member rows."""
    return (
        db.query(DiscordGuildLink)
        .options(joinedload(DiscordGuildLink.track))
        .filter(
            DiscordGuildLink.tournament_id == tournament_id,
            DiscordGuildLink.built_at.is_not(None),
            DiscordGuildLink.bot_removed_at.is_(None),
        )
        .all()
    )


def discord_server_states(
    db: Session, tournament_id: int, memberships: list[TournamentMembership]
) -> dict[int, list[MembershipDiscordServerRead]]:
    """Each membership's state in each roster server, keyed by membership id. Missing for a
    guest, a pending member (their account is theirs until they accept) and anyone without a
    linked Discord account."""
    links = roster_links(db, tournament_id)
    user_ids = {m.user_id for m in memberships if m.user_id is not None and m.accepted_at}
    if not links or not user_ids:
        return {}
    accounts = {
        user_id: int(account)
        for user_id, account in db.query(
            OAuthIdentity.user_id, OAuthIdentity.provider_account_id
        ).filter(
            OAuthIdentity.provider == OAuthProvider.discord,
            OAuthIdentity.user_id.in_(user_ids),
        )
    }
    verified = {
        (link_id, account): is_verified
        for link_id, account, is_verified in db.query(
            DiscordGuildMember.link_id,
            DiscordGuildMember.discord_user_id,
            DiscordGuildMember.verified,
        ).filter(
            DiscordGuildMember.link_id.in_([link.id for link in links]),
            DiscordGuildMember.discord_user_id.in_(accounts.values()),
        )
    }
    links.sort(key=lambda link: link.track.name)
    states: dict[int, list[MembershipDiscordServerRead]] = {}
    for membership in memberships:
        account = accounts.get(membership.user_id) if membership.accepted_at else None
        if account is None:
            continue
        states[membership.id] = [
            MembershipDiscordServerRead(
                track_id=link.track_id,
                name=link.track.name,
                state=_state(verified.get((link.id, account))),
            )
            for link in links
        ]
    return states


def _state(verified: bool | None) -> Literal["not_joined", "joined", "verified"]:
    if verified is None:
        return "not_joined"
    return "verified" if verified else "joined"
