"""Reads a Google Sheet tab and a Google Form's questions for an import.

A TD shares both with the NEXUS service account as an editor, which reads them with one
credential. Editor, because only an editor can read a file's share list, and NEXUS reads a file
only for someone it is shared with.
"""

import json
import re
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any, Literal
from zoneinfo import ZoneInfo

import ijson
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from httplib2 import HttpLib2Error

from app.core.config import get_settings
from app.core.form.import_sources import (
    MAX_COLUMNS,
    Cell,
    ImportSourceError,
    SourceTable,
    build_table,
    collect_rows,
    column_letter,
)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/forms.body.readonly",
    "https://www.googleapis.com/auth/drive.metadata.readonly",
]

_SPREADSHEET_ID = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)")
_GID = re.compile(r"[#&?]gid=(\d+)")
_FORM_ID = re.compile(r"/forms/d/([A-Za-z0-9_-]+)")
_RESPONDER_FORM = re.compile(r"/forms/d/e/")

# Sheets counts days from 1899-12-30.
_SERIAL_EPOCH = datetime(1899, 12, 30)

# Failures to reach Google at all, as opposed to an HttpError answer: token refresh, network
# and timeouts. requests' errors are OSErrors.
_UNREACHABLE = (GoogleAuthError, HttpLib2Error, OSError)

SHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets/"
# Bounds each socket read, not a whole download.
GOOGLE_TIMEOUT_SECONDS = 30
SHEET_READ_DEADLINE_SECONDS = 60
# Fits a compact tab at MAX_ROWS by MAX_COLUMNS of ordinary answers (about 40 MB). Google holds up
# to 10 million cells of 50,000 characters each, so a tab's size can't be trusted to be small.
MAX_SHEET_RESPONSE_BYTES = 48 * 1024 * 1024


def parse_spreadsheet_url(url: str) -> tuple[str, int | None]:
    """The spreadsheet id and, when the link points at a tab, that tab's gid."""
    match = _SPREADSHEET_ID.search(url)
    if not match:
        raise ImportSourceError("That isn't a Google Sheets link.")
    gid = _GID.search(url)
    return match.group(1), int(gid.group(1)) if gid else None


def parse_form_url(url: str) -> str:
    if _RESPONDER_FORM.search(url):
        raise ImportSourceError(
            "Paste the form's edit link (the one ending in /edit), not the link you send "
            "respondents."
        )
    match = _FORM_ID.search(url)
    if not match:
        raise ImportSourceError("That isn't a Google Forms link.")
    return match.group(1)


