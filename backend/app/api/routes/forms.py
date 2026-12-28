import secrets

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import update
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import flag_modified

from app.core.auth import get_current_user, require_admin
from app.core.chapters import require_officer_or_lead
from app.core.form import (
    answer_text,
    assign_option_ids,
    resolve_field_options,
    selected_option_ids,
    slugify,
    snapshot_answer_value,
)
from app.core.form.branching import (
    duplicate_ranked_choice_field_keys,
    invalid_grid_answer_field_keys,
    invalid_other_answer_field_keys,
    missing_required_field_keys,
)
from app.core.form.import_mapping import validate_import_mapping
from app.core.form.permissions import (
    require_form_editable,
    require_form_manage_access,
    require_form_not_archived,
    require_form_view_access,
)
from app.core.form.validation import (
    AVAILABILITY_FIELD_KEY_PATTERN,
    EVENT_PREFERENCE_FIELD_KEY_PATTERN,
    FormFieldValidationError,
    availability_field_track_id,
    collect_active_field_errors,
    validate_availability_options,
    validate_event_preference_options,
    validate_field_config,
    validate_form_for_publish,
    validate_other_option,
    validate_reserved_field_key,
    validate_tournament_preset,
    validate_track_status_options,
)
from app.core.form.write_through import (
    write_through_reserved_fields,
)
from app.core.tournament import get_scoped_or_404, get_tournament, require_not_archived
from app.core.tournament.audit import (
    FORM_CREATED,
    FORM_DELETED,
    FORM_QUESTION_DELETED,
    FORM_QUESTIONS_UPDATED,
    FORM_RESPONSE_DELETED,
    FORM_RESPONSE_SUBMITTED,
    FORM_RESPONSE_UPDATED,
    FORM_UPDATED,
    changed_fields,
    log_action,
)
from app.core.tournament.form_flow import member_form_flow
from app.core.tournament.form_prerequisites import (
    meets_prerequisites,
    member_meets_form_prerequisites,
    role_ids_by_membership,
)
from app.core.tournament.memberships import get_membership_by_user, resolve_person_refs
from app.core.tournament.onboarding import (
    exempt_from_onboarding,
    next_required_onboarding_form_id,
    recompute_onboarding,
)
from app.core.tournament.permissions import (
    MANAGE_FORMS,
    MANAGE_MEMBERS,
    get_user_permissions,
    has_permission,
    require_permission,
)
from app.db.session import get_db
from app.models.models import (
    ChapterMembership,
    Form,
    FormAnswer,
    FormField,
    FormResponse,
    PersonAsUser,
    Tournament,
    TournamentForm,
    TournamentMembership,
    TournamentRole,
    User,
    utcnow,
)
from app.schemas.form import (
    AdminFormRead,
    BulkFieldsUpdate,
    FieldKeyFormRef,
    FieldKeyUsageRead,
    FlowStepRead,
    FormCreate,
    FormFieldRead,
    FormListRead,
    FormRead,
    FormRespondentRead,
    FormResponseCreate,
    FormResponseManagerRead,
    FormResponseRead,
    FormUpdate,
    MemberFormFlowRead,
    MemberFormRead,
    TournamentFormPrerequisites,
)
from app.schemas.person import PersonRefResponse, PersonRoleRead

router = APIRouter(tags=["forms"])
admin_router = APIRouter(prefix="/admin", tags=["forms"])


def _log_form(db: Session, form: Form, actor: User, action: str, **extra) -> None:
    """Chapter forms aren't logged: chapters have no audit log."""
    if form.owner_type != "tournament":
        return
    assert form.tournament_id is not None
    log_action(
        db,
        form.tournament_id,
        actor.id,
        action,
        target_type="form",
        extra_data={"form_id": form.id, "form_name": form.name, **extra},
    )


def _log_response(
    db: Session, form: Form, response: FormResponse, actor: User, action: str, **extra
) -> None:
    """Chapter forms aren't logged: chapters have no audit log."""
    if form.owner_type != "tournament":
        return
    assert form.tournament_id is not None
    log_action(
        db,
        form.tournament_id,
        actor.id,
        action,
        target_type="membership",
        target_id=response.membership_id,
        extra_data={"form_id": form.id, "form_name": form.name, **extra},
    )


def _audit_fields(form: Form) -> dict:
    return {
        "name": form.name,
        "title": form.title,
        "description": form.description,
        "status": form.status,
        "allow_response_edits": form.allow_response_edits,
    }


def _audit_prerequisites(db: Session, prerequisites: dict | None) -> list[dict]:
    """A form's role conditions with roles by name. A deleted role's id is left out."""
    conditions = (prerequisites or {}).get("roles", [])
    ids = {role_id for condition in conditions for role_id in condition["ids"]}
    rows = db.query(TournamentRole.id, TournamentRole.label).filter(TournamentRole.id.in_(ids))
    labels = {role_id: label for role_id, label in rows}
    return [
        {
            "roles": [labels[role_id] for role_id in condition["ids"] if role_id in labels],
            "match": condition.get("match", "any"),
            "inverse": condition.get("inverse", False),
        }
        for condition in conditions
    ]


def _audit_question(field: FormField) -> dict:
    return {
        "label": field.label,
        "description": field.description,
        "question_type": field.question_type,
        "field_key": field.field_key,
        "config": field.config,
        "import_mapping": field.import_mapping,
    }


def _log_questions(
    db: Session, form: Form, actor: User, before: dict[str, dict], fields: list[FormField]
) -> None:
    """Log a save of a form's questions as one entry, given the live ones it had, in order, and
    the ones it has now."""
    after = {field.id: _audit_question(field) for field in fields}
    kept = [field_id for field_id in before if field_id in after]
    diff = {
        "added": [q["label"] for field_id, q in after.items() if field_id not in before],
        "changed": [
            after[field_id]["label"] for field_id in kept if after[field_id] != before[field_id]
        ],
        "removed": [q["label"] for field_id, q in before.items() if field_id not in after],
        "reordered": kept != [field_id for field_id in after if field_id in before],
    }
    if any(diff.values()):
        _log_form(db, form, actor, FORM_QUESTIONS_UPDATED, **diff)


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/forms/ — MANAGE_FORMS on the tournament.
# ---------------------------------------------------------------------------
@router.post(
    "/tournaments/{tournament_id}/forms/",
    response_model=FormRead,
    status_code=status.HTTP_201_CREATED,
    tags=["tournaments"],
)
def create_tournament_form(
    tournament_id: int,
    payload: FormCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_FORMS)),
):
    if payload.owner_type != "tournament" or payload.tournament_id != tournament_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="owner_type must be 'tournament' and tournament_id must match the path",
        )
    require_not_archived(get_tournament(tournament_id, db))

    form = Form(
        name=payload.name,
        title=payload.title or payload.name,
        description=payload.description,
        owner_type="tournament",
        tournament_id=tournament_id,
        chapter_id=None,
        created_by=current_user.id,
    )
    db.add(form)
    db.flush()  # assigns form.id, needed for the companion row's FK below

    # Every tournament-scoped Form gets a TournamentForm companion row —
    # see the model docstring. is_onboarding starts False; the
    # onboarding-forms routes flip it.
    db.add(TournamentForm(tournament_id=tournament_id, form_id=form.id))
    _log_form(db, form, current_user, FORM_CREATED, kind="standard")

    db.commit()
    db.refresh(form)
    return form


