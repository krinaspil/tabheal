"""Tabular data ingestion for CSV/TSV/delimited text and .xlsx/.xlsm workbooks."""

from __future__ import annotations

import csv
import datetime as dt
import io
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

import openpyxl

_EXCEL_SUFFIXES = frozenset({".xlsx", ".xlsm", ".xltx", ".xltm"})
_DEFAULT_DELIMITERS: tuple[str, ...] = (",", "\t", ";", "|")


@dataclass(frozen=True, slots=True)
class RawRow:
    """A single raw ingested row with its exact 1-based source line or row number."""

    source_line: int
    cells: list[str]


@dataclass(frozen=True, slots=True)
class RawTable:
    """Uniform raw representation of an ingested delimited text or Excel worksheet."""

    rows: list[RawRow]
    encoding: str
    delimiter: str | None
    sheet_name: str | None
    source_path: str | None


def detect_encoding(raw_bytes: bytes) -> str:
    """Detect text encoding (UTF-8 BOM, UTF-16 BOM, strict UTF-8, CP1252/Latin-1 fallback)."""
    if not raw_bytes:
        return "utf-8"

    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"

    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"

    try:
        raw_bytes.decode("utf-8", errors="strict")
        return "utf-8"
    except UnicodeDecodeError:
        pass

    try:
        raw_bytes.decode("cp1252", errors="strict")
        return "cp1252"
    except UnicodeDecodeError:
        return "latin-1"


def _parse_sample_widths(lines: list[str], delimiter: str) -> list[int]:
    """Parse sample lines with csv.reader and return column counts per non-empty row."""
    chunk = "\n".join(lines)
    reader = csv.reader(io.StringIO(chunk, newline=""), delimiter=delimiter)
    widths = [len(row) for row in reader if row]

    # Guard against an unclosed quote in a dirty sample collapsing multiple lines into one row.
    if len(lines) > 1 and len(widths) <= 1:
        fallback_widths: list[int] = []
        for line in lines:
            parsed = next(csv.reader([line], delimiter=delimiter), [])
            if parsed:
                fallback_widths.append(len(parsed))
        return fallback_widths

    return widths


def detect_delimiter(
    sample_text: str,
    candidates: tuple[str, ...] = _DEFAULT_DELIMITERS,
) -> str:
    """Detect most consistent delimiter across non-empty sample lines."""
    if not candidates:
        raise ValueError("Delimiter candidates must not be empty")

    sample_lines = [line for line in sample_text.splitlines() if line.strip() != ""][:50]
    if not sample_lines:
        return candidates[0]

    best_idx = 0
    best_score = -1.0

    for idx, delim in enumerate(candidates):
        widths = _parse_sample_widths(sample_lines, delim)
        multi_widths = [w for w in widths if w > 1]
        if not multi_widths:
            continue

        counts = Counter(multi_widths)
        mode_w, _ = max(counts.items(), key=lambda item: (item[1], item[0]))
        mode_count = widths.count(mode_w)

        total = len(widths)
        consistency_all = mode_count / total
        consistency_multi = mode_count / len(multi_widths)
        score = (
            consistency_all * 2.0
            + consistency_multi
            + 0.05 * min(mode_w, 50)
            - 0.5 * (1.0 - consistency_multi)
        )

        if score > best_score:
            best_score = score
            best_idx = idx

    return candidates[best_idx]


def ingest_text(
    text: str,
    *,
    delimiter: str | None = None,
    source_name: str | None = None,
) -> RawTable:
    """Load delimited text from memory into a RawTable preserving 1-based source line numbers."""
    used_delimiter = delimiter if delimiter is not None else detect_delimiter(text)
    rows: list[RawRow] = []

    if text:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=used_delimiter)
        while True:
            start_line = reader.line_num + 1
            try:
                raw_cells = next(reader)
            except StopIteration:
                break
            rows.append(RawRow(source_line=start_line, cells=list(raw_cells)))

    return RawTable(
        rows=rows,
        encoding="utf-8",
        delimiter=used_delimiter,
        sheet_name=None,
        source_path=source_name,
    )


