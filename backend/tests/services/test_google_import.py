import json
from collections.abc import Iterator
from datetime import datetime
from zoneinfo import ZoneInfo

import httplib2
import pytest
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
from httplib2 import ServerNotFoundError

from app.core.form import import_sources
from app.core.form.import_sources import ImportSourceError
from app.services import google_import
from app.services.google_import import (
    GoogleImportClient,
    GoogleQuestion,
    form_from_api,
    parse_form_url,
    parse_spreadsheet_url,
    table_from_grid,
)


def test_parse_spreadsheet_url():
    url = "https://docs.google.com/spreadsheets/d/1AbC-d_9/edit#gid=123"
    assert parse_spreadsheet_url(url) == ("1AbC-d_9", 123)
    assert parse_spreadsheet_url("https://docs.google.com/spreadsheets/d/1AbC/edit") == (
        "1AbC",
        None,
    )
    with pytest.raises(ImportSourceError):
        parse_spreadsheet_url("https://example.com/sheet")


def test_parse_form_url_needs_the_edit_link():
    assert parse_form_url("https://docs.google.com/forms/d/1FoRm_id/edit") == "1FoRm_id"
    with pytest.raises(ImportSourceError, match="edit link"):
        parse_form_url("https://docs.google.com/forms/d/e/1FAIpQ/viewform")


def test_table_from_grid_reads_dates_in_the_sheet_timezone():
    def cell(text, number=None, kind=None):
        value = {"formattedValue": text}
        if number is not None:
            value["effectiveValue"] = {"numberValue": number}
        if kind:
            value["effectiveFormat"] = {"numberFormat": {"type": kind}}
        return value

    # The timezone comes last, so the rows before it still get it.
    response = {
        "sheets": [
            {
                "data": [
                    {
                        "rowData": [
                            {"values": [cell("Timestamp"), cell("Age"), cell("When")]},
                            # 46339.5 is 2026-11-13 12:00 in the sheet's timezone.
                            {
                                "values": [
                                    cell("11/13/2026 12:00:00", 46339.5, "DATE_TIME"),
                                    cell("17", 17, "NUMBER"),
                                    # Past datetime's range, so it stays text.
                                    cell("Someday", 1e10, "DATE"),
                                ]
                            },
                        ]
                    }
                ]
            }
        ],
        "properties": {"timeZone": "America/Los_Angeles"},
    }
    table = table_from_grid([json.dumps(response).encode()])
    stamp, age, someday = table.rows[0]
    assert stamp.text == "11/13/2026 12:00:00"
    assert stamp.when == datetime(2026, 11, 13, 12, tzinfo=ZoneInfo("America/Los_Angeles"))
    assert (age.text, age.when) == ("17", None)
    assert (someday.text, someday.when) == ("Someday", None)

    response = {**response, "properties": {"timeZone": None}}
    [[stamp, _, _]] = table_from_grid([json.dumps(response).encode()]).rows
    assert stamp.when == datetime(2026, 11, 13, 12, tzinfo=ZoneInfo("UTC"))


def _grid(*rows: list[str]) -> dict:
    row_data = [{"values": [{"formattedValue": text} for text in row]} for row in rows]
    return {"properties": {"timeZone": "UTC"}, "sheets": [{"data": [{"rowData": row_data}]}]}


def test_table_from_grid_stops_scanning_blank_rows_without_reading_further(monkeypatch):
    monkeypatch.setattr(import_sources, "MAX_SCANNED_ROWS", 3)

    def chunks() -> Iterator[bytes]:
        yield json.dumps(_grid(["Email"], [], [], [], ["a@x.com"])).encode()
        raise AssertionError("read past the scan limit")

    with pytest.raises(ImportSourceError, match="counting blank ones"):
        table_from_grid(chunks())


class _Response:
    def __init__(self, status_code: int = 200, chunks: tuple[bytes, ...] = ()):
        self.status_code = status_code
        self.chunks = chunks

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:
        yield from self.chunks