# ---------------------------------------------------------------------------
# POST /chapters/{chapter_id}/forms/ — lead/officer on the chapter.
# ---------------------------------------------------------------------------
@router.post(
    "/chapters/{chapter_id}/forms/",
    response_model=FormRead,
    status_code=status.HTTP_201_CREATED,
    tags=["chapters"],
)
def create_chapter_form(
    chapter_id: int,
    payload: FormCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_officer_or_lead(chapter_id, db, current_user)

    if payload.owner_type != "chapter" or payload.chapter_id != chapter_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="owner_type must be 'chapter' and chapter_id must match the path",
        )

    form = Form(
        name=payload.name,
        title=payload.title or payload.name,
        description=payload.description,
        owner_type="chapter",
        tournament_id=None,
        chapter_id=chapter_id,
        created_by=current_user.id,
    )
    db.add(form)
    db.commit()
    db.refresh(form)
    return form


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/forms/ — MANAGE_FORMS on the tournament.
# Listing is a manage action (draft forms shouldn't be visible to just any
# member), unlike GET /forms/{form_id}/ below which is view-access.
# ---------------------------------------------------------------------------
@router.get(
    "/tournaments/{tournament_id}/forms/",
    response_model=list[FormListRead],
    tags=["tournaments"],
)
def list_tournament_forms(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_FORMS)),
):
    forms = (
        db.query(Form)
        .options(selectinload(Form.tournament_form))
        .filter(Form.tournament_id == tournament_id, Form.owner_type == "tournament")
        .order_by(Form.updated_at.desc())
        .all()
    )
    creators = resolve_person_refs(db, tournament_id, {f.created_by for f in forms})
    return [_to_list_read(f, creators[f.created_by]) for f in forms]


# ---------------------------------------------------------------------------
# GET /admin/forms/ — admin only
# ---------------------------------------------------------------------------
@admin_router.get("/forms/", response_model=list[AdminFormRead])
def list_all_forms(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """List every tournament's forms, most recently edited first. Admin only."""
    rows = (
        db.query(Form, Tournament, TournamentForm.is_onboarding)
        .join(Tournament, Tournament.id == Form.tournament_id)
        .outerjoin(TournamentForm, TournamentForm.form_id == Form.id)
        .options(selectinload(Tournament.tracks), selectinload(Tournament.owner))
        .filter(Form.owner_type == "tournament")
        .order_by(Form.updated_at.desc())
        .all()
    )
    return [
        AdminFormRead(
            id=form.id,
            name=form.name,
            status=form.status,
            kind=form.kind,
            is_onboarding=bool(is_onboarding),
            tournament_id=tournament.id,
            tournament_name=tournament.name,
            tournament_year=tournament.season_year,
            tournament_dates=tournament.dates,
            tournament_owner=tournament.owner,
        )
        for form, tournament, is_onboarding in rows
    ]


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/forms/me/ — a member's form history and
# current work: every completed form plus every form they may take now.
# ---------------------------------------------------------------------------
@router.get(
    "/tournaments/{tournament_id}/forms/me/",
    response_model=list[MemberFormRead],
    tags=["tournaments"],
)
def list_my_tournament_forms(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = get_membership_by_user(db, tournament_id, current_user.id)
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Tournament membership not found"
        )

    rows = (
        db.query(TournamentForm)
        .join(Form, Form.id == TournamentForm.form_id)
        .filter(TournamentForm.tournament_id == tournament_id)
        .order_by(TournamentForm.is_onboarding.desc(), TournamentForm.order, Form.updated_at.desc())
        .all()
    )
    form_ids = [row.form_id for row in rows]
    completed_ids = {
        form_id
        for (form_id,) in db.query(FormResponse.form_id)
        .filter(FormResponse.membership_id == membership.id, FormResponse.form_id.in_(form_ids))
        .all()
    }
    next_onboarding_form_id = next_required_onboarding_form_id(db, membership)
    held_to_onboarding = next_onboarding_form_id is not None and not exempt_from_onboarding(
        membership, get_user_permissions(current_user, tournament_id, db)
    )

    result = []
    for tournament_form in rows:
        form = tournament_form.form
        completed = form.id in completed_ids
        if tournament_form.is_onboarding:
            eligible = form.status == "published" and form.id == next_onboarding_form_id
        else:
            eligible = (
                form.status == "published"
                and not held_to_onboarding
                and member_meets_form_prerequisites(db, membership, tournament_form)
            )
        if completed or eligible:
            result.append(
                MemberFormRead(
                    id=form.id,
                    name=form.name,
                    title=form.title,
                    description=form.description,
                    status=form.status,
                    kind=form.kind,
                    is_onboarding=tournament_form.is_onboarding,
                    completed=completed,
                    eligible=eligible,
                    allow_response_edits=form.allow_response_edits,
                )
            )
    return result


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/forms/flow/?membership_id= — one member's
# onboarding steps and other forms as a manager previews them, drafts included.
# ---------------------------------------------------------------------------
@router.get(
    "/tournaments/{tournament_id}/forms/flow/",
    response_model=MemberFormFlowRead,
    tags=["tournaments"],
)
def get_member_form_flow(
    tournament_id: int,
    membership_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_FORMS)),
):
    membership = get_scoped_or_404(
        db, TournamentMembership, membership_id, tournament_id, "Membership"
    )
    flow = member_form_flow(db, membership)
    return MemberFormFlowRead(
        exempt_from_onboarding=flow.exempt_from_onboarding,
        held_to_onboarding=flow.held_to_onboarding,
        onboarding=[FlowStepRead(**vars(step)) for step in flow.onboarding],
        forms=[FlowStepRead(**vars(step)) for step in flow.forms],
    )


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/forms/field-keys/ — every field_key on a
# live field of this tournament's forms, with the forms using it, so the
# builder can suggest reusing one.
# ---------------------------------------------------------------------------
@router.get(
    "/tournaments/{tournament_id}/forms/field-keys/",
    response_model=list[FieldKeyUsageRead],
    tags=["tournaments"],
)
def list_tournament_field_keys(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_FORMS)),
):
    forms_by_key: dict[str, dict[str, str]] = {}
    for field_key, form_id, form_name in (
        db.query(FormField.field_key, Form.id, Form.name)
        .join(Form, Form.id == FormField.form_id)
        .filter(Form.tournament_id == tournament_id, FormField.is_archived == False)
        .order_by(FormField.field_key, Form.name)
    ):
        forms_by_key.setdefault(field_key, {})[form_id] = form_name
    return [
        FieldKeyUsageRead(
            field_key=key,
            forms=[FieldKeyFormRef(id=form_id, name=name) for form_id, name in forms.items()],
        )
        for key, forms in forms_by_key.items()
    ]


