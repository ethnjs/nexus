import asyncio
import logging
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from app.api.routes.tournament.memberships import membership_detail
from app.core.auth import get_current_user
from app.core.form import slugify
from app.core.form.import_inference import field_keys, infer_fields
from app.core.form.import_sources import (
    MAX_UPLOAD_BYTES,
    ImportSourceError,
    SourceTable,
    read_upload,
    xlsx_sheet_names,
)
from app.core.form.imports import ImportResult, run_import
from app.core.form.permissions import (
    require_form_editable,
    require_form_manage_access,
    require_form_not_archived,
)
from app.core.form.validation import FormFieldValidationError, validate_field_config
from app.core.tournament import get_tournament, require_not_archived, tournament_display_name
from app.core.tournament.audit import (
    ACCOUNT_CREATED,
    FORM_IMPORTED,
    IMPORT_EMAIL_SENT,
    MEMBER_ADDED,
    log_action,
)
from app.core.tournament.display_config import MEMBERS_PANEL
from app.core.tournament.permissions import (
    MANAGE_FORMS,
    MANAGE_MEMBERS,
    has_permission,
    require_all_permissions,
)
from app.db.session import get_db, get_session_factory
from app.models.models import Form as FormModel
from app.models.models import FormField, TournamentForm, User
from app.schemas.form import FormRead
from app.schemas.form_import import (
    ImportReport,
    ImportSettingsRead,
    ImportSettingsUpdate,
    ImportSource,
)
from app.services.email_service import (
    send_invitation_sign_in_email,
    send_invitation_sign_up_email,
)
from app.services.google_import import (
    GoogleImportClient,
    parse_form_url,
    parse_spreadsheet_url,
    service_account_email,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["imports"])

require_import_access = require_all_permissions(MANAGE_FORMS, MANAGE_MEMBERS)

# How many people a dry run previews unasked; the rest are previewed one at a time.
PREVIEW_SAMPLE = 25


def get_google_client() -> GoogleImportClient:
    return GoogleImportClient()


def _unprocessable(e: ImportSourceError | FormFieldValidationError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e))


def read_upload_bytes(file: UploadFile) -> bytes:
    # One byte past the cap is enough to know it's over, without reading a huge file.
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise ImportSourceError("The file is larger than 4 MB.")
    return data


def _sheet_url(spreadsheet_id: str) -> str:
    return f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"


def require_shared(google: GoogleImportClient, file_id: str, user: User, what: str) -> None:
    """Every Google file is read for someone it's shared with, so a link alone can't be used to
    read a sheet shared with the service account for another tournament. Site admins are exempt."""
    if user.role != "admin":
        google.require_shared_with(file_id, user.email, what)


def read_sheet(
    google: GoogleImportClient, sheet_url: str, tab: str | None, user: User
) -> tuple[str, str, SourceTable]:
    """The spreadsheet id, the tab read (the named one, else the one the link points at, else
    the first) and its table."""
    spreadsheet_id, gid = parse_spreadsheet_url(sheet_url)
    require_shared(google, spreadsheet_id, user, "sheet")
    tabs = google.sheet_tabs(spreadsheet_id)
    if not tabs:
        raise ImportSourceError("That spreadsheet has no tabs.")
    if tab is None:
        tab = next((t.title for t in tabs if t.gid == gid), tabs[0].title)
    elif tab not in {t.title for t in tabs}:
        raise ImportSourceError(f"The spreadsheet has no tab named {tab!r}.")
    return spreadsheet_id, tab, google.sheet_table(spreadsheet_id, tab)


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/imports/service-account/
# ---------------------------------------------------------------------------


class ServiceAccountRead(BaseModel):
    email: str


@router.get(
    "/tournaments/{tournament_id}/imports/service-account/",
    response_model=ServiceAccountRead,
    tags=["tournaments"],
    responses={422: {"description": "Google imports aren't set up on this server"}},
)
def get_import_service_account(_: User = Depends(require_import_access)):
    """The address to share a Google Sheet and Form with before importing from them."""
    try:
        return ServiceAccountRead(email=service_account_email())
    except ImportSourceError as e:
        raise _unprocessable(e) from e


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/imports/tabs/
# ---------------------------------------------------------------------------


class ImportTabsRead(BaseModel):
    tabs: list[str]
    # The tab a Google Sheets link points at, or the first one.
    selected: str | None = None


