"""Top-level orchestration SDK for tabheal: Healer, heal(), and replay()."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from tabheal.detect import HeaderDetection, _header_cells, detect_header, is_footer_row
from tabheal.ingest import RawRow, RawTable, ingest_file
from tabheal.mapper import MappingResult, map_columns
from tabheal.models import (
    CellError,
    ColumnMapping,
    ColumnSpec,
    HealReport,
    HealResult,
    HealSpec,
    QuarantinedRow,
    TargetSchema,
)
from tabheal.repair import coerce_value
from tabheal.schema import normalize_schema

DateOrder = Literal["auto", "mdy", "dmy", "ymd"]
_VALID_DATE_ORDERS: frozenset[str] = frozenset({"auto", "mdy", "dmy", "ymd"})


def _validate_date_order(date_order: str) -> DateOrder:
    """Validate and return a normalized date_order literal."""
    if date_order not in _VALID_DATE_ORDERS:
        raise ValueError(
            f"Unsupported date_order {date_order!r}; expected one of: auto, mdy, dmy, ymd"
        )
    return date_order  # type: ignore[return-value]


def _is_blank_cells(cells: Sequence[str]) -> bool:
    """Return True if all string cells in a raw row are empty or whitespace."""
    return all(cell.strip() == "" for cell in cells)


def _is_blank_mapping(row: Mapping[str, Any]) -> bool:
    """Return True if a mapping row has no keys or only None/whitespace-only string values."""
    if not row:
        return True
    for val in row.values():
        if val is None:
            continue
        if isinstance(val, str) and val.strip() == "":
            continue
        return False
    return True


def _resolve_header_from_spec(table: RawTable, spec: HealSpec) -> HeaderDetection:
    """Locate header row, preamble lines, and footer lines using a saved HealSpec."""
    if not table.rows:
        raise ValueError("Cannot heal empty table")

    header_idx: int | None = None
    if 0 <= spec.header_row_index < len(table.rows):
        candidate = table.rows[spec.header_row_index]
        if candidate.source_line == spec.header_source_line or not any(
            row.source_line == spec.header_source_line for row in table.rows
        ):
            header_idx = spec.header_row_index

    if header_idx is None:
        for idx, row in enumerate(table.rows):
            if row.source_line == spec.header_source_line:
                header_idx = idx
                break

    if header_idx is None:
        raise ValueError(
            f"Header row index {spec.header_row_index} (line {spec.header_source_line}) "
            f"is out of range for table with {len(table.rows)} rows"
        )

    header_row = table.rows[header_idx]
    headers = _header_cells(table, header_idx, spec.header_rows)
    header_non_empty = sum(1 for c in headers if c.strip() != "")
    expected_width = max(1, header_non_empty)

    preamble_lines = [row.source_line for row in table.rows[: header_idx + 1 - spec.header_rows]]
    footer_lines: list[int] = []
    for idx in range(len(table.rows) - 1, header_idx, -1):
        row = table.rows[idx]
        if _is_blank_cells(row.cells):
            continue
        if is_footer_row(row.cells, expected_width):
            footer_lines.append(row.source_line)
        else:
            break
    footer_lines.sort()

    return HeaderDetection(
        header_row_index=header_idx,
        header_source_line=header_row.source_line,
        headers=headers,
        preamble_lines=preamble_lines,
        footer_lines=footer_lines,
        confidence=1.0,
    )


def _build_raw_row_dict(headers: Sequence[str], cells: Sequence[str]) -> dict[str, Any]:
    """Build a JSON-friendly raw row dictionary from header names and raw cell strings."""
    raw: dict[str, Any] = {}
    for idx, header in enumerate(headers):
        val = cells[idx] if idx < len(cells) else ""
        key = header if header and header not in raw else f"{header or 'col'}_{idx}"
        raw[key] = val
    for extra_idx in range(len(headers), len(cells)):
        raw[f"col_{extra_idx}"] = cells[extra_idx]
    return raw


def _apply_custom_null_tokens(
    raw_value: Any,
    col_spec: ColumnSpec,
    custom_null_tokens: frozenset[str] | None,
) -> Any:
    """Convert spec-configured custom null tokens to None before coercion."""
    if custom_null_tokens is None or not isinstance(raw_value, str):
        return raw_value
    preserve_ws = (
        col_spec.type.value == "str"
        and not col_spec.strip
        and raw_value != ""
        and raw_value.strip() == ""
    )
    if not preserve_ws and raw_value.strip().lower() in custom_null_tokens:
        return None
    return raw_value


def _evaluate_rows(
    *,
    schema: TargetSchema,
    mapping_result: MappingResult,
    row_items: Sequence[tuple[int, dict[str, Any], Sequence[Any] | None]],
    date_order: DateOrder,
    custom_null_tokens: frozenset[str] | None,
) -> tuple[list[dict[str, Any]], list[QuarantinedRow], dict[str, int]]:
    """Coerce mapped cells for every data row and separate clean vs quarantined rows."""
    mapping_by_target: dict[str, ColumnMapping] = {
        m.target_column: m for m in mapping_result.mappings
    }
    missing_set = set(mapping_result.missing_required_columns)

    clean_rows: list[dict[str, Any]] = []
    quarantined_rows: list[QuarantinedRow] = []
    error_counts: Counter[str] = Counter()

    for source_line, raw_dict, positional_cells in row_items:
        coerced_row: dict[str, Any] = {}
        row_errors: list[CellError] = []

        for col_spec in schema.columns:
            mapping = mapping_by_target.get(col_spec.name)
            if mapping is None:
                if col_spec.name in missing_set:
                    row_errors.append(
                        CellError(
                            column=col_spec.name,
                            source_column="",
                            raw_value=None,
                            expected_type=col_spec.type,
                            reason=f"Missing required column {col_spec.name!r} in source headers",
                            code="missing_column",
                        )
                    )
                else:
                    coerced_row[col_spec.name] = col_spec.default
                continue

            if positional_cells is not None:
                raw_val: Any = (
                    positional_cells[mapping.source_index]
                    if 0 <= mapping.source_index < len(positional_cells)
                    else ""
                )
            else:
                raw_val = raw_dict.get(mapping.source_header)

            prepared_val = _apply_custom_null_tokens(raw_val, col_spec, custom_null_tokens)
            coerced_val, cell_error = coerce_value(
                prepared_val,
                col_spec,
                source_line=source_line,
                source_column=mapping.source_header,
                date_order=date_order,
            )
            if cell_error is not None:
                row_errors.append(cell_error)
            else:
                coerced_row[col_spec.name] = coerced_val

        if row_errors:
            for err in row_errors:
                error_counts[err.column] += 1
            quarantined_rows.append(
                QuarantinedRow(
                    source_line=source_line,
                    raw_row=raw_dict,
                    errors=tuple(row_errors),
                )
            )
        else:
            clean_rows.append(coerced_row)

    return clean_rows, quarantined_rows, dict(error_counts)


class Healer:
    """Configurable orchestrator for tabular sanitization, schema healing, and replay."""

    def __init__(
        self,
        schema: TargetSchema | Mapping[str, Any] | type[Any] | None = None,
        *,
        fuzzy_threshold: float = 0.78,
        date_order: DateOrder = "auto",
        drop_empty_rows: bool = True,
    ) -> None:
        self.schema = normalize_schema(schema) if schema is not None else None
        if not 0.0 <= fuzzy_threshold <= 1.0:
            raise ValueError(
                f"fuzzy_threshold must be between 0.0 and 1.0, got {fuzzy_threshold!r}"
            )
        self.fuzzy_threshold = fuzzy_threshold
        self.date_order: DateOrder = _validate_date_order(date_order)
        self.drop_empty_rows = drop_empty_rows

    def heal(
        self,
        source: str | Path | RawTable | Sequence[Mapping[str, Any]],
        schema: TargetSchema | Mapping[str, Any] | type[Any] | None = None,
        *,
        spec: HealSpec | None = None,
        encoding: str | None = None,
        delimiter: str | None = None,
        sheet: str | int | None = None,
        header_rows: int = 1,
        fuzzy_threshold: float | None = None,
        date_order: DateOrder | None = None,
        drop_empty_rows: bool | None = None,
    ) -> HealResult:
        """Heal a dirty tabular source against a target schema and return a HealResult."""
        resolved_schema: TargetSchema | None = None
        if schema is not None:
            resolved_schema = normalize_schema(schema)
        elif self.schema is not None:
            resolved_schema = self.schema
        elif spec is not None and spec.schema is not None:
            resolved_schema = spec.schema

        if resolved_schema is None:
            raise ValueError("A target schema must be provided to heal()")

        used_fuzzy = self.fuzzy_threshold if fuzzy_threshold is None else fuzzy_threshold
        used_date_order = _validate_date_order(
            self.date_order if date_order is None else date_order
        )
        used_drop_empty = self.drop_empty_rows if drop_empty_rows is None else drop_empty_rows
        custom_nulls = (
            frozenset(t.strip().lower() for t in spec.null_tokens) if spec is not None else None
        )

        if isinstance(source, (str, Path)):
            table = ingest_file(source, encoding=encoding, delimiter=delimiter, sheet=sheet)
            return self._heal_table(
                table=table,
                header_rows=header_rows,
                schema=resolved_schema,
                spec=spec,
                fuzzy_threshold=used_fuzzy,
                date_order=used_date_order,
                drop_empty_rows=used_drop_empty,
                custom_null_tokens=custom_nulls,
            )

        if isinstance(source, RawTable):
            return self._heal_table(
                table=source,
                header_rows=header_rows,
                schema=resolved_schema,
                spec=spec,
                fuzzy_threshold=used_fuzzy,
                date_order=used_date_order,
                drop_empty_rows=used_drop_empty,
                custom_null_tokens=custom_nulls,
            )

        if isinstance(source, Sequence) and not isinstance(source, (bytes, bytearray)):
            return self._heal_mappings(
                rows=source,
                schema=resolved_schema,
                spec=spec,
                fuzzy_threshold=used_fuzzy,
                date_order=used_date_order,
                drop_empty_rows=used_drop_empty,
                custom_null_tokens=custom_nulls,
            )

        raise TypeError(
            f"Unsupported source type {type(source).__name__!r}; "
            "expected str, Path, RawTable, or Sequence[Mapping[str, Any]]"
        )

    def replay(
        self,
        source: str | Path | RawTable | Sequence[Mapping[str, Any]],
        spec: HealSpec | str | Path,
        *,
        schema: TargetSchema | Mapping[str, Any] | type[Any] | None = None,
    ) -> HealResult:
        """Deterministically replay a saved HealSpec (.heal.json) against a new input source."""
        loaded_spec = HealSpec.load(spec) if isinstance(spec, (str, Path)) else spec
        resolved_schema = schema if schema is not None else (loaded_spec.schema or self.schema)
        if resolved_schema is None:
            raise ValueError(
                "Cannot replay HealSpec without a schema: provide 'schema' or use a "
                "HealSpec containing an embedded schema"
            )

        replay_encoding = (
            loaded_spec.encoding
            if loaded_spec.encoding not in ("xlsx", "python", "")
            else None
        )
        replay_date_order = _validate_date_order(loaded_spec.date_order)

        return self.heal(
            source,
            schema=resolved_schema,
            spec=loaded_spec,
            encoding=replay_encoding,
            delimiter=loaded_spec.delimiter,
            sheet=loaded_spec.sheet_name,
            date_order=replay_date_order,
            drop_empty_rows=loaded_spec.drop_empty_rows,
        )

    def _heal_table(
        self,
        *,
        table: RawTable,
        header_rows: int,
        schema: TargetSchema,
        spec: HealSpec | None,
        fuzzy_threshold: float,
        date_order: DateOrder,
        drop_empty_rows: bool,
        custom_null_tokens: frozenset[str] | None,
    ) -> HealResult:
        """Heal an ingested RawTable."""
        detection = (
            _resolve_header_from_spec(table, spec)
            if spec is not None
            else detect_header(table, schema, header_rows=header_rows)
        )

        mapping_result = map_columns(
            detection.headers,
            schema,
            fuzzy_threshold=fuzzy_threshold,
            preset_mappings=spec.mappings if spec is not None else None,
        )

        footer_set = set(detection.footer_lines)
        skipped_empty_lines: list[int] = []
        row_items: list[tuple[int, dict[str, Any], Sequence[Any] | None]] = []

        data_rows: list[RawRow] = table.rows[detection.header_row_index + 1 :]
        for row in data_rows:
            if row.source_line in footer_set:
                continue
            if drop_empty_rows and _is_blank_cells(row.cells):
                skipped_empty_lines.append(row.source_line)
                continue
            raw_dict = _build_raw_row_dict(detection.headers, row.cells)
            row_items.append((row.source_line, raw_dict, row.cells))

        clean_rows, quarantined_rows, error_counts = _evaluate_rows(
            schema=schema,
            mapping_result=mapping_result,
            row_items=row_items,
            date_order=date_order,
            custom_null_tokens=custom_null_tokens,
        )

        out_spec = HealSpec(
            encoding=table.encoding,
            delimiter=table.delimiter,
            sheet_name=table.sheet_name,
            header_row_index=detection.header_row_index,
            header_source_line=detection.header_source_line,
            header_rows=spec.header_rows if spec is not None else header_rows,
            source_headers=tuple(detection.headers),
            mappings=tuple(mapping_result.mappings),
            date_order=date_order,
            drop_empty_rows=drop_empty_rows,
            null_tokens=spec.null_tokens if spec is not None else HealSpec().null_tokens,
            schema=schema,
        )

        report = HealReport(
            total_rows_read=len(table.rows),
            data_rows_evaluated=len(clean_rows) + len(quarantined_rows),
            clean_count=len(clean_rows),
            quarantined_count=len(quarantined_rows),
            skipped_preamble_lines=tuple(detection.preamble_lines),
            skipped_footer_lines=tuple(detection.footer_lines),
            skipped_empty_lines=tuple(skipped_empty_lines),
            unmapped_source_headers=tuple(mapping_result.unmapped_source_headers),
            missing_required_columns=tuple(mapping_result.missing_required_columns),
            error_counts_by_column=error_counts,
        )

        return HealResult(
            clean_rows=clean_rows,
            quarantined_rows=quarantined_rows,
            spec=out_spec,
            report=report,
        )

    def _heal_mappings(
        self,
        *,
        rows: Sequence[Mapping[str, Any]],
        schema: TargetSchema,
        spec: HealSpec | None,
        fuzzy_threshold: float,
        date_order: DateOrder,
        drop_empty_rows: bool,
        custom_null_tokens: frozenset[str] | None,
    ) -> HealResult:
        """Heal an in-memory sequence of dictionary/mapping rows."""
        ordered_headers: dict[str, None] = {}
        normalized_rows: list[dict[str, Any]] = []

        for item in rows:
            if not isinstance(item, Mapping):
                raise TypeError(
                    f"Expected Mapping elements in source sequence, got {type(item).__name__!r}"
                )
            row_dict = {str(k): v for k, v in item.items()}
            for key in row_dict:
                ordered_headers.setdefault(key, None)
            normalized_rows.append(row_dict)

        source_headers = list(ordered_headers.keys())
        if not source_headers and spec is not None and spec.source_headers:
            source_headers = list(spec.source_headers)

        mapping_result = map_columns(
            source_headers,
            schema,
            fuzzy_threshold=fuzzy_threshold,
            preset_mappings=spec.mappings if spec is not None else None,
        )

        skipped_empty_lines: list[int] = []
        row_items: list[tuple[int, dict[str, Any], Sequence[Any] | None]] = []

        for idx, row_dict in enumerate(normalized_rows, start=1):
            if drop_empty_rows and _is_blank_mapping(row_dict):
                skipped_empty_lines.append(idx)
                continue
            row_items.append((idx, row_dict, None))

        clean_rows, quarantined_rows, error_counts = _evaluate_rows(
            schema=schema,
            mapping_result=mapping_result,
            row_items=row_items,
            date_order=date_order,
            custom_null_tokens=custom_null_tokens,
        )

        out_spec = HealSpec(
            encoding="python",
            delimiter=None,
            sheet_name=None,
            header_row_index=0,
            header_source_line=1,
            source_headers=tuple(source_headers),
            mappings=tuple(mapping_result.mappings),
            date_order=date_order,
            drop_empty_rows=drop_empty_rows,
            null_tokens=spec.null_tokens if spec is not None else HealSpec().null_tokens,
            schema=schema,
        )

        report = HealReport(
            total_rows_read=len(normalized_rows),
            data_rows_evaluated=len(clean_rows) + len(quarantined_rows),
            clean_count=len(clean_rows),
            quarantined_count=len(quarantined_rows),
            skipped_preamble_lines=(),
            skipped_footer_lines=(),
            skipped_empty_lines=tuple(skipped_empty_lines),
            unmapped_source_headers=tuple(mapping_result.unmapped_source_headers),
            missing_required_columns=tuple(mapping_result.missing_required_columns),
            error_counts_by_column=error_counts,
        )

        return HealResult(
            clean_rows=clean_rows,
            quarantined_rows=quarantined_rows,
            spec=out_spec,
            report=report,
        )


def heal(
    source: str | Path | RawTable | Sequence[Mapping[str, Any]],
    schema: TargetSchema | Mapping[str, Any] | type[Any],
    *,
    spec: HealSpec | None = None,
    encoding: str | None = None,
    delimiter: str | None = None,
    sheet: str | int | None = None,
    header_rows: int = 1,
    fuzzy_threshold: float = 0.78,
    date_order: DateOrder = "auto",
    drop_empty_rows: bool = True,
) -> HealResult:
    """Heal a dirty tabular source against a target schema and return a HealResult."""
    healer = Healer(
        schema=schema,
        fuzzy_threshold=fuzzy_threshold,
        date_order=date_order,
        drop_empty_rows=drop_empty_rows,
    )
    return healer.heal(
        source,
        spec=spec,
        encoding=encoding,
        delimiter=delimiter,
        sheet=sheet,
        header_rows=header_rows,
    )


def replay(
    source: str | Path | RawTable | Sequence[Mapping[str, Any]],
    spec: HealSpec | str | Path,
    *,
    schema: TargetSchema | Mapping[str, Any] | type[Any] | None = None,
) -> HealResult:
    """Deterministically replay a saved HealSpec (.heal.json) against a new input source."""
    return Healer().replay(source, spec, schema=schema)