# ---------------------------------------------------------------------------
# GET /chapters/{chapter_id}/forms/ — lead/officer on the chapter.
# ---------------------------------------------------------------------------
@router.get(
    "/chapters/{chapter_id}/forms/",
    response_model=list[FormListRead],
    tags=["chapters"],
)
def list_chapter_forms(
    chapter_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_officer_or_lead(chapter_id, db, current_user)
    forms = (
        db.query(Form)
        .filter(Form.chapter_id == chapter_id, Form.owner_type == "chapter")
        .order_by(Form.updated_at.desc())
        .all()
    )
    creators = _resolve_chapter_creators(db, chapter_id, {f.created_by for f in forms})
    return [_to_list_read(f, creators[f.created_by]) for f in forms]


def _resolve_chapter_creators(
    db: Session,
    chapter_id: int,
    user_ids: set[int | None],
) -> dict[int | None, PersonRefResponse]:
    """The chapter-side twin of resolve_person_refs — same shape out, so a
    form's creator reads identically whoever owns the form.

    A chapter role is a plain string on the membership rather than a row, so
    it becomes a single PersonRoleRead with no id. That still distinguishes
    "a member here, holding this role" from "not a member" (roles None),
    which is the difference CreatorHoverCard renders."""
    memberships = (
        db.query(ChapterMembership)
        .options(selectinload(ChapterMembership.user))
        .filter(ChapterMembership.chapter_id == chapter_id, ChapterMembership.user_id.in_(user_ids))
        .all()
    )
    resolved: dict[int | None, PersonRefResponse] = {
        m.user_id: PersonRefResponse(
            user_id=m.user_id,
            membership_id=m.id,
            first_name=m.user.first_name,
            last_name=m.user.last_name,
            roles=[PersonRoleRead(label=m.role)],
        )
        for m in memberships
    }
    missing_ids = user_ids - resolved.keys()
    if missing_ids:
        users = db.query(User).filter(User.id.in_(missing_ids)).all()
        resolved.update(
            {
                u.id: PersonRefResponse(
                    user_id=u.id, first_name=u.first_name, last_name=u.last_name
                )
                for u in users
            }
        )
    # A null credit FK — the account was deleted. Keyed on None so callers
    # can index by the raw column value without special-casing it.
    if None in user_ids:
        resolved[None] = PersonRefResponse(user_id=None)
    return resolved


def _to_list_read(form: Form, creator: PersonRefResponse) -> FormListRead:
    return FormListRead(
        id=form.id,
        name=form.name,
        title=form.title,
        description=form.description,
        status=form.status,
        kind=form.kind,
        owner_type=form.owner_type,
        tournament_id=form.tournament_id,
        chapter_id=form.chapter_id,
        creator=creator,
        allow_response_edits=form.allow_response_edits,
        created_at=form.created_at,
        updated_at=form.updated_at,
        response_count=form.response_count,
        prerequisites=form.prerequisites,
        onboarding_order=form.onboarding_order,
    )


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/forms/prerequisites/preview/ — the members
# a draft set of prerequisites would let through, before the TD saves it.
# ---------------------------------------------------------------------------
@router.post(
    "/tournaments/{tournament_id}/forms/prerequisites/preview/",
    response_model=list[PersonRefResponse],
    tags=["tournaments"],
)
def preview_tournament_form_prerequisites(
    tournament_id: int,
    payload: TournamentFormPrerequisites,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_FORMS)),
):
    prerequisites = payload.model_dump()
    _validate_prerequisite_role_ids(db, tournament_id, prerequisites)

    matching_memberships = [
        membership_id
        for membership_id, role_ids in role_ids_by_membership(db, tournament_id).items()
        if meets_prerequisites(prerequisites, role_ids)
    ]
    matching = {
        user_id
        for (user_id,) in db.query(TournamentMembership.user_id).filter(
            TournamentMembership.id.in_(matching_memberships)
        )
    }
    refs = resolve_person_refs(db, tournament_id, set(matching))
    return sorted(
        (refs[user_id] for user_id in matching),
        key=lambda ref: ((ref.first_name or "").lower(), (ref.last_name or "").lower()),
    )


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/forms/{form_id}/prerequisites/ — replaces
# one tournament form's prerequisites, onboarding steps included. Nested under
# the tournament so role IDs are unambiguously scoped.
# ---------------------------------------------------------------------------
@router.patch(
    "/tournaments/{tournament_id}/forms/{form_id}/prerequisites/",
    response_model=FormRead,
    tags=["tournaments"],
)
def update_tournament_form_prerequisites(
    tournament_id: int,
    form_id: str,
    payload: TournamentFormPrerequisites,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_FORMS)),
):
    require_not_archived(get_tournament(tournament_id, db))
    form = (
        db.query(Form)
        .filter(
            Form.id == form_id,
            Form.owner_type == "tournament",
            Form.tournament_id == tournament_id,
        )
        .first()
    )
    if form is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Form not found")
    if form.kind == "import":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Import forms can't have prerequisites",
        )

    tournament_form = db.query(TournamentForm).filter(TournamentForm.form_id == form_id).first()
    if tournament_form is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Tournament form not found"
        )

    prerequisites = payload.model_dump()
    _validate_prerequisite_role_ids(db, tournament_id, prerequisites)
    changes = changed_fields(
        {"prerequisites": _audit_prerequisites(db, tournament_form.prerequisites)},
        {"prerequisites": _audit_prerequisites(db, prerequisites)},
    )
    if changes:
        _log_form(db, form, current_user, FORM_UPDATED, changes=changes)
    tournament_form.prerequisites = prerequisites
    if tournament_form.is_onboarding:
        recompute_onboarding(db, tournament_id)
    db.commit()
    db.refresh(form)
    return form


