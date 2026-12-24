"""tabheal: Dirty tabular sanitizer and schema healer with deterministic .heal.json replay."""

from tabheal.adapters import (
    heal_bytes,
    quarantine_to_pandas,
    quarantine_to_polars,
    to_pandas,
    to_polars,
)
from tabheal.detect import detect_header
from tabheal.healer import Healer, heal, replay
from tabheal.ingest import ingest_file, ingest_text
from tabheal.mapper import map_columns
from tabheal.models import (
    CellError,
    ColumnMapping,
    ColumnSpec,
    FieldType,
    HealReport,
    HealResult,
    HealSpec,
    QuarantinedRow,
    TargetSchema,
)
from tabheal.repair import coerce_value
from tabheal.schema import normalize_schema

__all__ = [
    "CellError",
    "ColumnMapping",
    "ColumnSpec",
    "FieldType",
    "HealReport",
    "HealResult",
    "HealSpec",
    "Healer",
    "QuarantinedRow",
    "TargetSchema",
    "coerce_value",
    "detect_header",
    "heal",
    "heal_bytes",
    "ingest_file",
    "ingest_text",
    "map_columns",
    "normalize_schema",
    "quarantine_to_pandas",
    "quarantine_to_polars",
    "replay",
    "to_pandas",
    "to_polars",
]

__version__ = "0.2.0"