@router.post(
    "/tournaments/{tournament_id}/imports/tabs/",
    response_model=ImportTabsRead,
    tags=["tournaments"],
    responses={422: {"description": "The source can't be read"}},
)
def list_import_tabs(
    file: Annotated[UploadFile | None, File()] = None,
    sheet_url: Annotated[str | None, Form()] = None,
    google: GoogleImportClient = Depends(get_google_client),
    current_user: User = Depends(require_import_access),
):
    """The tabs of a Google Sheet or the sheets of an XLSX upload, to pick which to import. A CSV
    has none."""
    try:
        if file is not None:
            if not (file.filename or "").lower().endswith(".xlsx"):
                return ImportTabsRead(tabs=[])
            names = xlsx_sheet_names(read_upload_bytes(file))
            return ImportTabsRead(tabs=names, selected=names[0] if names else None)
        if sheet_url is None:
            raise ImportSourceError("Send a file or a Google Sheets link.")
        spreadsheet_id, gid = parse_spreadsheet_url(sheet_url)
        require_shared(google, spreadsheet_id, current_user, "sheet")
        tabs = google.sheet_tabs(spreadsheet_id)
        selected = next((t.title for t in tabs if t.gid == gid), tabs[0].title if tabs else None)
        return ImportTabsRead(tabs=[t.title for t in tabs], selected=selected)
    except ImportSourceError as e:
        raise _unprocessable(e) from e


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/forms/imports/
# ---------------------------------------------------------------------------


@router.post(
    "/tournaments/{tournament_id}/forms/imports/",
    response_model=FormRead,
    status_code=status.HTTP_201_CREATED,
    tags=["tournaments"],
    responses={422: {"description": "The source can't be read, or has no email column"}},
)
def create_import_form(
    tournament_id: int,
    name: Annotated[str, Form(min_length=1, max_length=255)],
    file: Annotated[UploadFile | None, File()] = None,
    sheet_url: Annotated[str | None, Form()] = None,
    tab: Annotated[str | None, Form()] = None,
    form_url: Annotated[str | None, Form()] = None,
    email_column: Annotated[str | None, Form()] = None,
    db: Session = Depends(get_db),
    google: GoogleImportClient = Depends(get_google_client),
    current_user: User = Depends(require_import_access),
):
    """Creates a draft import form whose questions are proposed from a file upload or a Google
    Sheet tab, and from the Google Form behind it when `form_url` (its edit link) is given.
    Nothing is imported yet."""
    require_not_archived(get_tournament(tournament_id, db))
    if (file is None) == (sheet_url is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Send either a file or a Google Sheets link",
        )

    try:
        if file is not None:
            filename = file.filename or ""
            table = read_upload(filename, read_upload_bytes(file), tab)
            source: dict = {"kind": "upload", "file_type": filename.rsplit(".", 1)[-1].lower()}
            if tab is not None:
                source["sheet_tab"] = tab
        else:
            assert sheet_url is not None
            spreadsheet_id, tab, table = read_sheet(google, sheet_url, tab, current_user)
            source: dict = {
                "kind": "google_sheet",
                "spreadsheet_id": spreadsheet_id,
                "sheet_tab": tab,
            }
        source["headers"] = table.headers
        google_form = None
        if form_url:
            source["google_form_id"] = parse_form_url(form_url)
            require_shared(google, source["google_form_id"], current_user, "form")
            google_form = google.form(source["google_form_id"])
    except ImportSourceError as e:
        raise _unprocessable(e) from e

    if email_column is not None and email_column not in table.headers:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"The source has no column named {email_column!r}",
        )
    inferred = infer_fields(table, google_form, email_column)
    if inferred.identity is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No column looks like an email address. Pick the email column.",
        )

    form = FormModel(
        name=name,
        title=(google_form.title if google_form else None) or name,
        description=google_form.description if google_form else None,
        owner_type="tournament",
        tournament_id=tournament_id,
        kind="import",
        import_source=ImportSource.model_validate(source).model_dump(exclude_none=True),
        created_by=current_user.id,
    )
    db.add(form)
    db.flush()
    db.add(TournamentForm(tournament_id=tournament_id, form_id=form.id))
    for order, (inferred_field, key) in enumerate(
        zip(inferred.fields, field_keys(inferred.fields), strict=True), start=1
    ):
        try:
            config = validate_field_config(inferred_field.question_type, inferred_field.config)
        except FormFieldValidationError as e:
            raise _unprocessable(e) from e
        db.add(
            FormField(
                form_id=form.id,
                order=order,
                label=inferred_field.label,
                description=inferred_field.description,
                question_type=inferred_field.question_type,
                field_key=slugify(key),
                config=config,
                import_mapping=inferred_field.import_mapping.model_dump(exclude_none=True),
            )
        )
    db.commit()
    db.refresh(form)
    return form


# ---------------------------------------------------------------------------
# GET / PATCH /forms/{form_id}/import/
# ---------------------------------------------------------------------------