def _validate_prerequisite_role_ids(db: Session, tournament_id: int, prerequisites: dict) -> None:
    ids = {role_id for condition in prerequisites["roles"] for role_id in condition["ids"]}
    if not ids:
        return
    found = {
        role_id
        for (role_id,) in db.query(TournamentRole.id).filter(
            TournamentRole.tournament_id == tournament_id, TournamentRole.id.in_(ids)
        )
    }
    missing = sorted(ids - found)
    if missing:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"role IDs do not belong to this tournament: {missing}",
        )


# ---------------------------------------------------------------------------
# GET /forms/{form_id}/ — view/render. Any member of a linked
# tournament/chapter can view (not just managers) — this is what the form
# renderer for people filling it out calls. Archived questions come back too,
# in their slot, so a past response renders in order; anything that renders
# the fillable form skips them.
#
# raw=true skips resolve_field_options' respondent-facing hydration
# (availability/event_preference option `value` normally becomes
# [{id, label, start, end}, ...] instead of the plain ids it's actually
# stored/submitted as) — the builder needs exactly the round-trippable
# config it's about to PUT back, not a rendering of it. raw also keeps
# archived options. It's the builder's shape, so it takes manage access
# instead of view access: a member gets 403 even on a draft, which view access
# would 404 for them.
# ---------------------------------------------------------------------------
@router.get("/forms/{form_id}/", response_model=FormRead)
def get_form_for_rendering(
    form_id: str,
    raw: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    access = require_form_manage_access if raw else require_form_view_access
    form = access(form_id, db, current_user)

    fields = (
        db.query(FormField)
        .filter(FormField.form_id == form.id)
        .order_by(FormField.order, FormField.is_archived)
        .all()
    )

    for field in fields:
        if raw:
            continue
        resolved_options = resolve_field_options(db, field)
        if resolved_options:
            config = dict(field.config or {})
            config["options"] = resolved_options
            field.config = config

    form.fields = fields
    return form


# ---------------------------------------------------------------------------
# GET /forms/{form_id}/fields/archived/ — questions taken out of use, for the
# builder's archived section. Manage access, and separate from the form read
# above deliberately: that one is what a respondent renders, and archived
# questions are not part of a form anyone fills out.
#
# Config comes back raw (unresolved), like `?raw=true` — an archived field is
# only ever read here to be sent straight back to PUT .../fields/, which
# unarchives it.
# ---------------------------------------------------------------------------
@router.get("/forms/{form_id}/fields/archived/", response_model=list[FormFieldRead])
def list_archived_fields(
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_manage_access),
):
    return (
        db.query(FormField)
        .filter(FormField.form_id == form.id, FormField.is_archived == True)
        .order_by(FormField.updated_at.desc())
        .all()
    )


# ---------------------------------------------------------------------------
# PATCH /forms/{form_id}/ — name/description/status/allow_response_edits.
# ---------------------------------------------------------------------------
@router.patch("/forms/{form_id}/", response_model=FormRead)
def update_form(
    payload: FormUpdate,
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_manage_access),
    current_user: User = Depends(get_current_user),
):
    require_form_not_archived(form)
    if payload.model_fields_set - {"status"}:
        require_form_editable(form)
    if payload.status == "published" and form.status == "archived":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An archived form must be unarchived to draft and reviewed before it can be republished",
        )

    if payload.status == "published" and form.kind == "import":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Import forms are filled by imports and can't be published",
        )
    if payload.status == "published":
        try:
            validate_form_for_publish(db, form)
        except FormFieldValidationError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)
            ) from e

    before = _audit_fields(form)
    if payload.name is not None:
        form.name = payload.name
    if payload.title is not None:
        form.title = payload.title
    if payload.description is not None:
        form.description = payload.description
    if payload.allow_response_edits is not None:
        form.allow_response_edits = payload.allow_response_edits
    status_changed = payload.status is not None and payload.status != form.status
    if payload.status is not None:
        form.status = payload.status
    # An onboarding step going in or out of "published" changes what
    # onboarded means — skipped steps don't count.
    if status_changed and form.tournament_form is not None and form.tournament_form.is_onboarding:
        recompute_onboarding(db, form.tournament_form.tournament_id)
    changes = changed_fields(before, _audit_fields(form))
    if changes:
        _log_form(db, form, current_user, FORM_UPDATED, changes=changes)

    db.commit()
    db.refresh(form)
    return form


# ---------------------------------------------------------------------------
# One deliberate exception to Onboarding never being referenced by Forms
# (Onboarding depends on Forms, never the reverse — see the TournamentForm
# model docstring): a form still flagged is_onboarding can't be deleted out
# from under the sequence it's part of. Archiving is fine: members who answered
# the step keep it on their path, and nobody else is asked for it.
# ---------------------------------------------------------------------------
def _reject_if_onboarding(db: Session, form: Form) -> None:
    tf = db.query(TournamentForm).filter(TournamentForm.form_id == form.id).first()
    if tf is not None and tf.is_onboarding:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This form is part of the onboarding sequence — remove it from onboarding before deleting",
        )


# ---------------------------------------------------------------------------
# DELETE /forms/{form_id}/ — hard delete. Blocked if any responses exist
# (use the archive route above instead — hard delete would cascade away
# submitted response data). Cascades to fields and the tournament/chapter
# links otherwise.
# ---------------------------------------------------------------------------
@router.delete("/forms/{form_id}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_form(
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_manage_access),
    current_user: User = Depends(get_current_user),
):
    require_form_not_archived(form)
    has_responses = (
        db.query(FormResponse).filter(FormResponse.form_id == form.id).first() is not None
    )
    if has_responses:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Form has existing responses — archive it instead of deleting",
        )
    _reject_if_onboarding(db, form)

    _log_form(db, form, current_user, FORM_DELETED)
    db.delete(form)
    db.commit()


