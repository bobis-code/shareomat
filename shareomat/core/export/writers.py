# -*- coding: utf-8 -*-
"""
File: shareomat/core/export/writers.py

Purpose:
    Write export rows as a stream: "CSV technisch" (UTF-8, comma, decimal
    point, ISO 8601) or a real Excel file (.xlsx), without any dependence on
    the country settings of the computer (E16, ADR-0029).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Formula protection: names, labels and file names come from outside. A
    text starting with = + - @ (or tab / carriage return, also after
    spaces) gets a leading apostrophe; in Excel files text is also always
    written as a text cell, so metering point ids keep every digit. Numbers
    are written from Decimal/int only and keep their sign.
"""

from __future__ import annotations

import csv
import io
import re
import tempfile
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import BinaryIO, Iterable

FORMAT_CSV = "csv"
FORMAT_XLSX = "xlsx"
EXCEL_MAX_ROWS = 1_048_576          # rows of one sheet, including the header

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n")


class ExportError(Exception):
    """The export is refused; the message is shown to the user."""


@dataclass(frozen=True)
class Column:
    key: str        # header of the technical CSV
    label: str      # header of the Excel file


# ── Private helpers ──────────────────────────────────────────────────────────


def _decimal_text(value: Decimal) -> str:
    if not value.is_finite():
        raise ExportError("Ein Wert ist keine gültige Zahl; kein Export.")
    return format(value, "f")


def _csv_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    return safe_text(str(value))


def _write_csv(target: BinaryIO, columns: list[Column], rows: Iterable[tuple]) -> int:
    count = 0
    text = io.TextIOWrapper(target, encoding="utf-8", newline="", write_through=False)
    try:
        writer = csv.writer(text, lineterminator="\r\n")
        writer.writerow([c.key for c in columns])
        for row in rows:
            writer.writerow([_csv_cell(v) for v in row])
            count += 1
        text.flush()
    finally:
        text.detach()          # the caller owns the target stream
    return count


def _write_xlsx(target: BinaryIO, columns: list[Column], rows: Iterable[tuple], title: str) -> int:
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    book = Workbook(write_only=True)
    sheet = book.create_sheet(title[:31])

    def text_cell(value: str):
        cell = WriteOnlyCell(sheet, value=value)
        cell.data_type = "s"          # never a formula, never a number
        return cell

    def excel_cell(value):
        if value is None:
            return None
        if isinstance(value, Decimal):
            _decimal_text(value)
            return value
        if isinstance(value, bool):
            return text_cell("ja" if value else "nein")
        if isinstance(value, (int, date)):
            return value
        return text_cell(safe_text(str(value)))

    try:
        sheet.append([text_cell(c.label) for c in columns])
        count = 0
        for row in rows:
            count += 1
            if count >= EXCEL_MAX_ROWS:
                raise ExportError("Zu viele Zeilen für eine Excel-Datei (höchstens 1'048'575). Bitte «CSV technisch» "
                                  "wählen oder Zeitraum bzw. Messpunkte einschränken.")
            sheet.append([excel_cell(v) for v in row])
        with tempfile.TemporaryFile() as temp:
            book.save(temp)
            temp.seek(0)
            while chunk := temp.read(1024 * 1024):
                target.write(chunk)
    finally:
        # openpyxl streams the sheet into a temporary file of its own; gone also after an error.
        _drop_sheet_file(sheet)
    return count


def _drop_sheet_file(sheet) -> None:
    writer = getattr(sheet, "_writer", None)
    if writer is None:
        return
    for part in (getattr(sheet, "_rows", None), writer):     # the row generator first: it writes into the writer
        try:
            if part is not None:
                part.close()
        except Exception:       # already closed by save(), or the sheet was never started
            pass
    try:
        Path(writer.out).unlink(missing_ok=True)
    except (OSError, TypeError):
        pass


# ── Public functions ─────────────────────────────────────────────────────────


def safe_text(value: str) -> str:
    """Text for a table cell: no control characters, never the start of a formula."""
    text = value
    if text.lstrip(" ").startswith(_FORMULA_START):
        text = "'" + text
    return _CONTROL.sub("", text)


def write_table(target: BinaryIO, fmt: str, columns: list[Column], rows: Iterable[tuple], title: str) -> int:
    """Write the rows into the binary stream; returns how many. Raises ExportError."""
    if fmt == FORMAT_CSV:
        return _write_csv(target, columns, rows)
    if fmt == FORMAT_XLSX:
        return _write_xlsx(target, columns, rows, title)
    raise ExportError("Unbekanntes Format.")