def require_import_form(
    form: FormModel = Depends(require_form_manage_access),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FormModel:
    """An import form, for someone who may also manage members."""
    if form.kind != "import":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import form not found")
    assert form.tournament_id is not None
    if not has_permission(current_user, form.tournament_id, MANAGE_MEMBERS, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
        )
    return form


def _remember_headers(form: FormModel, headers: list[str]) -> None:
    assert form.import_source is not None
    form.import_source = {**form.import_source, "headers": headers}


def _settings(db: Session, form: FormModel) -> ImportSettingsRead:
    fields = (
        db.query(FormField)
        .filter(FormField.form_id == form.id, FormField.is_archived == False)  # noqa: E712
        .all()
    )
    return ImportSettingsRead.model_validate(
        {
            "source": form.import_source,
            "mappings": {f.id: f.import_mapping for f in fields if f.import_mapping},
        }
    )


@router.get("/forms/{form_id}/import/", response_model=ImportSettingsRead)
def get_import_settings(
    db: Session = Depends(get_db), form: FormModel = Depends(require_import_form)
):
    return _settings(db, form)


@router.patch("/forms/{form_id}/import/", response_model=ImportSettingsRead)
def update_import_settings(
    payload: ImportSettingsUpdate,
    db: Session = Depends(get_db),
    form: FormModel = Depends(require_import_form),
    google: GoogleImportClient = Depends(get_google_client),
    current_user: User = Depends(get_current_user),
):
    """Changes which tab or sheet is read, or whether rows become guests instead of pending
    members. A Google Sheet's new tab is read for its headers; an XLSX's are read at its next
    dry run or import."""
    require_form_not_archived(form)
    require_form_editable(form)
    assert form.import_source is not None
    source = ImportSource.model_validate(form.import_source)
    if payload.as_guests is not None:
        source.as_guests = payload.as_guests
    if payload.sheet_tab is not None:
        if source.file_type == "csv":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="A CSV has no sheets"
            )
        source.sheet_tab = payload.sheet_tab
        if source.kind == "google_sheet":
            assert source.spreadsheet_id is not None
            try:
                _, _, table = read_sheet(
                    google, _sheet_url(source.spreadsheet_id), payload.sheet_tab, current_user
                )
            except ImportSourceError as e:
                raise _unprocessable(e) from e
            source.headers = table.headers
    form.import_source = source.model_dump(exclude_none=True)
    db.commit()
    return _settings(db, form)


# ---------------------------------------------------------------------------
# POST /forms/{form_id}/import/
# ---------------------------------------------------------------------------


def _preview_members(
    db: Session, form: FormModel, result: ImportResult, viewer_id: int, row: int | None
) -> None:
    """Fills the report's member_previews from the dry run's unsaved writes: `row`'s alone, or a
    sample that starts with the people whose rows have problems."""
    assert form.tournament_id is not None
    report = result.report
    if row is not None:
        rows = [row]
    else:
        problem_rows = {p.row for p in report.problems}
        people = sorted(report.people, key=lambda p: (p.row not in problem_rows, p.row))
        rows = [p.row for p in people[:PREVIEW_SAMPLE]]
    # Write-through changed rows this session already holds; read them as they now are.
    db.expire_all()
    for r in rows:
        membership_id = result.membership_id_by_row.get(r)
        if membership_id is not None:
            report.member_previews[r] = membership_detail(
                db, form.tournament_id, membership_id, viewer_id, MEMBERS_PANEL, None
            )


@dataclass
class _ImportEmail:
    email: str
    name: str
    # sign_up for an unclaimed account, sign_in for an active one.
    kind: Literal["sign_up", "sign_in"]
    membership_id: int


async def _send_import_emails(
    session_factory: sessionmaker[Session],
    tournament_id: int,
    actor_id: int,
    tournament_name: str,
    form_id: str,
    form_name: str,
    emails: list[_ImportEmail],
) -> None:
    """Sends each person the import added their email, then logs one `import_email_sent` entry
    per person saying whether it went out. Runs after the response, in its own session."""
    senders = {"sign_up": send_invitation_sign_up_email, "sign_in": send_invitation_sign_in_email}
    results = await asyncio.gather(
        *(senders[e.kind](e.email, tournament_name, f"/forms/{form_id}/view") for e in emails),
        return_exceptions=True,
    )
    for e, r in zip(emails, results, strict=True):
        if isinstance(r, Exception):
            logger.error("Import email failed: %s to %s", e.kind, e.email, exc_info=r)

    def log() -> None:
        with session_factory() as db:
            for e, r in zip(emails, results, strict=True):
                log_action(
                    db,
                    tournament_id,
                    actor_id,
                    IMPORT_EMAIL_SENT,
                    target_type="membership",
                    target_id=e.membership_id,
                    extra_data={
                        "email": e.email,
                        "name": e.name,
                        "kind": e.kind,
                        "status": "failed" if isinstance(r, Exception) else "sent",
                        "form_id": form_id,
                        "form_name": form_name,
                    },
                )
            db.commit()

    await run_in_threadpool(log)