# ---------------------------------------------------------------------------
# PUT /forms/{form_id}/fields/ — replaces the field list wholesale. An entry
# with `id` updates that field, one without creates it, and a live field
# missing from the payload is removed: deleted on a never-answered draft,
# archived once the form is history-preserving. Submitted answers are never
# touched. Archived fields are renumbered with the rest and stay right after
# the field they used to follow. The batch is validated as a whole after a
# flush and rolled back if anything fails.
# ---------------------------------------------------------------------------
@router.put("/forms/{form_id}/fields/", response_model=list[FormFieldRead])
def bulk_update_fields(
    payload: BulkFieldsUpdate,
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_manage_access),
    current_user: User = Depends(get_current_user),
):
    require_form_not_archived(form)
    require_form_editable(form)
    if form.kind == "import":
        # Mappings are only readable with manage_members, and a save without them clears them.
        assert form.tournament_id is not None
        if not has_permission(current_user, form.tournament_id, MANAGE_MEMBERS, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
            )
        _reject_required_and_branching(payload)
        destinations = [
            e.import_mapping.lands_in
            for e in payload.fields
            if e.import_mapping is not None and e.import_mapping.lands_in is not None
        ]
        if len(destinations) != len(set(destinations)):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Two questions land in the same place",
            )
        if "affiliation" in destinations and {"university", "employer"} & set(destinations):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Affiliation can't be used with University or Employer",
            )
    elif any(entry.import_mapping is not None for entry in payload.fields):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Only an import form's questions have import mappings",
        )
    is_history_preserving = _is_history_preserving(db, form)

    # Archived fields are addressable here too: naming one in the payload
    # unarchives it. The payload is the target state, and a question the TD
    # wants back is part of that state — it keeps its id, so its answers
    # re-link with no extra work.
    existing_by_id = {
        f.id: f for f in db.query(FormField).filter(FormField.form_id == form.id).all()
    }
    live_by_id = {fid: f for fid, f in existing_by_id.items() if not f.is_archived}
    before = {f.id: _audit_question(f) for f in sorted(live_by_id.values(), key=lambda f: f.order)}

    submitted_ids = {e.id for e in payload.fields if e.id is not None}
    unknown_ids = submitted_ids - set(existing_by_id)
    if unknown_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"field id(s) not found on this form: {sorted(unknown_ids)}",
        )

    def _key_taken(field_key: str) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"field_key '{field_key}' is used twice on this form",
        )

    # Keys are checked against the state this save produces, not the rows as
    # they stand: a key one question gives up in this save is free for another
    # to take in the same save. A blank key on an existing field means "unchanged".
    final_keys = [
        slugify(entry.field_key)
        if entry.field_key
        else (existing_by_id[entry.id].field_key if entry.id is not None else "")
        for entry in payload.fields
    ]
    seen_keys: set[str] = set()
    for key in final_keys:
        if key and key in seen_keys:
            raise _key_taken(key)
        seen_keys.add(key)

    def _validate_config(question_type: str, config: dict | None, field_key: str) -> dict:
        # Only structural/self-contained checks run here, before the batch
        # is flushed — next_field_id resolution needs every field (including
        # ones this same request creates) to have a real id first, so that's
        # deferred to the collect_active_field_errors pass below.
        config = assign_option_ids(config)
        try:
            normalized = validate_field_config(question_type, config)
            validate_reserved_field_key(field_key, question_type)
            validate_other_option(field_key, normalized)
            validate_tournament_preset(field_key, form.tournament_id)
            if AVAILABILITY_FIELD_KEY_PATTERN.match(field_key):
                validate_availability_options(
                    db,
                    form.tournament_id,
                    normalized,
                    availability_field_track_id(field_key),
                )
            if EVENT_PREFERENCE_FIELD_KEY_PATTERN.match(field_key):
                validate_event_preference_options(db, form.tournament_id, question_type, normalized)
            validate_track_status_options(
                db,
                form.tournament_id,
                field_key,
                question_type,
                normalized,
                require_required=form.kind != "import",
            )
        except FormFieldValidationError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)
            ) from e
        return normalized

    def _checked_mapping(entry, config: dict) -> dict | None:
        if entry.import_mapping is None:
            return None
        try:
            validate_import_mapping(entry.question_type, config, entry.import_mapping)
        except FormFieldValidationError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"{entry.label!r}: {e}",
            ) from e
        return entry.import_mapping.model_dump(exclude_none=True)

    removed_fields = [f for fid, f in live_by_id.items() if fid not in submitted_ids]
    followers = _followers_by_anchor(
        existing_by_id.values(),
        submitted_ids,
        drop=set() if is_history_preserving else {f.id for f in removed_fields},
    )
    for field in removed_fields:
        if is_history_preserving:
            field.is_archived = True
        else:
            db.delete(field)

    # Free every key this save gives up before any field takes one. The
    # live-key unique index can't be deferred, and the flush writes rows in its
    # own order, not the payload's, so a key moving between questions (or two
    # swapping) would otherwise collide mid-flush. The placeholder skips the
    # ORM so each field object keeps its old key for the comparisons below.
    for entry, final_key in zip(payload.fields, final_keys, strict=True):
        field = existing_by_id[entry.id] if entry.id is not None else None
        if field is not None and not field.is_archived and final_key != field.field_key:
            db.execute(
                update(FormField)
                .where(FormField.id == field.id)
                .values(field_key=f"pending_{secrets.token_hex(6)}")
                .execution_options(synchronize_session=False)
            )
    db.flush()

    order = 1
    for follower in followers.get(None, []):
        follower.order = order
        order += 1
    for entry in payload.fields:
        if entry.id is not None:
            field = existing_by_id[entry.id]
            # entry.field_key is None/blank when the caller isn't renaming
            # this field at all (the common case — most edits touch label/
            # config, not the key) — that means "leave it alone", not "set it
            # to slugify('')", which the model's snake_case validator rejects.
            new_field_key = slugify(entry.field_key) if entry.field_key else field.field_key
            normalized_config = _validate_config(entry.question_type, entry.config, new_field_key)

            field.is_archived = False
            field.order = order
            field.label = entry.label
            field.description = entry.description
            field.question_type = entry.question_type
            field.field_key = new_field_key
            field.config = normalized_config
            flag_modified(field, "config")
            field.import_mapping = _checked_mapping(entry, normalized_config)
        else:
            field_key = slugify(entry.field_key or "")
            normalized_config = _validate_config(entry.question_type, entry.config, field_key)
            new_field = FormField(
                form_id=form.id,
                order=order,
                label=entry.label,
                description=entry.description,
                question_type=entry.question_type,
                field_key=field_key,
                config=normalized_config,
                import_mapping=_checked_mapping(entry, normalized_config),
                is_archived=False,
            )
            db.add(new_field)
        order += 1
        for follower in followers.get(entry.id, []):
            follower.order = order
            order += 1

    db.flush()

    errors = collect_active_field_errors(db, form)
    if errors:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="; ".join(errors)
        )

    # Editing a FormField never touches the Form row itself, so its
    # onupdate=utcnow wouldn't otherwise fire — bump it explicitly so
    # updated_at (and list_tournament_forms' ordering by it) reflects field
    # add/edit/reorder/delete, not just edits to the form's own name/title/etc.
    form.updated_at = utcnow()
    live_fields = (
        db.query(FormField)
        .filter(FormField.form_id == form.id, FormField.is_archived == False)
        .order_by(FormField.order)
    )
    _log_questions(db, form, current_user, before, live_fields.all())
    db.commit()

    return live_fields.all()


