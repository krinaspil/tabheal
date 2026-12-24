# Changelog

All notable changes to `tabheal` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-24

### Added

- **Core data models & `.heal.json` spec (`tabheal.models`):**
  - `FieldType`, `ColumnSpec`, `TargetSchema`, `ColumnMapping`, `HealSpec`, `CellError`, `QuarantinedRow`, `HealReport`, and `HealResult`.
  - Deterministic JSON serialization and file persistence (`HealSpec.to_json`, `from_json`, `save`, `load`).
- **Schema normalization (`tabheal.schema`):**
  - `normalize_schema` supporting `TargetSchema`, `dict`/`Mapping`, Python `dataclass`, and optional Pydantic v2 `BaseModel` (`tabheal[pydantic]`).
- **Tabular ingestion (`tabheal.ingest`):**
  - `detect_encoding` (UTF-8 BOM, UTF-8, UTF-16, CP1252/Latin-1 fallback) and `detect_delimiter` (`,`, `\t`, `;`, `|`).
  - `ingest_file` and `ingest_text` for CSV/TSV/delimited text and `.xlsx` workbooks (including merged cells and sheet selection) with 1-based `source_line` tracking.
- **Structural header & footer detection (`tabheal.detect`):**
  - `detect_header` to skip title/banner preamble rows and blank lines, with optional schema header matching boost.
  - `is_footer_row` to flag trailing summary, total, and note rows.
- **Deterministic column mapping (`tabheal.mapper`):**
  - `normalize_header_name` and `map_columns` matching source headers to target columns across exact, normalized, explicit alias, and pure-Python fuzzy similarity tiers, plus preset mappings.
- **Cell sanitization & coercion (`tabheal.repair`):**
  - `is_null_like`, `repair_number_text`, and `coerce_value` supporting `str`, `int`, `float`, `decimal`, `bool`, `date`, and `datetime` with currency/separator cleanup, accounting parentheses, range/enum checks, and configurable date order (`auto`, `mdy`, `dmy`, `ymd`).
- **Orchestration SDK & CLI (`tabheal.healer`, `tabheal.cli`):**
  - `heal(...)` and `replay(...)` top-level APIs.
  - `tabheal` CLI entrypoint with `inspect`, `heal`, and `replay` subcommands.
