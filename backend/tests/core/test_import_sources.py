import io
import re
import zipfile
from collections.abc import Callable
from datetime import datetime

import pytest
from openpyxl import Workbook

from app.core.form import import_sources
from app.core.form.import_sources import (
    ImportSourceError,
    column_letter,
    read_csv,
    read_upload,
    read_xlsx,
    xlsx_sheet_names,
)


def _texts(table):
    return [[cell.text for cell in row] for row in table.rows]


def test_csv_reads_bom_utf8_and_names_blank_and_repeated_headers():
    data = "﻿Email,,Phone,Phone\n a@x.com ,x,1,2\n,,,\nb@x.com\n".encode()
    table = read_csv(data)
    assert table.headers == ["Email", "Column B", "Phone", "Phone (2)"]
    # The blank row is dropped and the short one padded.
    assert _texts(table) == [["a@x.com", "x", "1", "2"], ["b@x.com", "", "", ""]]
    # A renamed repeat skips a name another column already has.
    assert read_csv(b"Name,Name (2),Name\n1,2,3\n").headers == ["Name", "Name (2)", "Name (3)"]


def test_csv_falls_back_to_windows_encoding():
    table = read_csv("Name\nJosé\n".encode("cp1252"))
    assert _texts(table) == [["José"]]


def test_trailing_blank_columns_are_dropped():
    table = read_csv(b"Email,Name,,\na@x.com,Ann,,\n")
    assert table.headers == ["Email", "Name"]


@pytest.mark.parametrize(("index", "letter"), [(0, "A"), (25, "Z"), (26, "AA"), (701, "ZZ")])
def test_column_letter(index, letter):
    assert column_letter(index) == letter


def test_limits(monkeypatch):
    monkeypatch.setattr(import_sources, "MAX_ROWS", 2)
    monkeypatch.setattr(import_sources, "MAX_COLUMNS", 2)
    with pytest.raises(ImportSourceError, match="rows"):
        read_csv(b"A\n1\n2\n3\n")
    with pytest.raises(ImportSourceError, match="columns"):
        read_csv(b"A,B,C\n1,2,3\n")
    with pytest.raises(ImportSourceError, match="no rows"):
        read_csv(b"\n,,\n")


def _workbook(**sheets) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for title, rows in sheets.items():
        sheet = workbook.create_sheet(title)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_xlsx_reads_values_and_keeps_dates():
    stamp = datetime(2026, 11, 13, 14, 2, 33)
    data = _workbook(
        Responses=[["Timestamp", "Age", "Share?"], [stamp, 17.0, True]],
        Other=[["Ignored"]],
    )
    assert xlsx_sheet_names(data) == ["Responses", "Other"]
    row = read_xlsx(data).rows[0]
    assert [cell.text for cell in row] == ["2026-11-13 14:02:33", "17", "TRUE"]
    assert row[0].when == stamp
    assert read_xlsx(data, "Other").headers == ["Ignored"]
    with pytest.raises(ImportSourceError, match="no sheet"):
        read_xlsx(data, "Missing")


def _rewrite(data: bytes, edit: Callable[[str, bytes], bytes]) -> bytes:
    """Rewrites each part of a workbook through `edit`, compressed as Excel saves them."""
    source = zipfile.ZipFile(io.BytesIO(data))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            target.writestr(info.filename, edit(info.filename, source.read(info.filename)))
    return buffer.getvalue()


def test_xlsx_with_a_huge_dimension_reads_within_limits():
    def huge_dimension(name: str, content: bytes) -> bytes:
        if not name.startswith("xl/worksheets/"):
            return content
        return re.sub(rb'<dimension ref="[^"]*" ?/>', b'<dimension ref="A1:XFD1048576"/>', content)

    data = _rewrite(_workbook(Responses=[["Email"], ["a@x.com"]]), huge_dimension)
    table = read_xlsx(data)
    assert table.headers == ["Email"]
    assert _texts(table) == [["a@x.com"]]


def test_xlsx_stops_scanning_a_far_row():
    workbook = Workbook()
    workbook.active["A1"] = "Email"
    workbook.active["A1048576"] = "a@x.com"
    buffer = io.BytesIO()
    workbook.save(buffer)
    with pytest.raises(ImportSourceError, match="counting blank ones"):
        read_xlsx(buffer.getvalue())


def _with_shared_strings(data: bytes, size: int) -> bytes:
    # openpyxl saves cells as inline strings, so add the shared strings part and register it.
    buffer = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as source,
        zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for info in source.infolist():
            content = source.read(info.filename)
            if info.filename == "[Content_Types].xml":
                content = content.replace(
                    b"</Types>",
                    b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/'
                    b'vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
                )
            target.writestr(info.filename, content)
        target.writestr(
            "xl/sharedStrings.xml",
            b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            + b"<si><t>a</t></si>" * (size // 17)
            + b"</sst>",
        )
    return buffer.getvalue()


def _with_a_wide_row(data: bytes, size: int) -> bytes:
    cells = b'<c t="inlineStr"><is><t>x</t></is></c>' * (size // 38)
    return _rewrite(
        data,
        lambda name, content: (
            content.replace(b"</row>", cells + b"</row>", 1)
            if name.startswith("xl/worksheets/")
            else content
        ),
    )


@pytest.mark.parametrize("inflate", [_with_shared_strings, _with_a_wide_row])
def test_xlsx_too_large_once_unzipped_is_refused_before_it_is_read(monkeypatch, inflate):
    monkeypatch.setattr(import_sources, "MAX_UNZIPPED_BYTES", 1024 * 1024)
    data = inflate(_workbook(Responses=[["Email"], ["a@x.com"]]), 2 * 1024 * 1024)
    assert len(data) < 100 * 1024
    for read in (read_xlsx, xlsx_sheet_names):
        with pytest.raises(ImportSourceError, match="once unzipped"):
            read(data)


def test_upload_dispatch_and_rejections(monkeypatch):
    assert read_upload("people.CSV", b"Email\na@x.com\n").headers == ["Email"]
    with pytest.raises(ImportSourceError, match="readable"):
        read_upload("people.xlsx", b"not a zip")
    with pytest.raises(ImportSourceError, match=".csv or .xlsx"):
        read_upload("people.numbers", b"")
    monkeypatch.setattr(import_sources, "MAX_UPLOAD_BYTES", 3)
    with pytest.raises(ImportSourceError, match="4 MB"):
        read_upload("people.csv", b"Email\n")
