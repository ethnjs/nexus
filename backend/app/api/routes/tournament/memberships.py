from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import null
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.auth import get_current_user
from app.core.discord.guild_members import discord_server_states
from app.core.discord.marks import mark_users
from app.core.field_selection import validate_requested
from app.core.tournament import (
    get_scoped_or_404,
    get_tournament,
    require_not_archived,
    tournament_display_name,
)
from app.core.tournament.audit import (
    MEMBER_ADDED,
    MEMBER_DETAILS_UPDATED,
    MEMBER_SWITCHED,
    MEMBERSHIP_ACCEPTED,
    MEMBERSHIP_DECLINED,
    log_action,
)
from app.core.tournament.display_config import (
    apply_display_config,
    viewer_display_config,
)
from app.core.tournament.field_groups import (
    AVAILABILITY,
    CUSTOM,
    DISCORD_SERVERS,
    EVENT_PREFS,
    LUNCH,
    MEMBERSHIP,
    ONBOARDING,
    ROLES,
    TRACKS,
    dump_exclude,
    field_selection,
    loader_options,
    resolve_fields,
    wants,
)
from app.core.tournament.guests import (
    audit_person,
    guests_also_members,
    make_guest,
    make_pending,
    set_person,
)
from app.core.tournament.member_filters import (
    apply_member_filter,
    apply_member_search,
    build_filter_options,
)
from app.core.tournament.member_summary import build_member_summary
from app.core.tournament.memberships import (
    build_event_preferences,
    build_lunch,
    build_track_statuses,
    enrich_built_groups,
    gate_age_flags,
    get_custom_form_answers,
    get_membership_by_user,
    onboarding_reads,
    resolve_person_refs,
)
from app.core.tournament.onboarding import needs_tournament_onboarding
from app.core.tournament.permissions import (
    MANAGE_MEMBERS,
    get_user_permissions,
    require_permission,
)
from app.core.tournament.roles import validate_member_target
from app.db.session import get_db
from app.models.models import (
    Tournament,
    TournamentMembership,
    User,
)
from app.schemas.tournament.display_config import FilterGroup
from app.schemas.tournament.member_summary import MemberSummaryResponse
from app.schemas.tournament.membership import (
    AcceptInvitationRequest,
    AgeDisclosureRequest,
    GuestCreate,
    MembershipAvailabilityRead,
    MembershipCoordinatorUpdate,
    MembershipFullResponse,
    MembershipMeResponse,
)
from app.schemas.user import UserFullResponse
from app.services.email_service import (
    send_in_background,
    send_invitation_sign_in_email,
    send_invitation_sign_up_email,
)


def _no_membership_response(
    db: Session,
    tournament: Tournament,
    current_user: User,
    requested: frozenset[str] | None = None,
) -> JSONResponse:
    resp = MembershipMeResponse(
        is_owner=current_user.id == tournament.owner_id,
        roles=[],
        permissions=sorted(get_user_permissions(current_user, tournament.id, db)),
    )
    data = resp.model_dump(mode="json", exclude=dump_exclude(requested))
    return JSONResponse(gate_age_flags(None, data))


def _build_me_response(
    db: Session,
    tournament: Tournament,
    membership: TournamentMembership,
    current_user: User,
    requested: frozenset[str] | None = None,
) -> JSONResponse:
    """The /members/me response, shared by GET .../me/ and POST
    .../me/age-disclosure/. Every builder is a query and this runs on every
    dashboard page load, so `requested` gates all of them, the nested user
    included."""
    held_permissions = get_user_permissions(current_user, tournament.id, db)
    permissions = sorted(held_permissions)
    is_owner = current_user.id == tournament.owner_id
    needs_age_consent = (
        (tournament.collect_is_over_18 or tournament.collect_is_over_21)
        and membership.age_consented_at is None
        and not is_owner
        and not membership.is_pending
    )
    exclude = dump_exclude(requested)
    resp = MembershipMeResponse(
        id=membership.id,
        created_at=membership.created_at,
        updated_at=membership.updated_at,
        user=validate_requested(UserFullResponse, current_user, (exclude or {}).get("user")),
        is_owner=is_owner,
        permissions=permissions,
        needs_age_consent=needs_age_consent,
        needs_acceptance=membership.is_pending,
        needs_onboarding=not membership.is_pending
        and needs_tournament_onboarding(db, membership, held_permissions),
        roles=membership.held_roles if wants(requested, ROLES) else [],
        is_over_18=membership.is_over_18,
        is_over_21=membership.is_over_21,
        # build_track_statuses rather than the raw rows: it pads every live
        # track the member has no row for as "pending".
        track_statuses=build_track_statuses(db, membership) if wants(requested, TRACKS) else [],
        event_preferences=build_event_preferences(db, membership)
        if wants(requested, EVENT_PREFS)
        else [],
        availability=[
            MembershipAvailabilityRead.from_row(row, tournament)
            for row in membership.availability_shifts
        ]
        if wants(requested, AVAILABILITY)
        else [],
        lunch=build_lunch(db, membership) if wants(requested, LUNCH) else [],
        custom_responses=(
            get_custom_form_answers(db, tournament.id, membership.id)
            if wants(requested, CUSTOM)
            else []
        ),
    )
    data = resp.model_dump(mode="json", exclude=exclude)
    return JSONResponse(gate_age_flags(membership, data))


