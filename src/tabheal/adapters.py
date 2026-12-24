"""Adapters for raw bytes payloads and optional DataFrame libraries (pandas, polars)."""

from __future__ import annotations

import io
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from tabheal.healer import heal
from tabheal.ingest import (
    _EXCEL_SUFFIXES,
    RawTable,
    _ingest_excel,
    detect_encoding,
    ingest_text,
)
from tabheal.models import HealResult, HealSpec, TargetSchema

_ZIP_SIGNATURES: tuple[bytes, ...] = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def _is_excel_bytes(raw_bytes: bytes, filename: str | None) -> bool:
    """Determine whether raw bytes represent an Excel workbook (.xlsx/.xlsm)."""
    if filename is not None:
        suffix = Path(filename).suffix.lower()
        if suffix in _EXCEL_SUFFIXES:
            return True
        if suffix != "":
            return False
    return raw_bytes.startswith(_ZIP_SIGNATURES)


def _import_pandas() -> Any:
    """Lazily import pandas or raise an actionable ImportError."""
    try:
        import pandas as pd
    except ImportError as exc:
        raise ImportError("Install pandas extra: pip install 'tabheal[pandas]'") from exc
    return pd


def _import_polars() -> Any:
    """Lazily import polars or raise an actionable ImportError."""
    try:
        import polars as pl
    except ImportError as exc:
        raise ImportError("Install polars extra: pip install 'tabheal[polars]'") from exc
    return pl


def _quarantine_records(result: HealResult) -> list[dict[str, Any]]:
    """Convert quarantined rows into flat dictionaries with __source_line and __errors."""
    records: list[dict[str, Any]] = []
    for qrow in result.quarantined_rows:
        raw_fields = {
            k: v for k, v in qrow.raw_row.items() if k not in ("__source_line", "__errors")
        }
        records.append(
            {
                "__source_line": qrow.source_line,
                "__errors": [err.to_dict() for err in qrow.errors],
                **raw_fields,
            }
        )
    return records


def heal_bytes(
    data: bytes,
    schema: TargetSchema | Mapping[str, Any] | type[Any],
    *,
    filename: str | None = None,
    encoding: str | None = None,
    delimiter: str | None = None,
    sheet: str | int | None = None,
    header_rows: int = 1,
    spec: HealSpec | None = None,
    fuzzy_threshold: float = 0.78,
    date_order: Literal["auto", "mdy", "dmy", "ymd"] = "auto",
    drop_empty_rows: bool = True,
) -> HealResult:
    """Heal raw CSV/TSV or .xlsx/.xlsm bytes payloads against a target schema.

    Designed for in-memory uploads (FastAPI ``UploadFile``, Flask, webhook bodies).
    """
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError(f"Expected bytes or bytearray, got {type(data).__name__!r}")
    raw_bytes = bytes(data)

    if _is_excel_bytes(raw_bytes, filename):
        table = _ingest_excel(io.BytesIO(raw_bytes), sheet=sheet, source_name=filename)
    else:
        used_encoding = encoding if encoding is not None else detect_encoding(raw_bytes)
        text = raw_bytes.decode(used_encoding)
        parsed = ingest_text(text, delimiter=delimiter, source_name=filename)
        table = RawTable(
            rows=parsed.rows,
            encoding=used_encoding,
            delimiter=parsed.delimiter,
            sheet_name=None,
            source_path=filename,
        )

    return heal(
        table,
        schema,
        spec=spec,
        header_rows=header_rows,
        fuzzy_threshold=fuzzy_threshold,
        date_order=date_order,
        drop_empty_rows=drop_empty_rows,
    )


def to_pandas(result: HealResult) -> Any:
    """Convert healed clean rows to a ``pandas.DataFrame``."""
    pd = _import_pandas()
    return pd.DataFrame(result.clean_rows)


def quarantine_to_pandas(result: HealResult) -> Any:
    """Convert quarantined rows to a ``pandas.DataFrame`` with diagnostics and raw fields."""
    pd = _import_pandas()
    return pd.DataFrame(_quarantine_records(result))


def to_polars(result: HealResult) -> Any:
    """Convert healed clean rows to a ``polars.DataFrame``."""
    pl = _import_polars()
    return pl.DataFrame(result.clean_rows)


def quarantine_to_polars(result: HealResult) -> Any:
    """Convert quarantined rows to a ``polars.DataFrame`` with diagnostics and raw fields."""
    pl = _import_polars()
    return pl.DataFrame(_quarantine_records(result))