def _followers_by_anchor(
    fields, submitted_ids: set[str], drop: set[str]
) -> dict[str | None, list[FormField]]:
    """Fields missing from the payload, keyed by the submitted field they
    currently follow (None for the start of the form), so renumbering can put
    each back right after it. `drop` names fields about to be deleted."""
    followers: dict[str | None, list[FormField]] = {}
    anchor: str | None = None
    for field in sorted(fields, key=lambda f: (f.order, f.is_archived)):
        if field.id in submitted_ids:
            anchor = field.id
        elif field.id not in drop:
            followers.setdefault(anchor, []).append(field)
    return followers


def _is_history_preserving(db: Session, form: Form) -> bool:
    """Whether edits must preserve what's already been answered. An
    unpublish/restore makes a form editable as a draft again, but it must
    never reopen the destructive draft-edit path once answers exist."""
    return form.status == "published" or (
        db.query(FormResponse.id).filter(FormResponse.form_id == form.id).first() is not None
    )


def _reject_required_and_branching(payload: BulkFieldsUpdate) -> None:
    """Import rows are stored whatever they leave blank, so import forms have neither."""
    for entry in payload.fields:
        config = entry.config or {}
        if config.get("required"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Import form questions can't be required: {entry.label!r}",
            )
        options = config.get("options")
        if isinstance(options, list) and any(
            isinstance(option, dict) and (option.get("next_field_id") or option.get("action"))
            for option in options
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Import form questions can't branch: {entry.label!r}",
            )


def _require_published(form: Form) -> None:
    if form.kind == "import":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Import forms are filled by imports, not submitted",
        )
    if form.status != "published":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Form is '{form.status}', not published — responses aren't accepted",
        )


def _active_fields(db: Session, form: Form) -> list[FormField]:
    # Ordered because track status write-through resolves two fields naming
    # the same track by document order — see _write_through_reserved_fields.
    return (
        db.query(FormField)
        .filter(FormField.form_id == form.id, FormField.is_archived == False)
        .order_by(FormField.order)
        .all()
    )


def _stored_answer_option_ids(
    db: Session, response: FormResponse, active_fields: list[FormField]
) -> dict:
    """The response's answers as option_id lists, in the shape write-through
    expects. A submitted payload carries bare option_ids, but most stored
    answers hold {option_id, value, label} snapshots instead — so replaying
    from storage has to unwrap them first.

    ranked_choice is the one exception: it's flattened to a rank -> option_id
    dict (matching the shape a submitted payload carries) instead of the
    unordered option_id list every other type gets, since event_preference
    write-through needs each option's rank, not just whether it was picked —
    unlike track status, the only other reserved consumer of ranked_choice
    answers, which only cares which options were selected."""
    stored = {
        answer.field_id: answer.value
        for answer in db.query(FormAnswer).filter(FormAnswer.response_id == response.id).all()
    }
    result = {}
    for field in active_fields:
        if field.id not in stored:
            continue
        value = stored[field.id]
        if field.question_type == "ranked_choice" and isinstance(value, dict):
            result[field.id] = {
                rank: (item.get("option_id") if isinstance(item, dict) else item)
                for rank, item in value.items()
            }
        else:
            result[field.id] = sorted(selected_option_ids(field, value))
    return result


def _unwrap_snapshot(item):
    if not isinstance(item, dict) or "option_id" not in item:
        return item
    if "text" in item:
        return {"option_id": item["option_id"], "text": item["text"]}
    return item["option_id"]


def _stored_answers_as_submitted(db: Session, response: FormResponse) -> dict:
    """The response's stored answers in the shape a client submits them —
    bare option_ids where storage holds {option_id, value, label} snapshots —
    so they can be merged with a PATCH payload and replayed through branching
    validation, which matches answers against option_ids."""
    result = {}
    for answer in db.query(FormAnswer).filter(FormAnswer.response_id == response.id):
        value = answer.value
        if isinstance(value, list):
            value = [_unwrap_snapshot(item) for item in value]
        elif isinstance(value, dict) and "option_id" not in value:
            # ranked_choice's {rank: snapshot}, or a grid's {row: snapshot | [snapshots]}
            value = {
                key: [_unwrap_snapshot(i) for i in item]
                if isinstance(item, list)
                else _unwrap_snapshot(item)
                for key, item in value.items()
            }
        else:
            value = _unwrap_snapshot(value)
        result[answer.field_id] = value
    return result


def _require_valid_grid_answers(
    fields: list[FormField], answers: dict, stored: dict | None = None
) -> None:
    invalid = invalid_grid_answer_field_keys(fields, answers, stored)
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid grid answer for field(s): {sorted(invalid)}",
        )


def _require_valid_other_answers(fields: list[FormField], answers: dict) -> None:
    invalid = invalid_other_answer_field_keys(fields, answers)
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Fill in the Other answer for field(s): {sorted(invalid)}",
        )


def _respondent_key(db: Session, form: Form, user: User) -> dict[str, int] | None:
    """The FormResponse columns naming `user`'s response to `form`: their
    membership on a tournament form, their user on a chapter form. None when
    they hold no membership in the form's tournament (a site admin)."""
    if form.owner_type == "chapter":
        return {"user_id": user.id}
    assert form.tournament_id is not None
    membership = get_membership_by_user(db, form.tournament_id, user.id)
    return {"membership_id": membership.id} if membership else None