@router.post(
    "/forms/{form_id}/import/",
    response_model=ImportReport,
    responses={
        422: {"description": "The source can't be read, or no question lands in Account email"}
    },
)
def import_rows(
    background_tasks: BackgroundTasks,
    dry_run: Annotated[bool, Form()] = True,
    send_emails: Annotated[bool, Form()] = False,
    preview_row: Annotated[int | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    db: Session = Depends(get_db),
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    form: FormModel = Depends(require_import_form),
    google: GoogleImportClient = Depends(get_google_client),
    current_user: User = Depends(get_current_user),
):
    """Reads the source again (an upload is sent again as `file`) and imports each row as a
    response. Someone already in the tournament keeps their membership. Anyone else becomes a
    pending member, who must accept before their account is linked (an email with no account
    gets an invited one, linked at once), or, when the import adds guests, a guest with no
    account, matched on re-import by email or else by name. A pending member's or guest's
    details follow the row. Re-importing overwrites the responses of the people in the source
    and keeps everyone else's. With `dry_run` (the default) nothing is saved, and the report
    says what the import would do. With `send_emails`, each pending member the import adds is
    emailed: an unclaimed account is asked to sign up and claim it, an active one to sign in.

    A dry run's report includes how the members panel would show a sample of the people, or
    only the person on `preview_row`."""
    require_form_not_archived(form)
    require_form_editable(form)
    assert form.import_source is not None and form.tournament is not None
    assert form.tournament_id is not None
    source = ImportSource.model_validate(form.import_source)
    try:
        if source.kind == "upload":
            if file is None:
                raise ImportSourceError("Upload the file to import.")
            filename = file.filename or ""
            if not filename.lower().endswith(f".{source.file_type}"):
                raise ImportSourceError(f"This import reads a .{source.file_type} file.")
            table = read_upload(filename, read_upload_bytes(file), source.sheet_tab)
        else:
            assert source.spreadsheet_id is not None and source.sheet_tab is not None
            require_shared(google, source.spreadsheet_id, current_user, "sheet")
            table = google.sheet_table(source.spreadsheet_id, source.sheet_tab)
    except ImportSourceError as e:
        raise _unprocessable(e) from e

    # The source was read, so its headers are kept even when the run fails or is a dry run:
    # a TD fixing a renamed column needs the new names in the builder.
    try:
        result = run_import(db, form, table, form.tournament.timezone, dry_run)
    except ImportSourceError as e:
        db.rollback()
        _remember_headers(form, table.headers)
        db.commit()
        raise _unprocessable(e) from e

    if dry_run:
        _preview_members(db, form, result, current_user.id, preview_row)
        db.rollback()
        _remember_headers(form, table.headers)
        db.commit()
        return result.report

    _remember_headers(form, table.headers)
    report = result.report
    log_action(
        db,
        form.tournament_id,
        current_user.id,
        FORM_IMPORTED,
        target_type="form",
        extra_data={
            "form_id": form.id,
            "form_name": form.name,
            "source": source.kind,
            "rows": report.rows,
            "imported": report.imported,
            "invited_user_ids": result.invited_user_ids,
            "membership_ids": result.membership_ids,
            "response_ids": result.response_ids,
            "overwritten_response_ids": result.overwritten_response_ids,
            "emailed": result.sign_up_emails + result.sign_in_emails if send_emails else [],
        },
    )
    # One entry per person as well, so an admin can trace how someone came to have an account
    # or a membership.
    emails: list[_ImportEmail] = []
    sign_up = set(result.sign_up_emails)
    for person in report.people:
        person_data = {
            "email": person.email,
            "name": person.name,
            "source": "import",
            "form_id": form.id,
            "form_name": form.name,
            "guest": person.guest,
        }
        membership_id = result.membership_id_by_row[person.row]
        if person.new_account:
            log_action(
                db,
                form.tournament_id,
                current_user.id,
                ACCOUNT_CREATED,
                target_type="user",
                target_id=result.user_id_by_row[person.row],
                extra_data=person_data,
            )
        if person.new_member:
            log_action(
                db,
                form.tournament_id,
                current_user.id,
                MEMBER_ADDED,
                target_type="membership",
                target_id=membership_id,
                extra_data=person_data,
            )
            if person.guest:
                continue
            assert person.email is not None
            emails.append(
                _ImportEmail(
                    email=person.email,
                    name=person.name,
                    kind="sign_up" if person.email in sign_up else "sign_in",
                    membership_id=membership_id,
                )
            )
    db.commit()
    if send_emails and emails:
        background_tasks.add_task(
            _send_import_emails,
            session_factory,
            form.tournament_id,
            current_user.id,
            tournament_display_name(form.tournament),
            form.id,
            form.name,
            emails,
        )
    return report