def _resolve_join_code_creators(
    db: Session, tournament_id: int, memberships: list[TournamentMembership], responses: list
):
    """Sets each response's join_code.creator to a PersonRefResponse:
    JoinCode.creator is a bare User, which can't carry the creator's roles in
    this tournament."""
    creator_ids = {m.join_code.created_by for m in memberships if m.join_code is not None}
    if not creator_ids:
        return
    creators = resolve_person_refs(db, tournament_id, creator_ids)
    for m, resp in zip(memberships, responses, strict=True):
        if m.join_code is not None:
            resp.join_code.creator = creators[m.join_code.created_by]


# Routes nested: /tournaments/{tournament_id}/members/...
router = APIRouter(prefix="/tournaments/{tournament_id}/members", tags=["tournaments"])


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/members/ — manage_members
#
# The one read of many memberships: the roster, the roles editor's member list,
# and its add-members picker are this route with different params. Not
# paginated; tournaments rarely pass 150 members.
#
# `surface` names the display_config surface to render for: it drops hidden
# items and, when `fields` is absent, decides which groups to load. Omitted
# means no filtering, the same as on the detail route.
# ---------------------------------------------------------------------------
@router.get("/", response_model=list[MembershipFullResponse])
def list_memberships(
    tournament_id: int,
    surface: str | None = Query(default=None),
    # Omitted means everything, or what `surface` implies (see resolve_fields).
    requested: frozenset[str] | None = Depends(field_selection),
    # The roster filter: a FilterGroup as JSON (see apply_member_filter).
    filter_json: str | None = Query(default=None, alias="filter"),
    # Identity/authority narrowing — what the role-assignment pickers ask for.
    # A picker is this roster with a name search and a role bound on it, not a
    # different kind of read, so it is the same route.
    q: str | None = Query(default=None),
    role_id: int | None = Query(default=None),
    exclude_role_id: int | None = Query(default=None),
    max_rank: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    tournament = get_tournament(tournament_id, db)
    # The viewer's own config decides both what a surface implies about
    # `fields` and what to drop from each row — see viewer_display_config.
    config = viewer_display_config(db, tournament_id, current_user.id)
    requested = resolve_fields(requested, config, surface)

    query = (
        db.query(TournamentMembership)
        .options(
            # Always: the row has to be able to name who it is about.
            joinedload(TournamentMembership.user),
            *loader_options(requested),
        )
        .filter(TournamentMembership.tournament_id == tournament_id)
    )
    paths = None
    if filter_json is not None:
        try:
            member_filter = FilterGroup.model_validate_json(filter_json)
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Malformed filter"
            ) from exc
        query, paths = apply_member_filter(query, tournament, member_filter)
    query = apply_member_search(
        query,
        db,
        q=q,
        role_id=role_id,
        exclude_role_id=exclude_role_id,
        max_rank=max_rank,
    )
    memberships = query.order_by(TournamentMembership.id).all()
    exclude = dump_exclude(requested)
    responses = [validate_requested(MembershipFullResponse, m, exclude) for m in memberships]
    if wants(requested, MEMBERSHIP):
        _resolve_join_code_creators(db, tournament_id, memberships, responses)
    doubled = guests_also_members(db, tournament_id, memberships)
    for m, resp in zip(memberships, responses, strict=True):
        resp.also_member = m.id in doubled
    enrich_built_groups(db, tournament, requested, memberships, responses, onboarding_paths=paths)
    # gate_age_flags per row, exactly as the detail route does: asking for the
    # age group must never override a member's withheld consent.
    data = [
        apply_display_config(
            config,
            surface,
            gate_age_flags(membership, resp.model_dump(mode="json", exclude=exclude)),
        )
        for membership, resp in zip(memberships, responses, strict=True)
    ]
    return JSONResponse(data)


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/members/filter-options/ — manage_members
# The values the roster's filter modal can offer, derived from what this
# tournament actually holds. Registered before "/{membership_id}/" so the
# literal path wins.
# ---------------------------------------------------------------------------
@router.get("/filter-options/")
def get_member_filter_options(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    tournament = get_tournament(tournament_id, db)
    return build_filter_options(db, tournament)


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/members/summary/ — manage_members
# The overview's members widget. Its own route rather than a roster param:
# it returns counts, not memberships, so it shares no shape with GET /members/.
# Registered before "/{membership_id}/" so the literal path wins.
# ---------------------------------------------------------------------------
@router.get("/summary/", response_model=MemberSummaryResponse)
def get_member_summary(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    tournament = get_tournament(tournament_id, db)
    return build_member_summary(db, tournament)


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/members/me/ — any member
# Registered before "/{membership_id}/" so the literal path wins.
# ---------------------------------------------------------------------------
@router.get("/me/", response_model=MembershipMeResponse)
def get_my_membership(
    tournament_id: int,
    requested: frozenset[str] | None = Depends(field_selection),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Not require_membership(): a non-member, including a site admin with no
    # row, gets back id=None rather than a 404.
    tournament = get_tournament(tournament_id, db)

    membership = get_membership_by_user(
        db,
        tournament_id,
        current_user.id,
        # The role rides along on each assignment via its own lazy="joined".
        selectinload(TournamentMembership.track_assignments),
    )
    if not membership:
        return _no_membership_response(db, tournament, current_user, requested)

    return _build_me_response(db, tournament, membership, current_user, requested)


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/members/me/age-disclosure/ — self-service
# ---------------------------------------------------------------------------
@router.post("/me/age-disclosure/", response_model=MembershipMeResponse)
def set_my_age_disclosure(
    tournament_id: int,
    payload: AgeDisclosureRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Answer the tournament's age-disclosure prompt. Declining removes you from
    the tournament along with your form responses there; rejoining takes a new
    join link. The owner can't decline."""
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    membership = get_membership_by_user(
        db,
        tournament_id,
        current_user.id,
        # The role rides along on each assignment via its own lazy="joined".
        selectinload(TournamentMembership.track_assignments),
    )
    if not membership:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Membership not found")

    if not payload.consent:
        if tournament.owner_id == current_user.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The tournament owner can't decline age disclosure.",
            )
        mark_users(db, tournament_id, [current_user.id], [None])
        db.delete(membership)
        db.commit()
        return _no_membership_response(db, tournament, current_user)

    membership.age_consented_at = datetime.now(UTC)
    db.commit()
    db.refresh(membership)

    return _build_me_response(db, tournament, membership, current_user)


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/members/me/accept/ — self-service
# Declining is leaving: DELETE .../members/me/.
# ---------------------------------------------------------------------------
@router.post("/me/accept/", response_model=MembershipMeResponse)
def accept_my_membership(
    tournament_id: int,
    payload: AcceptInvitationRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Accept an invitation to the tournament. The details entered for you are replaced by your
    own profile, which the tournament's staff then see, with your age group when the tournament
    collects it, which needs `age_disclosure_consent`. Accepting a membership that isn't pending
    changes nothing."""
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    membership = get_membership_by_user(
        db,
        tournament_id,
        current_user.id,
        selectinload(TournamentMembership.track_assignments),
    )
    if not membership:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Membership not found")

    if membership.is_pending:
        collects_age = tournament.collect_is_over_18 or tournament.collect_is_over_21
        if collects_age and not payload.age_disclosure_consent:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "age_disclosure_required",
                    "message": "This tournament requires age disclosure consent to join.",
                },
            )
        now = datetime.now(UTC)
        membership.accepted_at = now
        if collects_age:
            membership.age_consented_at = now
        membership.person = None
        log_action(
            db,
            tournament_id,
            current_user.id,
            MEMBERSHIP_ACCEPTED,
            target_type="membership",
            target_id=membership.id,
        )
        mark_users(db, tournament_id, [current_user.id], [None])
        db.commit()
        db.refresh(membership)

    return _build_me_response(db, tournament, membership, current_user)


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/members/{membership_id} — manage_members
#
# One rule, no exceptions: without manage_members (or tournament ownership,
# which grants it) you cannot read anyone's row here, including your own.
# Your own row has its own route — GET .../members/me/ — which returns the
# same membership data plus what you may do in this tournament.
# ---------------------------------------------------------------------------
@router.get("/{membership_id}/", response_model=MembershipFullResponse)
def get_membership(
    tournament_id: int,
    membership_id: int,
    surface: str | None = Query(default=None),
    # Omitted means everything, or what `surface` implies (see resolve_fields).
    requested: frozenset[str] | None = Depends(field_selection),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    get_tournament(tournament_id, db)
    return JSONResponse(
        membership_detail(db, tournament_id, membership_id, current_user.id, surface, requested)
    )


def membership_detail(
    db: Session,
    tournament_id: int,
    membership_id: int,
    viewer_id: int,
    surface: str | None,
    requested: frozenset[str] | None,
) -> dict:
    """One member's record as `viewer_id` sees it on `surface`, as JSON-ready data."""
    config = viewer_display_config(db, tournament_id, viewer_id)
    requested = resolve_fields(requested, config, surface)
    m = get_scoped_or_404(
        db,
        TournamentMembership,
        membership_id,
        tournament_id,
        "Membership",
        joinedload(TournamentMembership.user),
        *loader_options(requested),
    )
    exclude = dump_exclude(requested)
    resp = validate_requested(MembershipFullResponse, m, exclude)
    # The built groups, which the ORM rows can't supply.
    if wants(requested, CUSTOM):
        resp.custom_responses = get_custom_form_answers(db, tournament_id, m.id)
    if wants(requested, EVENT_PREFS):
        resp.event_preferences = build_event_preferences(db, m)
    if wants(requested, LUNCH):
        resp.lunch = build_lunch(db, m)
    if wants(requested, TRACKS):
        resp.track_statuses = build_track_statuses(db, m)
    if wants(requested, MEMBERSHIP):
        _resolve_join_code_creators(db, tournament_id, [m], [resp])
    if wants(requested, ONBOARDING):
        resp.onboarding = onboarding_reads(db, tournament_id, [m])[0]
    if wants(requested, DISCORD_SERVERS):
        resp.discord_servers = discord_server_states(db, tournament_id, [m]).get(m.id, [])
    resp.also_member = bool(guests_also_members(db, tournament_id, [m]))
    data = gate_age_flags(m, resp.model_dump(mode="json", exclude=exclude))
    return apply_display_config(config, surface, data)


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/members/{membership_id} — manage_members (rank-bound)
# Notes, and a guest's details or guest/pending switch. Form answers have no
# write path here: they come through the form write-through flow.
# ---------------------------------------------------------------------------
@router.patch("/{membership_id}/", response_model=MembershipFullResponse)
def update_membership(
    tournament_id: int,
    membership_id: int,
    payload: MembershipCoordinatorUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    """Edit a member's notes. For a guest, also replace the details entered for them (`person`).
    A guest or pending member can be switched between the two (`is_guest`). Becoming pending
    needs an email: the account with it is linked, or with none an invited account is made. `send_email` then emails them to sign up or sign in and accept."""
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    m = get_scoped_or_404(db, TournamentMembership, membership_id, tournament_id, "Membership")
    validate_member_target(current_user, tournament, m, db)

    if payload.notes is not None:
        m.notes = payload.notes
    if payload.person is not None:
        if not m.is_guest:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Only a guest's details can be edited. An invited member's come from "
                "their invitation, and members edit their own profile.",
            )
        changes = set_person(db, m, payload.person.model_dump())
        _flush_person(db)
        if changes:
            log_action(
                db,
                tournament_id,
                current_user.id,
                MEMBER_DETAILS_UPDATED,
                target_type="membership",
                target_id=m.id,
                extra_data={**audit_person(m), "changes": changes},
            )
    invite = None
    if payload.is_guest is not None and payload.is_guest != m.is_guest:
        if not (m.is_guest or m.is_pending):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A member who has accepted can't become a guest.",
            )
        if payload.is_guest:
            make_guest(m)
        else:
            invite = make_pending(db, m)
        log_action(
            db,
            tournament_id,
            current_user.id,
            MEMBER_SWITCHED,
            target_type="membership",
            target_id=m.id,
            extra_data={
                **audit_person(m),
                "to": "guest" if payload.is_guest else "pending",
                "emailed": invite is not None and payload.send_email,
            },
        )
    email = m.person.email if m.person is not None else None
    db.commit()

    if invite is not None and payload.send_email:
        assert email is not None
        send_in_background(
            background_tasks,
            send_invitation_sign_up_email if invite == "sign_up" else send_invitation_sign_in_email,
            email,
            tournament_display_name(tournament),
            f"/dashboard/tournaments/{tournament_id}",
        )
    return JSONResponse(membership_detail(db, tournament_id, m.id, current_user.id, None, None))


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/members/ — manage_members
# ---------------------------------------------------------------------------
@router.post("/", response_model=MembershipFullResponse, status_code=status.HTTP_201_CREATED)
def add_guest(
    tournament_id: int,
    payload: GuestCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    """Add a guest: someone staff track without a NEXUS account, such as a parent volunteer.
    Their email, if any, is only for reaching them and never links them to an account."""
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    # null(), not None, which accepted_at's default would replace.
    m = TournamentMembership(
        tournament_id=tournament_id, source="manual", is_guest=True, accepted_at=null()
    )
    db.add(m)
    set_person(db, m, payload.person.model_dump())
    _flush_person(db)
    log_action(
        db,
        tournament_id,
        current_user.id,
        MEMBER_ADDED,
        target_type="membership",
        target_id=m.id,
        extra_data={
            **audit_person(m),
            "source": "manual",
            "guest": True,
        },
    )
    db.commit()
    return JSONResponse(
        membership_detail(db, tournament_id, m.id, current_user.id, None, None),
        status_code=status.HTTP_201_CREATED,
    )


def _flush_person(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Someone in this tournament already has this email.",
        ) from None


# ---------------------------------------------------------------------------
# DELETE /tournaments/{tournament_id}/members/me/ — self-service
# Lets a non-owner leave a tournament. The owner must transfer ownership
# first — leaving without doing so would strand the tournament ownerless.
# Registered before "/{membership_id}/" so the literal path wins.
# ---------------------------------------------------------------------------
@router.delete("/me/", status_code=status.HTTP_204_NO_CONTENT)
def leave_tournament(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    if tournament.owner_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Transfer ownership before leaving this tournament.",
        )

    m = get_membership_by_user(db, tournament_id, current_user.id)
    if not m:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Membership not found")

    mark_users(db, tournament_id, [current_user.id], [None])
    if m.is_pending:
        # Staff never saw this account, so the entry names the person as entered.
        entry = log_action(
            db, tournament_id, None, MEMBERSHIP_DECLINED, target_type="membership", target_id=m.id
        )
        person = audit_person(m)
        entry.actor_name = person["name"] or person["email"]
        entry.actor_email = person["email"]
    db.delete(m)
    db.commit()


# ---------------------------------------------------------------------------
# DELETE /tournaments/{tournament_id}/members/{membership_id} — manage_members (rank-bound)
# Removes a user from the tournament. Unlike leave_tournament (DELETE .../me/),
# the actor here isn't necessarily removing themselves, so validate_member_target
# both blocks the owner as a target outright and enforces the same rank
# comparison validate_role_action uses for its target check.
# ---------------------------------------------------------------------------
@router.delete("/{membership_id}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_membership(
    tournament_id: int,
    membership_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    m = get_scoped_or_404(db, TournamentMembership, membership_id, tournament_id, "Membership")
    validate_member_target(current_user, tournament, m, db)

    # Sent back to the gate in every server of the tournament, never kicked. A guest has no
    # account to send back.
    if m.user_id is not None:
        mark_users(db, tournament_id, [m.user_id], [None])
    db.delete(m)
    db.commit()
