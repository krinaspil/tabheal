# tabheal Architecture & Module Contracts

`tabheal` is a deterministic dirty-tabular sanitizer and schema healer. Every healing run separates valid, coerced rows from quarantined bad rows (preserving exact 1-based source line/row numbers and structured error reasons) and can emit or replay a `.heal.json` `HealSpec`.

## Data Flow

```text
raw file / stream / rows
  │
  ▼
ingest.py   ──▶ RawTable (encoding, delimiter, sheet, raw rows with 1-based source line numbers)
  │
  ▼
detect.py   ──▶ HeaderDetection (header row index, preamble skipped, footer/total rows flagged)
  │
  ▼
mapper.py   ──▶ list[ColumnMapping] + unmapped/missing diagnostics (exact, alias, fuzzy)
  │
  ▼
repair.py   ──▶ coerced cell values + list[CellError] (numbers, currencies, dates, booleans, nulls)
  │
  ▼
healer.py   ──▶ HealResult (clean_rows, quarantined_rows, spec: HealSpec, report: HealReport)
```

---

## Module Contracts

### 1. `src/tabheal/ingest.py`

Responsible for reading CSV/TSV/delimited text and `.xlsx` workbooks into a uniform `RawTable` representation without losing 1-based source line/row numbers.

```python
@dataclass(frozen=True, slots=True)
class RawRow:
    source_line: int          # 1-based line number in text file or 1-based row index in worksheet
    cells: list[str]          # raw cell strings (stripped only if configured; preserved raw by default)

@dataclass(frozen=True, slots=True)
class RawTable:
    rows: list[RawRow]
    encoding: str             # detected/used encoding (e.g. "utf-8-sig", "cp1252", "xlsx")
    delimiter: str | None     # detected/used delimiter for text inputs, None for xlsx
    sheet_name: str | None    # worksheet name for xlsx, None for text
    source_path: str | None

def detect_encoding(raw_bytes: bytes) -> str:
    """Detect text encoding (UTF-8 BOM, UTF-8, UTF-16, CP1252/Latin-1 fallback)."""

def detect_delimiter(sample_text: str, candidates: tuple[str, ...] = (",", "\t", ";", "|")) -> str:
    """Detect most consistent delimiter across non-empty sample lines."""

def ingest_file(
    path: str | Path,
    *,
    encoding: str | None = None,
    delimiter: str | None = None,
    sheet: str | int | None = None,
) -> RawTable:
    """Load a CSV/TSV/delimited file or .xlsx workbook into a RawTable."""

def ingest_text(
    text: str,
    *,
    delimiter: str | None = None,
    source_name: str | None = None,
) -> RawTable:
    """Load delimited text from memory into a RawTable."""
```

---

### 2. `src/tabheal/detect.py`

Responsible for locating the true header row (skipping title/banner preamble rows and blank lines) and identifying trailing summary/total/junk rows.

```python
@dataclass(frozen=True, slots=True)
class HeaderDetection:
    header_row_index: int        # 0-based index into RawTable.rows
    header_source_line: int      # 1-based source line/row number of the header
    headers: list[str]           # raw header cell strings
    preamble_lines: list[int]    # 1-based source lines skipped before header
    footer_lines: list[int]      # 1-based source lines flagged as trailing summary/junk
    confidence: float            # 0.0..1.0

def detect_header(
    table: RawTable,
    schema: TargetSchema | None = None,
    *,
    max_scan_rows: int = 30,
) -> HeaderDetection:
    """Locate the header row using non-empty density, type transition, and optional schema match."""

def is_footer_row(cells: Sequence[str], expected_width: int) -> bool:
    """Return True if a trailing row looks like a total/summary/note row rather than data."""
```

---

### 3. `src/tabheal/mapper.py`

Responsible for deterministic column mapping from source headers to `TargetSchema` columns using exact match, normalized match, explicit aliases, and pure-Python fuzzy similarity.

```python
@dataclass(frozen=True, slots=True)
class MappingResult:
    mappings: list[ColumnMapping]
    unmapped_source_headers: list[str]
    missing_required_columns: list[str]

def normalize_header_name(name: str) -> str:
    """Normalize header for comparison (lowercase, collapse whitespace/punctuation to underscores)."""

def map_columns(
    source_headers: Sequence[str],
    schema: TargetSchema,
    *,
    fuzzy_threshold: float = 0.78,
    preset_mappings: Sequence[ColumnMapping] | None = None,
) -> MappingResult:
    """Map source headers to TargetSchema columns deterministically."""
```

---

### 4. `src/tabheal/repair.py`

Responsible for cell-level sanitization and typed coercion (`str`, `int`, `float`, `decimal`, `bool`, `date`, `datetime`) using stdlib only, returning repaired values or structured `CellError` diagnostics.

```python
def is_null_like(value: str, null_tokens: frozenset[str] = ...) -> bool:
    """Return True if value represents a missing/null sentinel (e.g. '', 'N/A', 'null', '-', 'NaN')."""

def repair_number_text(value: str) -> str:
    """Strip currency symbols, grouping separators, accounting parens '(123.45)' -> '-123.45', etc."""

def coerce_value(
    raw_value: Any,
    spec: ColumnSpec,
    *,
    source_line: int,
    source_column: str,
    date_order: Literal["auto", "mdy", "dmy", "ymd"] = "auto",
) -> tuple[Any, CellError | None]:
    """Sanitize and coerce a single cell against ColumnSpec. Returns (value, None) or (None, CellError)."""
```

---

### 5. `src/tabheal/healer.py`

Top-level orchestration SDK: `heal(...)` and `replay(...)` plus `Healer` class.

```python
def heal(
    source: str | Path | RawTable | Sequence[Mapping[str, Any]],
    schema: TargetSchema | Mapping[str, Any] | type,
    *,
    spec: HealSpec | None = None,
    encoding: str | None = None,
    delimiter: str | None = None,
    sheet: str | int | None = None,
    fuzzy_threshold: float = 0.78,
    date_order: Literal["auto", "mdy", "dmy", "ymd"] = "auto",
    drop_empty_rows: bool = True,
) -> HealResult:
    """Heal a dirty tabular source against a target schema and return a HealResult."""

def replay(
    source: str | Path | RawTable | Sequence[Mapping[str, Any]],
    spec: HealSpec | str | Path,
    *,
    schema: TargetSchema | Mapping[str, Any] | type | None = None,
) -> HealResult:
    """Deterministically replay a saved HealSpec (.heal.json) against a new input source."""
```

---

### 6. `src/tabheal/cli.py`

Stdlib `argparse` CLI registered as `tabheal = "tabheal.cli:main"`.

Subcommands:
- `tabheal heal <input> --schema <schema.json> [--out <clean.csv>] [--quarantine <bad.csv>] [--save-spec <file.heal.json>] [--report <report.json>] [--delimiter ...] [--encoding ...] [--sheet ...] [--date-order auto|mdy|dmy|ymd]`
- `tabheal replay <input> --spec <file.heal.json> [--schema <schema.json>] [--out <clean.csv>] [--quarantine <bad.csv>] [--report <report.json>]`
- `tabheal inspect <input> [--delimiter ...] [--encoding ...] [--sheet ...]`

```python
def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code (0 on success, non-zero on error/fatal validation)."""
```
