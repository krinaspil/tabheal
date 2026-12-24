# tabheal

**Dirty tabular sanitizer and schema healer with deterministic `.heal.json` replay.**

[![CI](https://github.com/krinaspil/tabheal/actions/workflows/ci.yml/badge.svg)](https://github.com/krinaspil/tabheal/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

---

## The Problem

Real-world CSV, TSV, and `.xlsx` exports from ERPs, finance teams, and third-party vendors break ETL pipelines and backend importers every day:

- **Broken structure:** UTF-8 BOMs, CP1252 bytes, unexpected delimiters (`;`, `\t`, `|`), title/banner preamble rows, blank spacers, and trailing `Total:` / summary rows.
- **Drifting headers:** Extra whitespace, punctuation variations, renamed aliases (`Cust Name`, `Order Amt`), and minor typos.
- **Dirty cell values:** Currency symbols (`$1,234.56`, `€ 1.234,56`), accounting negatives (`(45.00)`), mixed date formats, boolean variants, and sentinel nulls (`N/A`, `#N/A`, `--`).
- **Silent data loss or brittle crashes:** Standard parsers either abort on the first bad cell or silently coerce garbage, stripping away the exact source line number needed to fix the upstream file.

`tabheal` turns messy tabular files into validated records and structured quarantine diagnostics—and saves a deterministic `.heal.json` specification so recurring drops heal identically every time.

---

## Comparison with `clevercsv` and `messy-xlsx`

| Capability | `clevercsv` | `messy-xlsx` | `tabheal` |
|---|---|---|---|
| CSV/TSV dialect & encoding detection | Yes (CSV only) | No | Yes (UTF-8/BOM, UTF-16, CP1252, `,` `\t` `;` `\|`) |
| `.xlsx` ingestion & merged-cell handling | No | Yes | Yes (via `openpyxl`) |
| Preamble banner & trailing footer detection | No | Partial (headers) | Yes (`detect_header`, `is_footer_row`) |
| Schema-driven header mapping (exact, alias, fuzzy) | No | No | Yes (deterministic 4-tier matcher) |
| Cell repair & typed coercion (`int`, `decimal`, `date`, `bool`) | No | No | Yes (pure Python stdlib) |
| Clean vs. quarantined row split with 1-based line numbers | No | No | Yes (`HealResult` + `QuarantinedRow` + `CellError`) |
| Deterministic replayable spec (`.heal.json`) | No | No | Yes (`HealSpec` save/load + `replay`) |
| Zero-dependency CLI | Minimal | No | Yes (`tabheal heal`, `replay`, `inspect`) |

Use `clevercsv` when you only need CSV dialect sniffing; use `messy-xlsx` when you only need low-level Excel workbook parsing. Use `tabheal` when you need an end-to-end, schema-validated ingestion contract across CSV, TSV, and XLSX.

---

## Key Features

- **Multi-format ingestion:** Reads CSV, TSV, delimited text, and `.xlsx` workbooks (`ingest_file`, `ingest_text`) while preserving exact 1-based `source_line` numbers.
- **Header & footer detection:** Skips banner/title preamble rows and flags trailing summary/total rows (`detect_header`, `is_footer_row`).
- **Deterministic column mapping:** Maps messy source headers to target columns across exact, normalized, alias, and pure-Python fuzzy similarity tiers (`map_columns`).
- **Stdlib cell repair & coercion:** Normalizes `str`, `int`, `float`, `decimal`, `bool`, `date`, and `datetime` values—handling currency markers, European/US grouping separators, accounting parentheses `(123.45)` -> `-123.45`, multi-format dates, and null sentinels (`""`, `N/A`, `#N/A`, `null`, `-`, `--`, `NaN`).
- **Clean vs. quarantined split:** Valid rows go to `result.clean_rows`; invalid rows go to `result.quarantined_rows` with exact 1-based `source_line`, `raw_row`, and structured `CellError` diagnostics.
- **Flexible schema input:** Pass a `dict`, `TargetSchema`, Python `dataclass`, or optional Pydantic v2 `BaseModel`.
- **Deterministic `.heal.json` replay:** Save a healing plan (`HealSpec`) once and replay it deterministically on future files (`replay`).
- **Minimal footprint:** Only `openpyxl` is required at runtime; CSV/TSV parsing, encoding detection, fuzzy matching, number/date repair, and the `argparse` CLI are 100% Python standard library.

---

## Installation

```bash
pip install tabheal
```

With optional Pydantic v2 schema support:

```bash
pip install "tabheal[pydantic]"
```

Requires **Python 3.10+**.

---

## SDK Quickstart

### 1. Using a `dict` Schema

```python
from tabheal import heal

schema = {
    "order_id": {"type": "int", "required": True, "aliases": ["ID", "Order #"]},
    "customer": {"type": "str", "required": True, "aliases": ["Cust Name"]},
    "amount": {"type": "decimal", "required": True, "min_value": 0},
    "order_date": {"type": "date", "required": True},
    "is_paid": {"type": "bool", "required": False, "default": False},
}

result = heal("dirty_orders.csv", schema, date_order="mdy")

print(f"OK: {result.ok}")
print(f"Clean rows: {len(result.clean_rows)}")
print(f"Quarantined rows: {len(result.quarantined_rows)}")

for row in result.clean_rows:
    print(row)

for bad in result.quarantined_rows:
    print(f"Line {bad.source_line}: {[e.to_dict() for e in bad.errors]}")
```

### 2. Using a `dataclass` Schema

Field metadata keys (`aliases`, `date_formats`, `min_value`, `max_value`, `allowed_values`, `required`, `nullable`, `strip`) are automatically picked up by `normalize_schema`:

```python
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from tabheal import heal


@dataclass
class OrderRow:
    order_id: int = field(metadata={"aliases": ["ID", "Order #"]})
    customer: str = field(metadata={"aliases": ["Cust Name"]})
    amount: Decimal = field(metadata={"min_value": 0})
    order_date: date
    is_paid: bool = False


result = heal("dirty_orders.xlsx", OrderRow, sheet="Q1 Orders")
```

### 3. Using a Pydantic v2 `BaseModel` (`tabheal[pydantic]`)

Pydantic is imported lazily at runtime only when you pass a `BaseModel` subclass:

```python
from datetime import date
from decimal import Decimal
from pydantic import BaseModel, Field
from tabheal import heal


class OrderModel(BaseModel):
    order_id: int = Field(alias="Order #")
    customer: str = Field(json_schema_extra={"aliases": ["Cust Name"]})
    amount: Decimal
    order_date: date
    notes: str | None = None


result = heal("dirty_orders.csv", OrderModel)
```

---

## Deterministic `.heal.json` Replay

Every `HealResult` includes a serializable `HealSpec` capturing detected encoding, delimiter, sheet name, header row offset, column mappings, date order, and schema. Save it once, inspect or version-control it, and replay it against future drops:

```python
from tabheal import HealSpec, heal, replay

# Initial discovery & healing run
initial = heal("january_export.csv", schema, date_order="dmy")
initial.spec.save("specs/orders.heal.json")

# Subsequent automated pipeline runs replay the exact saved spec
replayed = replay("february_export.csv", "specs/orders.heal.json")

# Or load and inspect the spec programmatically first
spec = HealSpec.load("specs/orders.heal.json")
replayed = replay("march_export.csv", spec)
```

An example `.heal.json` file:

```json
{
  "spec_version": "1.0",
  "encoding": "utf-8-sig",
  "delimiter": ",",
  "sheet_name": null,
  "header_row_index": 2,
  "header_source_line": 3,
  "source_headers": ["Order #", "Cust Name", "Amount", "Order Date"],
  "mappings": [
    {
      "source_header": "Order #",
      "target_column": "order_id",
      "source_index": 0,
      "match_kind": "alias",
      "confidence": 1.0
    }
  ],
  "date_order": "dmy",
  "drop_empty_rows": true,
  "null_tokens": ["", "na", "n/a", "null", "none", "nil", "nan", "-", "--"],
  "schema": null
}
```

---

## CLI Usage

`tabheal` installs a zero-extra-dependency CLI entrypoint (`tabheal`).

### Inspect a dirty file before healing

```bash
tabheal inspect dirty_orders.csv
tabheal inspect workbook.xlsx --sheet "Q1 Sales"
```

### Heal a file against a JSON schema and save `.heal.json`

Example `schema.json`:

```json
{
  "order_id": {"type": "int", "required": true, "aliases": ["Order #"]},
  "customer": {"type": "str", "required": true, "aliases": ["Cust Name"]},
  "amount": {"type": "decimal", "required": true, "min_value": 0},
  "order_date": {"type": "date", "required": true}
}
```

Run `tabheal heal`:

```bash
tabheal heal dirty_orders.csv \
  --schema schema.json \
  --out clean_orders.csv \
  --quarantine bad_orders.csv \
  --save-spec orders.heal.json \
  --report report.json \
  --date-order mdy
```

### Replay a saved `.heal.json` spec on new data

```bash
tabheal replay next_month.csv \
  --spec orders.heal.json \
  --out clean_next_month.csv \
  --quarantine bad_next_month.csv \
  --report report_next_month.json
```

---

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for full module contracts (`ingest.py`, `detect.py`, `mapper.py`, `repair.py`, `healer.py`, `cli.py`).

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for setup instructions using `uv`, running tests/lints, and submitting pull requests.

## License

MIT License. See [LICENSE](LICENSE) for full text.