def _service_account_info() -> dict[str, Any]:
    settings = get_settings()
    try:
        if settings.google_service_account_json:
            return json.loads(settings.google_service_account_json)
        with open(settings.google_service_account_file, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise ImportSourceError("Google Sheets imports aren't set up on this server.") from e


def service_account_email() -> str:
    """The address TDs share their sheet and form with."""
    return _service_account_info()["client_email"]


# ---------------------------------------------------------------------------
# Sheets
# ---------------------------------------------------------------------------


_ROWS = "sheets.item.data.item.rowData.item"


def _cell(value: dict[str, Any]) -> Cell:
    text = (value.get("formattedValue") or "").strip()
    number = value.get("effectiveValue", {}).get("numberValue")
    kind = value.get("effectiveFormat", {}).get("numberFormat", {}).get("type")
    if number is None or kind not in ("DATE", "DATE_TIME"):
        return Cell(text)
    try:
        return Cell(text, when=_SERIAL_EPOCH + timedelta(days=number))
    except OverflowError:
        return Cell(text)


def table_from_grid(chunks: Iterable[bytes]) -> SourceTable:
    """Builds the table from a spreadsheets.get response with grid data for one tab, parsed a row
    at a time as its chunks arrive. A date or time cell keeps its displayed text and gets its
    moment from the serial number, read in the spreadsheet's own timezone. Raises ijson.JSONError
    on a malformed response."""
    timezones = ijson.sendable_list()
    found = ijson.sendable_list()
    # Parsed whole, a tab of blank or formatted cells takes up to 25 times its size in memory.
    rows_parser = ijson.items_coro(found, _ROWS, use_float=True)
    # Google sends the timezone first, so this second parse usually stops after one chunk.
    timezone_parser = ijson.items_coro(timezones, "properties.timeZone")

    def rows() -> Iterator[list[Cell]]:
        for chunk in chunks:
            if not timezones:
                timezone_parser.send(chunk)
            rows_parser.send(chunk)
            yield from ([_cell(value) for value in row.get("values", [])] for row in found)
            found.clear()
        rows_parser.close()
        yield from ([_cell(value) for value in row.get("values", [])] for row in found)

    kept = collect_rows(rows())
    zone = ZoneInfo((timezones[0] if timezones else None) or "UTC")
    return build_table(
        [
            [
                replace(cell, when=cell.when.replace(tzinfo=zone)) if cell.when else cell
                for cell in row
            ]
            for row in kept
        ]
    )


@dataclass(frozen=True)
class SheetTab:
    gid: int
    title: str


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------

QuestionKind = Literal[
    "short_text",
    "long_text",
    "radio",
    "checkbox",
    "dropdown",
    "scale",
    "date",
    "time",
    "grid_radio",
    "grid_checkbox",
]


@dataclass(frozen=True)
class GoogleQuestion:
    """One Google Form question, in the order the form asks it. `options` are the choice
    labels (a grid's column labels, a scale's numbers); `rows` are a grid's row labels."""

    title: str
    kind: QuestionKind
    description: str | None = None
    required: bool = False
    options: list[str] = field(default_factory=list)
    rows: list[str] = field(default_factory=list)
    has_other: bool = False


@dataclass(frozen=True)
class GoogleForm:
    title: str
    questions: list[GoogleQuestion]
    description: str | None = None


_CHOICE_KINDS: dict[str, QuestionKind] = {
    "RADIO": "radio",
    "CHECKBOX": "checkbox",
    "DROP_DOWN": "dropdown",
}


def _question(title: str, description: str | None, question: dict[str, Any]) -> GoogleQuestion:
    def make(kind: QuestionKind, options: list[str] | None = None, has_other: bool = False):
        return GoogleQuestion(
            title=title,
            kind=kind,
            description=description,
            required=bool(question.get("required")),
            options=options or [],
            has_other=has_other,
        )

    if "choiceQuestion" in question:
        choice = question["choiceQuestion"]
        options = choice.get("options", [])
        return make(
            _CHOICE_KINDS.get(choice.get("type", ""), "radio"),
            [o["value"] for o in options if not o.get("isOther") and "value" in o],
            any(o.get("isOther") for o in options),
        )
    if "scaleQuestion" in question:
        scale = question["scaleQuestion"]
        low, high = scale.get("low", 1), scale.get("high", 5)
        return make("scale", [str(n) for n in range(low, high + 1)])
    if "ratingQuestion" in question:
        levels = question["ratingQuestion"].get("ratingScaleLevel", 5)
        return make("scale", [str(n) for n in range(1, levels + 1)])
    if "dateQuestion" in question:
        return make("date")
    if "timeQuestion" in question:
        return make("time")
    paragraph = question.get("textQuestion", {}).get("paragraph", False)
    # File uploads land in the sheet as Drive links, so they read as text too.
    return make("long_text" if paragraph else "short_text")


def form_from_api(form: dict[str, Any]) -> GoogleForm:
    """Builds the questions from a forms.get response, skipping section headers, page breaks,
    images and videos."""
    questions: list[GoogleQuestion] = []
    for item in form.get("items", []):
        title = item.get("title", "")
        description = item.get("description")
        if "questionItem" in item:
            questions.append(_question(title, description, item["questionItem"]["question"]))
        elif "questionGroupItem" in item:
            group = item["questionGroupItem"]
            columns = group.get("grid", {}).get("columns", {})
            questions.append(
                GoogleQuestion(
                    title=title,
                    description=description,
                    kind="grid_checkbox" if columns.get("type") == "CHECKBOX" else "grid_radio",
                    required=any(q.get("required") for q in group.get("questions", [])),
                    options=[o["value"] for o in columns.get("options", []) if "value" in o],
                    rows=[
                        q.get("rowQuestion", {}).get("title", "")
                        for q in group.get("questions", [])
                    ],
                )
            )
    info = form.get("info", {})
    return GoogleForm(
        title=info.get("title", ""),
        questions=questions,
        description=info.get("description") or None,
    )


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class GoogleImportClient:
    """Connects on first use, so a server without Google credentials can still take uploads."""

    @cached_property
    def _credentials(self):
        try:
            return service_account.Credentials.from_service_account_info(
                _service_account_info(), scopes=SCOPES
            )
        except ValueError as e:
            raise ImportSourceError("Google Sheets imports aren't set up on this server.") from e

    @cached_property
    def _sheets(self):
        return build("sheets", "v4", credentials=self._credentials, cache_discovery=False)

    @cached_property
    def _forms(self):
        return build("forms", "v1", credentials=self._credentials, cache_discovery=False)

    @cached_property
    def _drive(self):
        return build("drive", "v3", credentials=self._credentials, cache_discovery=False)

    @cached_property
    def _session(self) -> AuthorizedSession:
        return AuthorizedSession(self._credentials)

    def _not_readable(self, status: int, what: str) -> ImportSourceError:
        if status in (403, 404):
            return ImportSourceError(
                f"NEXUS can't open that {what}. Check the link, and share the {what} with "
                f"{service_account_email()} as an editor."
            )
        return self._unreachable(what)

    def require_shared_with(self, file_id: str, accepted: list[str], what: str) -> None:
        """Raises unless the file's share list names one of the `accepted` emails itself. Sharing with a domain, a
        group or anyone with the link doesn't count."""
        emails: set[str] = set()
        page_token = None
        try:
            while True:
                response = (
                    self._drive.permissions()
                    .list(
                        fileId=file_id,
                        fields="nextPageToken,permissions(type,emailAddress)",
                        supportsAllDrives=True,
                        pageSize=100,
                        pageToken=page_token,
                    )
                    .execute()
                )
                emails |= {
                    p["emailAddress"].lower()
                    for p in response.get("permissions", [])
                    if p.get("type") == "user" and p.get("emailAddress")
                }
                page_token = response.get("nextPageToken")
                if not page_token:
                    break
        except HttpError as e:
            raise self._not_readable(e.resp.status, what) from e
        except _UNREACHABLE as e:
            raise self._unreachable(what) from e
        if emails.isdisjoint(accepted):
            whose = (
                f"your NEXUS email, {accepted[0]}"
                if len(accepted) == 1
                else f"any of your NEXUS emails ({', '.join(accepted)})"
            )
            raise ImportSourceError(
                f"That {what} isn't shared with {whose}. Ask its owner to add you, then try again."
            )

    def _unreachable(self, what: str) -> ImportSourceError:
        return ImportSourceError(f"Google couldn't return the {what}. Try again in a moment.")

    def sheet_tabs(self, spreadsheet_id: str) -> list[SheetTab]:
        try:
            response = (
                self._sheets.spreadsheets()
                .get(spreadsheetId=spreadsheet_id, fields="sheets.properties(sheetId,title)")
                .execute()
            )
        except HttpError as e:
            raise self._not_readable(e.resp.status, "sheet") from e
        except _UNREACHABLE as e:
            raise self._unreachable("sheet") from e
        return [
            SheetTab(gid=s["properties"]["sheetId"], title=s["properties"]["title"])
            for s in response.get("sheets", [])
        ]

    def sheet_table(self, spreadsheet_id: str, tab: str) -> SourceTable:
        """Streams the tab's grid data, so an oversized tab is refused before it fills memory."""
        quoted = "'" + tab.replace("'", "''") + "'"
        params = {
            # One column past the limit, so build_table still reports a tab that's too wide.
            "ranges": f"{quoted}!A:{column_letter(MAX_COLUMNS)}",
            "fields": (
                "properties.timeZone,sheets.data.rowData.values("
                "formattedValue,effectiveValue.numberValue,effectiveFormat.numberFormat.type)"
            ),
            # Google indents its JSON by default, which more than doubles a tab's size.
            "prettyPrint": "false",
        }
        deadline = time.monotonic() + SHEET_READ_DEADLINE_SECONDS
        try:
            with self._session.get(
                SHEETS_URL + spreadsheet_id,
                params=params,
                stream=True,
                timeout=GOOGLE_TIMEOUT_SECONDS,
            ) as response:
                if response.status_code != 200:
                    raise self._not_readable(response.status_code, "sheet")
                return table_from_grid(self._bounded(response.iter_content(64 * 1024), deadline))
        except (*_UNREACHABLE, ijson.JSONError) as e:
            raise self._unreachable("sheet") from e

    def _bounded(self, chunks: Iterator[bytes], deadline: float) -> Iterator[bytes]:
        size = 0
        for chunk in chunks:
            size += len(chunk)
            if size > MAX_SHEET_RESPONSE_BYTES:
                raise ImportSourceError(
                    "That tab is too large to import. Delete the rows and columns "
                    "below and beside your data, or copy the data to a new tab."
                )
            if time.monotonic() > deadline:
                raise self._unreachable("sheet")
            yield chunk

    def form(self, form_id: str) -> GoogleForm:
        try:
            response = self._forms.forms().get(formId=form_id).execute()
        except HttpError as e:
            raise self._not_readable(e.resp.status, "form") from e
        except _UNREACHABLE as e:
            raise self._unreachable("form") from e
        return form_from_api(response)