class _Session:
    """Stands in for the AuthorizedSession that streams a tab's grid data."""

    def __init__(self, response: _Response):
        self.response = response
        self.requests: list[tuple[str, dict]] = []

    def get(self, url: str, params: dict, stream: bool, timeout: float) -> _Response:
        assert stream and timeout
        self.requests.append((url, params))
        return self.response


def test_sheet_table_streams_the_tab_up_to_the_column_limit():
    body = json.dumps(_grid(["Email"], ["a@x.com"])).encode()
    client = GoogleImportClient()
    session = _Session(_Response(chunks=(body[:10], body[10:])))
    # Where cached_property keeps its value, so the real session is never built.
    client.__dict__["_session"] = session
    table = client.sheet_table("abc", "Form Responses '1")
    assert table.headers == ["Email"]
    [(url, params)] = session.requests
    assert url == "https://sheets.googleapis.com/v4/spreadsheets/abc"
    # Column GS is one past the 200-column limit.
    assert params["ranges"] == "'Form Responses ''1'!A:GS"
    # Indented JSON would more than double what counts against MAX_SHEET_RESPONSE_BYTES.
    assert params["prettyPrint"] == "false"


def test_sheet_table_refuses_an_oversized_slow_or_unshared_tab(monkeypatch):
    monkeypatch.setattr(google_import, "service_account_email", lambda: "nexus@iam.example")
    client = GoogleImportClient()

    monkeypatch.setattr(google_import, "MAX_SHEET_RESPONSE_BYTES", 5)
    client.__dict__["_session"] = _Session(_Response(chunks=(b"{}", b"{}{}")))
    with pytest.raises(ImportSourceError, match="too large to import"):
        client.sheet_table("abc", "Tab")

    monkeypatch.setattr(google_import, "MAX_SHEET_RESPONSE_BYTES", 1024)
    monkeypatch.setattr(google_import, "SHEET_READ_DEADLINE_SECONDS", -1)
    client.__dict__["_session"] = _Session(_Response(chunks=(b"{}",)))
    with pytest.raises(ImportSourceError, match="Google couldn't return the sheet"):
        client.sheet_table("abc", "Tab")

    monkeypatch.setattr(google_import, "SHEET_READ_DEADLINE_SECONDS", 60)
    client.__dict__["_session"] = _Session(_Response(chunks=(b'{"sheets": [',)))
    with pytest.raises(ImportSourceError, match="Google couldn't return the sheet"):
        client.sheet_table("abc", "Tab")

    client.__dict__["_session"] = _Session(_Response(status_code=404))
    with pytest.raises(ImportSourceError, match="nexus@iam.example as an editor"):
        client.sheet_table("abc", "Tab")


def test_form_from_api_maps_each_question_kind():
    def item(title, question):
        return {"title": title, "questionItem": {"question": question}}

    form = form_from_api(
        {
            "info": {"title": "Volunteer interest", "description": "Thanks for helping!"},
            "items": [
                {"title": "Section", "pageBreakItem": {}},
                item("Name", {"required": True, "textQuestion": {}}),
                item("Notes", {"textQuestion": {"paragraph": True}}),
                item(
                    "Shirt",
                    {
                        "choiceQuestion": {
                            "type": "DROP_DOWN",
                            "options": [{"value": "S"}, {"value": "M"}],
                        }
                    },
                ),
                item(
                    "Events",
                    {
                        "choiceQuestion": {
                            "type": "CHECKBOX",
                            "options": [{"value": "Anatomy"}, {"isOther": True}],
                        }
                    },
                ),
                item("Comfort", {"scaleQuestion": {"low": 1, "high": 3}}),
                item("Birthday", {"dateQuestion": {}}),
                {
                    "title": "Rank",
                    "questionGroupItem": {
                        "questions": [
                            {"required": True, "rowQuestion": {"title": "Anatomy"}},
                            {"rowQuestion": {"title": "Forensics"}},
                        ],
                        "grid": {"columns": {"type": "RADIO", "options": [{"value": "1st"}]}},
                    },
                },
            ],
        }
    )
    assert (form.title, form.description) == ("Volunteer interest", "Thanks for helping!")
    assert form.questions == [
        GoogleQuestion(title="Name", kind="short_text", required=True),
        GoogleQuestion(title="Notes", kind="long_text"),
        GoogleQuestion(title="Shirt", kind="dropdown", options=["S", "M"]),
        GoogleQuestion(title="Events", kind="checkbox", options=["Anatomy"], has_other=True),
        GoogleQuestion(title="Comfort", kind="scale", options=["1", "2", "3"]),
        GoogleQuestion(title="Birthday", kind="date"),
        GoogleQuestion(
            title="Rank",
            kind="grid_radio",
            required=True,
            options=["1st"],
            rows=["Anatomy", "Forensics"],
        ),
    ]


