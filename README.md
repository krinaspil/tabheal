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

Optional extras:

```bash
pip install "tabheal[pydantic]"  # Pydantic v2 BaseModel schemas
pip install "tabheal[pandas]"    # pandas DataFrame adapters
pip install "tabheal[polars]"    # polars DataFrame adapters
pip install "tabheal[all]"       # pydantic + pandas + polars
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

## DataFrame & Upload Adapters

Heal in-memory `bytes` payloads (such as FastAPI `UploadFile` uploads) with `heal_bytes`, and convert clean or quarantined rows into `pandas` or `polars` DataFrames without adding hard dependencies to core `tabheal`:

```python
from fastapi import UploadFile
from tabheal import (
    heal_bytes,
    quarantine_to_pandas,
    quarantine_to_polars,
    to_pandas,
    to_polars,
)


async def ingest_upload(file: UploadFile) -> dict[str, int]:
    payload = await file.read()
    result = heal_bytes(payload, schema, filename=file.filename, date_order="dmy")

    # Convert clean rows or quarantined rows (with __source_line & __errors) to pandas
    clean_df = to_pandas(result)
    bad_df = quarantine_to_pandas(result)

    # Or convert to polars
    clean_pl = to_polars(result)
    bad_pl = quarantine_to_polars(result)

    return {"clean": len(clean_df), "quarantined": len(bad_df), "polars_rows": clean_pl.height + bad_pl.height}
```

---

### Streamlit upload app

The optional Streamlit example provides a browser-based upload flow without making Streamlit a core dependency:

```bash
pip install -e ".[streamlit]"
streamlit run examples/streamlit_upload.py
```

The app accepts CSV, TSV, and XLSX files, then displays valid rows separately from quarantined rows. Each quarantined record retains its original source line and structured validation errors. See [`examples/streamlit_upload.py`](examples/streamlit_upload.py).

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

## Benchmark

Run the reproducible benchmark comparing naive `csv.DictReader (utf-8)` against `tabheal.heal` and `tabheal.replay`:

```bash
uv run python benchmarks/run_benchmark.py --rows 500
```

Observed results (`500` data rows per fixture):

| Fixture | Method | Clean Recovered | Bad Quarantined | Outcome | Latency (ms) | Throughput (rows/s) |
|---|---|---:|---:|---|---:|---:|
| `vendor_eu_cp1252.csv` | `csv.DictReader (utf-8)` | 0/450 | 0/50 | Crash (`UnicodeDecodeError`) | — | — |
| `vendor_eu_cp1252.csv` | `tabheal.heal` | 450/450 | 50/50 | OK | 5.82 | 85,885.8 |
| `vendor_eu_cp1252.csv` | `tabheal.replay` | 450/450 | 50/50 | OK | 4.97 | 100,527.2 |
| `vendor_in_bom.csv` | `csv.DictReader (utf-8)` | 0/500 | 0/0 | Silently corrupted (`504` rows) | — | — |
| `vendor_in_bom.csv` | `tabheal.heal` | 500/500 | 0/0 | OK | 5.19 | 96,416.9 |
| `vendor_in_bom.csv` | `tabheal.replay` | 500/500 | 0/0 | OK | 4.19 | 119,457.6 |
| `vendor_merged.xlsx` | `csv.DictReader (utf-8)` | 0/500 | 0/0 | Crash | — | — |
| `vendor_merged.xlsx` | `tabheal.heal` | 500/500 | 0/0 | OK | 23.61 | 21,173.3 |
| `vendor_merged.xlsx` | `tabheal.replay` | 500/500 | 0/0 | OK | 23.05 | 21,691.7 |

---

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for full module contracts (`ingest.py`, `detect.py`, `mapper.py`, `repair.py`, `healer.py`, `cli.py`).

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for setup instructions using `uv`, running tests/lints, and submitting pull requests.

## License

MIT License. See [LICENSE](LICENSE) for full text.