def _require_respondent_key(db: Session, form: Form, user: User) -> dict[str, int]:
    """`_respondent_key` for a write, which a pending member can't make until they accept."""
    if form.tournament_id is not None:
        membership = get_membership_by_user(db, form.tournament_id, user.id)
        if membership is not None and membership.is_pending:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Accept your invitation to the tournament before responding to its forms",
            )
    key = _respondent_key(db, form, user)
    if key is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Join the tournament to respond to its forms",
        )
    return key


def _answer_changes(fields: list[FormField], before: dict, submitted: dict) -> list[dict]:
    """What changed in these fields' answers, in words, given the stored answers and the
    submitted ones replacing them."""
    changes = []
    for field in fields:
        old = answer_text(field, before.get(field.id))
        new = answer_text(field, snapshot_answer_value(field, submitted[field.id]))
        if old != new:
            changes.append({"question": field.label, "old": old, "new": new})
    return changes


def _store_answers(db: Session, response: FormResponse, fields_by_id: dict, answers: list) -> None:
    for answer_in in answers:
        field = fields_by_id[answer_in.field_id]
        # question_type/field_key record the semantics this answer was given
        # under — `value`'s shape is a function of both, so storing them keeps
        # the answer readable after the field is edited rather than
        # reinterpreting it through whatever the field looks like later.
        db.add(
            FormAnswer(
                response_id=response.id,
                field_id=field.id,
                value=snapshot_answer_value(field, answer_in.value),
                question_type=field.question_type,
                field_key=field.field_key,
            )
        )


# ---------------------------------------------------------------------------
# POST /forms/{form_id}/responses/ — first submission only; a second POST is a
# 409. Editing goes through PATCH below.
# ---------------------------------------------------------------------------
@router.post("/forms/{form_id}/responses/", response_model=FormResponseRead)
def submit_form_response(
    payload: FormResponseCreate,
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_view_access),
    current_user: User = Depends(get_current_user),
):
    require_form_not_archived(form)
    _require_published(form)
    respondent = _require_respondent_key(db, form, current_user)

    existing = db.query(FormResponse).filter_by(form_id=form.id, **respondent).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You have already responded to this form",
        )

    active_fields = _active_fields(db, form)
    invalid_field_ids = {a.field_id for a in payload.answers} - {f.id for f in active_fields}
    if invalid_field_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid field_id(s) for this form: {sorted(invalid_field_ids)}",
        )

    answers_by_field = {answer_in.field_id: answer_in.value for answer_in in payload.answers}
    missing_required = missing_required_field_keys(active_fields, answers_by_field)
    if missing_required:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Missing required field(s): {sorted(missing_required)}",
        )

    duplicate_ranks = duplicate_ranked_choice_field_keys(active_fields, answers_by_field)
    if duplicate_ranks:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Duplicate option selected at multiple ranks: {sorted(duplicate_ranks)}",
        )
    _require_valid_other_answers(active_fields, answers_by_field)
    _require_valid_grid_answers(active_fields, answers_by_field)

    response = FormResponse(form_id=form.id, **respondent)
    db.add(response)
    db.flush()

    _store_answers(db, response, {f.id: f for f in active_fields}, payload.answers)

    if form.owner_type == "tournament":
        # No track scope — a first submission answers the whole form, so every
        # field is legitimately writing for the first time.
        _write_through_reserved_fields(db, form, active_fields, answers_by_field, response)

    _log_response(db, form, response, current_user, FORM_RESPONSE_SUBMITTED)
    db.commit()
    db.refresh(response)
    return response


# ---------------------------------------------------------------------------
# PATCH /forms/{form_id}/responses/me/ — edit a submitted response, only on a
# form with allow_response_edits. The client sends only what changed: a
# replayed answer would re-fire its write-through and can overwrite state a
# newer form already set (see backend/docs/form-edit-lifecycle.md). Required
# and branching validation runs over the merged response, since a changed
# branching answer can make an unanswered required question reachable.
# ---------------------------------------------------------------------------
@router.patch("/forms/{form_id}/responses/me/", response_model=FormResponseRead)
def patch_form_response(
    payload: FormResponseCreate,
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_view_access),
    current_user: User = Depends(get_current_user),
):
    require_form_not_archived(form)
    _require_published(form)
    if not form.allow_response_edits:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This form doesn't allow editing responses",
        )
    respondent = _require_respondent_key(db, form, current_user)

    response = db.query(FormResponse).filter_by(form_id=form.id, **respondent).first()
    if response is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No response to update — submit the form first",
        )

    patched_ids = {answer_in.field_id for answer_in in payload.answers}
    if not patched_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No answers to update")

    active_fields = _active_fields(db, form)
    fields_by_id = {f.id: f for f in active_fields if f.id in patched_ids}
    missing = patched_ids - set(fields_by_id)
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid field_id(s) for this form: {sorted(missing)}",
        )

    answers_by_field = {answer_in.field_id: answer_in.value for answer_in in payload.answers}
    stored = _stored_answers_as_submitted(db, response)
    merged = {**stored, **answers_by_field}
    missing_required = missing_required_field_keys(active_fields, merged)
    if missing_required:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Missing required field(s): {sorted(missing_required)}",
        )

    duplicate_ranks = duplicate_ranked_choice_field_keys(
        list(fields_by_id.values()), answers_by_field
    )
    if duplicate_ranks:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Duplicate option selected at multiple ranks: {sorted(duplicate_ranks)}",
        )
    _require_valid_other_answers(list(fields_by_id.values()), answers_by_field)
    _require_valid_grid_answers(list(fields_by_id.values()), answers_by_field, stored)

    replaced = db.query(FormAnswer).filter(
        FormAnswer.response_id == response.id, FormAnswer.field_id.in_(patched_ids)
    )
    changes = _answer_changes(
        [
            field
            for field in fields_by_id.values()
            if stored.get(field.id) != answers_by_field[field.id]
        ],
        {answer.field_id: answer.value for answer in replaced},
        answers_by_field,
    )
    replaced.delete(synchronize_session=False)
    _store_answers(db, response, fields_by_id, payload.answers)

    response.updated_at = utcnow()

    if form.owner_type == "tournament":
        # Availability is recomputed from the *whole* response, not just the
        # patched fields: it's a union across every availability_* field,
        # diffed against the membership's whole set, so handing it a subset
        # would delete the shifts the unpatched fields contribute. That's safe
        # because the diff is idempotent — unpatched fields resolve to the same
        # ids they already produced.
        #
        # Track status is last-write-wins with no such diff, so it *is* scoped
        # to the patched fields. Replaying an unpatched field would re-fire a
        # write the respondent didn't make here, and the transition rule only
        # blocks demotions — a stale "confirmed" would still land.
        db.flush()
        active_fields = _active_fields(db, form)
        _write_through_reserved_fields(
            db,
            form,
            active_fields,
            _stored_answer_option_ids(db, response, active_fields),
            response,
            track_scope_field_ids=patched_ids,
        )

    if changes:
        _log_response(db, form, response, current_user, FORM_RESPONSE_UPDATED, changes=changes)
    db.commit()
    db.refresh(response)
    return response