class _Unreachable:
    """Stands in for a Sheets or Forms service whose requests never reach Google."""

    def __init__(self, error: Exception):
        self.error = error

    def __getattr__(self, name):
        return lambda *args, **kwargs: self

    def execute(self):
        raise self.error


@pytest.mark.parametrize(
    "error", [RefreshError("token"), ServerNotFoundError("dns"), TimeoutError("slow")]
)
def test_unreachable_google_is_a_readable_error(error):
    client = GoogleImportClient()
    client._sheets = client._forms = _Unreachable(error)
    with pytest.raises(ImportSourceError, match="Google couldn't return the sheet"):
        client.sheet_tabs("abc")
    with pytest.raises(ImportSourceError, match="Google couldn't return the form"):
        client.form("abc")


def test_malformed_service_account_key_is_not_set_up(monkeypatch):
    monkeypatch.setattr(google_import, "_service_account_info", lambda: {"type": "service_account"})
    with pytest.raises(ImportSourceError, match="aren't set up"):
        GoogleImportClient().sheet_tabs("abc")


class _Drive:
    """Stands in for the Drive service, answering permissions().list() page by page."""

    def __init__(self, *pages, error: Exception | None = None):
        self.pages = list(pages)
        self.error = error
        self.tokens: list[str | None] = []

    def permissions(self):
        return self

    def list(self, **kwargs):
        self.tokens.append(kwargs.get("pageToken"))
        return self

    def execute(self):
        if self.error is not None:
            raise self.error
        return self.pages[len(self.tokens) - 1]


def test_require_shared_with_reads_every_page_and_counts_only_named_users():
    client = GoogleImportClient()
    client._drive = _Drive(
        {
            "permissions": [
                {"type": "anyone"},
                {"type": "domain", "domain": "example.com"},
                {"type": "group", "emailAddress": "td@example.com"},
            ],
            "nextPageToken": "next",
        },
        {"permissions": [{"type": "user", "emailAddress": "TD@Example.com"}]},
    )
    client.require_shared_with("abc", ["td@school.edu", "td@example.com"], "sheet")
    assert client._drive.tokens == [None, "next"]

    client._drive = _Drive({"permissions": [{"type": "domain", "domain": "example.com"}]})
    with pytest.raises(ImportSourceError, match="isn't shared with your NEXUS email"):
        client.require_shared_with("abc", ["td@example.com"], "sheet")


def test_require_shared_with_asks_for_editor_when_google_hides_the_list(monkeypatch):
    monkeypatch.setattr(google_import, "service_account_email", lambda: "nexus@iam.example")
    forbidden = HttpError(httplib2.Response({"status": 403}), b"")
    client = GoogleImportClient()
    client._drive = _Drive(error=forbidden)
    with pytest.raises(ImportSourceError, match="nexus@iam.example as an editor"):
        client.require_shared_with("abc", ["td@example.com"], "form")