def _stringify_cell(value: Any) -> str:
    """Convert an Excel cell value to a raw string representation."""
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        if value.time() == dt.time(0, 0):
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, dt.time):
        return value.isoformat()
    return str(value)


def _select_worksheet(wb: openpyxl.Workbook, sheet: str | int | None) -> Any:
    """Resolve worksheet by name, 0-based index, or active sheet."""
    if sheet is None:
        if wb.active is not None:
            return wb.active
        if wb.worksheets:
            return wb.worksheets[0]
        raise ValueError("Workbook contains no worksheets")

    if isinstance(sheet, bool):
        raise TypeError("Sheet selector must be str, int, or None, not bool")

    if isinstance(sheet, int):
        if not 0 <= sheet < len(wb.worksheets):
            raise ValueError(
                f"Worksheet index {sheet} out of range (0..{len(wb.worksheets) - 1})"
            )
        return wb.worksheets[sheet]

    if isinstance(sheet, str):
        if sheet not in wb.sheetnames:
            raise ValueError(
                f"Worksheet {sheet!r} not found; available sheets: {wb.sheetnames}"
            )
        return wb[sheet]

    raise TypeError(f"Unsupported sheet selector type: {type(sheet).__name__}")


def _ingest_excel(
    source: Path | BinaryIO,
    *,
    sheet: str | int | None = None,
    source_name: str | None = None,
) -> RawTable:
    """Load an .xlsx/.xlsm worksheet into a RawTable, propagating merged cell values."""
    wb = openpyxl.load_workbook(filename=source, read_only=False, data_only=True)
    try:
        ws = _select_worksheet(wb, sheet)
        sheet_title = ws.title

        merged_values: dict[tuple[int, int], Any] = {}
        for merged_range in ws.merged_cells.ranges:
            top_left = ws.cell(row=merged_range.min_row, column=merged_range.min_col).value
            for r_idx in range(merged_range.min_row, merged_range.max_row + 1):
                for c_idx in range(merged_range.min_col, merged_range.max_col + 1):
                    merged_values[(r_idx, c_idx)] = top_left

        rows: list[RawRow] = []
        last_non_empty_idx = -1

        for r_idx, raw_cells in enumerate(
            ws.iter_rows(
                min_row=1,
                max_row=ws.max_row,
                min_col=1,
                max_col=ws.max_column,
                values_only=True,
            ),
            start=1,
        ):
            cells = [
                _stringify_cell(merged_values.get((r_idx, c_idx), val))
                for c_idx, val in enumerate(raw_cells, start=1)
            ]
            while cells and cells[-1] == "":
                cells.pop()

            rows.append(RawRow(source_line=r_idx, cells=cells))
            if any(c.strip() != "" for c in cells):
                last_non_empty_idx = len(rows) - 1

        rows = [] if last_non_empty_idx < 0 else rows[: last_non_empty_idx + 1]

        resolved_source = (
            source_name
            if source_name is not None
            else (str(source) if isinstance(source, Path) else None)
        )
        return RawTable(
            rows=rows,
            encoding="xlsx",
            delimiter=None,
            sheet_name=sheet_title,
            source_path=resolved_source,
        )
    finally:
        wb.close()


def ingest_file(
    path: str | Path,
    *,
    encoding: str | None = None,
    delimiter: str | None = None,
    sheet: str | int | None = None,
) -> RawTable:
    """Load a CSV/TSV/delimited file or .xlsx/.xlsm workbook into a RawTable."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Input file not found: {file_path}")

    if file_path.suffix.lower() in _EXCEL_SUFFIXES:
        return _ingest_excel(file_path, sheet=sheet)

    raw_bytes = file_path.read_bytes()
    used_encoding = encoding if encoding is not None else detect_encoding(raw_bytes)
    text = raw_bytes.decode(used_encoding)
    table = ingest_text(text, delimiter=delimiter, source_name=str(file_path))
    return RawTable(
        rows=table.rows,
        encoding=used_encoding,
        delimiter=table.delimiter,
        sheet_name=None,
        source_path=str(file_path),
    )
