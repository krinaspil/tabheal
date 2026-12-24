"""Core data models and .heal.json specification serialization for tabheal."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class FieldType(str, Enum):
    """Supported target column types for coercion and validation."""

    STR = "str"
    INT = "int"
    FLOAT = "float"
    DECIMAL = "decimal"
    BOOL = "bool"
    DATE = "date"
    DATETIME = "datetime"

    @classmethod
    def coerce(cls, value: FieldType | str) -> FieldType:
        """Convert a string or FieldType into a FieldType enum member."""
        if isinstance(value, cls):
            return value
        normalized = str(value).strip().lower()
        aliases = {
            "string": cls.STR,
            "text": cls.STR,
            "integer": cls.INT,
            "number": cls.FLOAT,
            "numeric": cls.DECIMAL,
            "boolean": cls.BOOL,
        }
        if normalized in aliases:
            return aliases[normalized]
        try:
            return cls(normalized)
        except ValueError as exc:
            valid = ", ".join(m.value for m in cls)
            raise ValueError(f"Unsupported field type {value!r}; expected one of: {valid}") from exc


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    """Target column definition within a TargetSchema."""

    name: str
    type: FieldType = FieldType.STR
    required: bool = True
    nullable: bool = False
    default: Any = None
    aliases: tuple[str, ...] = ()
    strip: bool = True
    date_formats: tuple[str, ...] = ()
    min_value: float | None = None
    max_value: float | None = None
    allowed_values: tuple[Any, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize ColumnSpec to a JSON-compatible dictionary."""
        return {
            "name": self.name,
            "type": self.type.value,
            "required": self.required,
            "nullable": self.nullable,
            "default": self.default,
            "aliases": list(self.aliases),
            "strip": self.strip,
            "date_formats": list(self.date_formats),
            "min_value": self.min_value,
            "max_value": self.max_value,
            "allowed_values": (
                list(self.allowed_values) if self.allowed_values is not None else None
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ColumnSpec:
        """Deserialize a ColumnSpec from a dictionary."""
        allowed = data.get("allowed_values")
        return cls(
            name=str(data["name"]),
            type=FieldType.coerce(data.get("type", FieldType.STR)),
            required=bool(data.get("required", True)),
            nullable=bool(data.get("nullable", False)),
            default=data.get("default"),
            aliases=tuple(str(a) for a in data.get("aliases", ())),
            strip=bool(data.get("strip", True)),
            date_formats=tuple(str(f) for f in data.get("date_formats", ())),
            min_value=data.get("min_value"),
            max_value=data.get("max_value"),
            allowed_values=tuple(allowed) if allowed is not None else None,
        )


@dataclass(frozen=True, slots=True)
class TargetSchema:
    """Normalized target schema describing expected output columns."""

    columns: tuple[ColumnSpec, ...]
    name: str | None = None

    def __post_init__(self) -> None:
        seen: set[str] = set()
        for col in self.columns:
            if col.name in seen:
                raise ValueError(f"Duplicate column name in TargetSchema: {col.name!r}")
            seen.add(col.name)

    @property
    def column_names(self) -> tuple[str, ...]:
        """Return ordered tuple of target column names."""
        return tuple(c.name for c in self.columns)

    def get(self, name: str) -> ColumnSpec | None:
        """Return ColumnSpec by exact target name, or None if not present."""
        for col in self.columns:
            if col.name == name:
                return col
        return None

    def to_dict(self) -> dict[str, Any]:
        """Serialize TargetSchema to a JSON-compatible dictionary."""
        return {
            "name": self.name,
            "columns": [col.to_dict() for col in self.columns],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TargetSchema:
        """Deserialize a TargetSchema from a dictionary."""
        cols = tuple(ColumnSpec.from_dict(c) for c in data.get("columns", ()))
        return cls(columns=cols, name=data.get("name"))


@dataclass(frozen=True, slots=True)
class ColumnMapping:
    """Deterministic mapping between a source header and a target schema column."""

    source_header: str
    target_column: str
    source_index: int
    match_kind: str = "exact"  # exact | normalized | alias | fuzzy | manual
    confidence: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize ColumnMapping to a JSON-compatible dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ColumnMapping:
        """Deserialize a ColumnMapping from a dictionary."""
        return cls(
            source_header=str(data["source_header"]),
            target_column=str(data["target_column"]),
            source_index=int(data["source_index"]),
            match_kind=str(data.get("match_kind", "exact")),
            confidence=float(data.get("confidence", 1.0)),
        )


@dataclass(frozen=True, slots=True)
class HealSpec:
    """Replayable, deterministic healing specification (.heal.json)."""

    spec_version: str = "1.0"
    encoding: str = "utf-8"
    delimiter: str | None = ","
    sheet_name: str | None = None
    header_row_index: int = 0
    header_source_line: int = 1
    source_headers: tuple[str, ...] = ()
    mappings: tuple[ColumnMapping, ...] = ()
    date_order: str = "auto"
    drop_empty_rows: bool = True
    null_tokens: tuple[str, ...] = (
        "",
        "na",
        "n/a",
        "null",
        "none",
        "nil",
        "nan",
        "-",
        "--",
    )
    schema: TargetSchema | None = None
    header_rows: int = 1

    def to_dict(self) -> dict[str, Any]:
        """Serialize HealSpec to a JSON-compatible dictionary."""
        return {
            "spec_version": self.spec_version,
            "encoding": self.encoding,
            "delimiter": self.delimiter,
            "sheet_name": self.sheet_name,
            "header_row_index": self.header_row_index,
            "header_source_line": self.header_source_line,
            **({"header_rows": self.header_rows} if self.header_rows != 1 else {}),
            "source_headers": list(self.source_headers),
            "mappings": [m.to_dict() for m in self.mappings],
            "date_order": self.date_order,
            "drop_empty_rows": self.drop_empty_rows,
            "null_tokens": list(self.null_tokens),
            "schema": self.schema.to_dict() if self.schema is not None else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HealSpec:
        """Deserialize a HealSpec from a dictionary."""
        raw_schema = data.get("schema")
        default_nulls = cls.__dataclass_fields__["null_tokens"].default
        return cls(
            spec_version=str(data.get("spec_version", "1.0")),
            encoding=str(data.get("encoding", "utf-8")),
            delimiter=data.get("delimiter"),
            sheet_name=data.get("sheet_name"),
            header_row_index=int(data.get("header_row_index", 0)),
            header_source_line=int(data.get("header_source_line", 1)),
            header_rows=int(data.get("header_rows", 1)),
            source_headers=tuple(str(h) for h in data.get("source_headers", ())),
            mappings=tuple(ColumnMapping.from_dict(m) for m in data.get("mappings", ())),
            date_order=str(data.get("date_order", "auto")),
            drop_empty_rows=bool(data.get("drop_empty_rows", True)),
            null_tokens=tuple(str(t) for t in data.get("null_tokens", default_nulls)),
            schema=TargetSchema.from_dict(raw_schema) if raw_schema is not None else None,
        )

    def to_json(self, *, indent: int = 2) -> str:
        """Serialize HealSpec to a deterministic JSON string."""
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False) + "\n"

    @classmethod
    def from_json(cls, payload: str) -> HealSpec:
        """Parse a HealSpec from a JSON string."""
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise ValueError("Invalid .heal.json payload: expected a JSON object")
        return cls.from_dict(data)

    def save(self, path: str | Path) -> Path:
        """Write this HealSpec to a .heal.json file."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_json(), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: str | Path) -> HealSpec:
        """Load a HealSpec from a .heal.json file."""
        content = Path(path).read_text(encoding="utf-8")
        return cls.from_json(content)


@dataclass(frozen=True, slots=True)
class CellError:
    """Structured diagnostic for a single cell coercion or validation failure."""

    column: str
    source_column: str
    raw_value: Any
    expected_type: FieldType
    reason: str
    code: str = "coercion_error"

    def to_dict(self) -> dict[str, Any]:
        """Serialize CellError to a JSON-compatible dictionary."""
        return {
            "column": self.column,
            "source_column": self.source_column,
            "raw_value": self.raw_value,
            "expected_type": self.expected_type.value,
            "reason": self.reason,
            "code": self.code,
        }


@dataclass(frozen=True, slots=True)
class QuarantinedRow:
    """A source row that failed schema validation, with exact 1-based line number."""

    source_line: int
    raw_row: dict[str, Any]
    errors: tuple[CellError, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize QuarantinedRow to a JSON-compatible dictionary."""
        return {
            "source_line": self.source_line,
            "raw_row": dict(self.raw_row),
            "errors": [err.to_dict() for err in self.errors],
        }


@dataclass(frozen=True, slots=True)
class HealReport:
    """Summary metrics and diagnostics for a completed healing run."""

    total_rows_read: int
    data_rows_evaluated: int
    clean_count: int
    quarantined_count: int
    skipped_preamble_lines: tuple[int, ...] = ()
    skipped_footer_lines: tuple[int, ...] = ()
    skipped_empty_lines: tuple[int, ...] = ()
    unmapped_source_headers: tuple[str, ...] = ()
    missing_required_columns: tuple[str, ...] = ()
    error_counts_by_column: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize HealReport to a JSON-compatible dictionary."""
        return {
            "total_rows_read": self.total_rows_read,
            "data_rows_evaluated": self.data_rows_evaluated,
            "clean_count": self.clean_count,
            "quarantined_count": self.quarantined_count,
            "skipped_preamble_lines": list(self.skipped_preamble_lines),
            "skipped_footer_lines": list(self.skipped_footer_lines),
            "skipped_empty_lines": list(self.skipped_empty_lines),
            "unmapped_source_headers": list(self.unmapped_source_headers),
            "missing_required_columns": list(self.missing_required_columns),
            "error_counts_by_column": dict(self.error_counts_by_column),
        }


@dataclass(frozen=True, slots=True)
class HealResult:
    """Complete output of a tabheal run: clean rows, quarantined rows, spec, and report."""

    clean_rows: list[dict[str, Any]]
    quarantined_rows: list[QuarantinedRow]
    spec: HealSpec
    report: HealReport

    @property
    def ok(self) -> bool:
        """Return True when zero rows were quarantined and no required columns are missing."""
        return (
            len(self.quarantined_rows) == 0
            and len(self.report.missing_required_columns) == 0
        )