def _write_through_reserved_fields(
    db: Session,
    form: Form,
    active_fields: list[FormField],
    answers_by_field: dict[str, object],
    response: FormResponse,
    track_scope_field_ids: set[str] | None = None,
) -> None:
    membership = response.membership
    assert membership is not None

    write_through_reserved_fields(
        db, membership, active_fields, answers_by_field, response, track_scope_field_ids
    )


# ---------------------------------------------------------------------------
# DELETE /forms/{form_id}/fields/{field_id}/ — invalidate a question: delete it
# and its answers. Its own route rather than part of the bulk update, so a
# client bug in the field list can't reach the one irreversible action. Rows
# its answers wrote through stay; see backend/docs/form-edit-lifecycle.md.
# ---------------------------------------------------------------------------
@router.delete("/forms/{form_id}/fields/{field_id}/", status_code=status.HTTP_204_NO_CONTENT)
def invalidate_form_field(
    field_id: str,
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_manage_access),
    current_user: User = Depends(get_current_user),
):
    require_form_not_archived(form)
    require_form_editable(form)
    field = (
        db.query(FormField).filter(FormField.form_id == form.id, FormField.id == field_id).first()
    )
    if field is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Field not found on this form"
        )

    # FormAnswer's FK has no ON DELETE, so its rows go first.
    question = field.label
    answers = (
        db.query(FormAnswer)
        .filter(FormAnswer.field_id == field.id)
        .delete(synchronize_session=False)
    )
    db.delete(field)
    db.flush()

    # Same whole-form pass the bulk update runs. The row is gone, so a live
    # option still branching to it would leave the form unpublishable —
    # reject rather than commit a form nobody can fix without finding it.
    errors = collect_active_field_errors(db, form)
    if errors:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Deleting this field would break the form: {'; '.join(errors)}",
        )

    form.updated_at = utcnow()
    _log_form(db, form, current_user, FORM_QUESTION_DELETED, question=question, answers=answers)
    db.commit()


# ---------------------------------------------------------------------------
# GET /forms/{form_id}/responses/ — all responses to a form, with who gave
# each. Manage access only — this is roster data, not something every member
# should see. Search is client-side; a form's responses are a bounded list.
# ---------------------------------------------------------------------------
@router.get("/forms/{form_id}/responses/", response_model=list[FormResponseManagerRead])
def list_form_responses(
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_manage_access),
):
    responses = (
        db.query(FormResponse)
        .options(
            selectinload(FormResponse.membership).selectinload(TournamentMembership.user),
            selectinload(FormResponse.membership).selectinload(TournamentMembership.person),
            selectinload(FormResponse.user),
            selectinload(FormResponse.answers),
        )
        .filter(FormResponse.form_id == form.id)
        .order_by(FormResponse.submitted_at)
        .all()
    )

    result = []
    for response in responses:
        user = _respondent_user(response)
        result.append(
            FormResponseManagerRead(
                **FormResponseRead.model_validate(response).model_dump(),
                respondent=FormRespondentRead(
                    user_id=_respondent_user_id(response, user),
                    membership_id=response.membership_id,
                    first_name=user.first_name,
                    last_name=user.last_name,
                    email=user.email,
                ),
            )
        )
    return result


def _respondent_user_id(response: FormResponse, user: User | PersonAsUser) -> int | None:
    membership = response.membership
    if membership is None:
        return user.id
    return None if membership.is_pending else membership.user_id


def _respondent_user(response: FormResponse) -> User | PersonAsUser:
    user = response.membership.member_user if response.membership else response.user
    assert user is not None
    return user


# ---------------------------------------------------------------------------
# DELETE /forms/{form_id}/responses/{response_id}/ — a manager removes one
# member's response and its answers.
#
# Write-through data (availability, lunch, event preferences, track statuses)
# is deliberately kept: it's the membership's current truth and may have been
# edited since. Resubmitting re-fires write-through as usual.
#
# Blocked on an archived form or tournament — both are read-only history.
# ---------------------------------------------------------------------------
@router.delete("/forms/{form_id}/responses/{response_id}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_form_response(
    response_id: str,
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_manage_access),
    current_user: User = Depends(get_current_user),
):
    require_form_not_archived(form)
    if form.status == "archived":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This form is archived — unarchive it before deleting responses",
        )

    response = (
        db.query(FormResponse)
        .filter(FormResponse.id == response_id, FormResponse.form_id == form.id)
        .first()
    )
    if response is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Response not found")

    if form.owner_type == "tournament":
        assert form.tournament_id is not None
        respondent = _respondent_user(response)
        # Stored by value, like ownership_transferred: the log has to read
        # right even after the member leaves or is deleted.
        respondent_name = (
            f"{respondent.first_name or ''} {respondent.last_name or ''}".strip()
            or respondent.email
        )
        log_action(
            db,
            form.tournament_id,
            current_user.id,
            FORM_RESPONSE_DELETED,
            target_type="membership",
            target_id=response.membership_id,
            extra_data={
                "form_id": form.id,
                "form_name": form.name,
                "respondent_name": respondent_name,
            },
        )

    db.delete(response)

    # An onboarding step losing its response un-onboards that member.
    if form.tournament_form is not None and form.tournament_form.is_onboarding:
        recompute_onboarding(db, form.tournament_form.tournament_id)

    db.commit()


# ---------------------------------------------------------------------------
# GET /forms/{form_id}/responses/me/ — the current user's own response.
# ---------------------------------------------------------------------------
@router.get("/forms/{form_id}/responses/me/", response_model=FormResponseRead)
def get_my_form_response(
    db: Session = Depends(get_db),
    form: Form = Depends(require_form_view_access),
    current_user: User = Depends(get_current_user),
):
    respondent = _respondent_key(db, form, current_user)
    response = (
        db.query(FormResponse).filter_by(form_id=form.id, **respondent).first()
        if respondent
        else None
    )
    if not response:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No response found")
    return response
