"""Reproducible benchmark comparing naive csv.DictReader vs tabheal.heal vs tabheal.replay."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import tempfile
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

import openpyxl

import tabheal
from tabheal import HealResult, TargetSchema

DateOrder = Literal["auto", "mdy", "dmy", "ymd"]


@dataclass(frozen=True, slots=True)
class FixtureSpec:
    """Generated dirty tabular fixture with ground-truth clean rows and bad line numbers."""

    name: str
    path: Path
    spec_path: Path
    schema: TargetSchema
    date_order: DateOrder
    total_data_rows: int
    expected_clean_rows: list[dict[str, Any]]
    expected_bad_lines: dict[int, str]


@dataclass(frozen=True, slots=True)
class MethodMetrics:
    """Measured accuracy, quarantine precision, latency, and throughput for one run."""

    fixture: str
    method: str
    total_data_rows: int
    expected_clean: int
    clean_recovered: int
    expected_bad: int
    bad_quarantined: int
    corrupted_or_missed: int
    status: str
    latency_ms: float
    throughput_rps: float


def _build_eu_cp1252_fixture(base_dir: Path, rows: int) -> FixtureSpec:
    """Create cp1252 semicolon CSV with 4 banners, EU numbers, mixed dates, footer, 10% bad."""
    path = base_dir / "vendor_eu_cp1252.csv"
    spec_path = base_dir / "vendor_eu_cp1252.heal.json"

    schema = tabheal.normalize_schema(
        {
            "order_id": "str",
            "vendor_name": "str",
            "invoice_date": "date",
            "net_amount": "decimal",
            "settled": "bool",
        }
    )

    lines: list[str] = [
        "ACME Europe GmbH;Consolidated Sales Ledger",
        "Exported: 2025-04-01;Source: SAP-EU",
        "Encoding: Windows-1252;Currency: EUR (€)",
        "Note: Internal use only — Müller & Café Division",
        "Order ID;Vendor Name;Invoice Date;Net Amount;Settled",
    ]

    vendors = (
        "Müller GmbH",
        "Café Lumière",
        "Bistro Brühl",
        "Straßburg Logistics",
    )
    bool_tokens = ("yes", "no", "true", "false", "1", "0")
    expected_clean: list[dict[str, Any]] = []
    expected_bad: dict[int, str] = {}

    for idx in range(rows):
        source_line = 6 + idx
        order_id = f"EU-{10000 + idx}"
        vendor = vendors[idx % len(vendors)]

        day = 13 + (idx % 16)
        month = 1 + (idx % 12)
        parsed_date = dt.date(2025, month, day)
        date_fmt_idx = idx % 4
        if date_fmt_idx == 0:
            raw_date = f"{day:02d}/{month:02d}/2025"
        elif date_fmt_idx == 1:
            raw_date = parsed_date.isoformat()
        elif date_fmt_idx == 2:
            raw_date = parsed_date.strftime("%d-%b-%Y")
        else:
            raw_date = f"{day:02d}.{month:02d}.2025"

        thousands = 1 + (idx % 9)
        hundreds = 100 + ((idx * 17) % 850)
        cents = (idx * 7) % 100
        amt_kind = idx % 3
        if amt_kind == 0:
            raw_amt = f"€{thousands}.{hundreds:03d},{cents:02d}"
            parsed_amt = Decimal(f"{thousands}{hundreds:03d}.{cents:02d}")
        elif amt_kind == 1:
            raw_amt = f"({hundreds},{cents:02d})"
            parsed_amt = Decimal(f"-{hundreds}.{cents:02d}")
        else:
            raw_amt = f"{thousands}.{hundreds:03d},{cents:02d}"
            parsed_amt = Decimal(f"{thousands}{hundreds:03d}.{cents:02d}")

        raw_bool = bool_tokens[idx % len(bool_tokens)]
        parsed_bool = raw_bool in ("yes", "true", "1")

        # 10% deliberately bad rows rotated across numeric, date, and bool columns.
        if idx % 10 == 9:
            bad_kind = (idx // 10) % 3
            if bad_kind == 0:
                raw_amt = "CORRUPT_AMT"
                expected_bad[source_line] = "net_amount"
            elif bad_kind == 1:
                raw_date = "99/99/2025"
                expected_bad[source_line] = "invoice_date"
            else:
                raw_bool = "maybe"
                expected_bad[source_line] = "settled"
        else:
            expected_clean.append(
                {
                    "order_id": order_id,
                    "vendor_name": vendor,
                    "invoice_date": parsed_date,
                    "net_amount": parsed_amt,
                    "settled": parsed_bool,
                }
            )

        lines.append(f"{order_id};{vendor};{raw_date};{raw_amt};{raw_bool}")

    lines.append("Grand Total;;;123.456,78;")
    path.write_bytes(("\n".join(lines) + "\n").encode("cp1252"))

    return FixtureSpec(
        name="vendor_eu_cp1252.csv",
        path=path,
        spec_path=spec_path,
        schema=schema,
        date_order="dmy",
        total_data_rows=rows,
        expected_clean_rows=expected_clean,
        expected_bad_lines=expected_bad,
    )


def _build_in_bom_fixture(base_dir: Path, rows: int) -> FixtureSpec:
    """Create UTF-8 BOM CSV with 3 banners, INR currency, N/A/- nulls, duplicate headers, Note."""
    path = base_dir / "vendor_in_bom.csv"
    spec_path = base_dir / "vendor_in_bom.heal.json"

    schema = tabheal.normalize_schema(
        {
            "invoice_id": {"type": "str", "aliases": ["Invoice  ID#"]},
            "vendor_name": {"type": "str", "aliases": ["Vendor / Supplier Name"]},
            "invoice_date": "date",
            "amount_inr": {"type": "decimal", "aliases": ["Amount (INR)"]},
            "remarks": {"type": "str", "required": False, "nullable": True},
        }
    )

    lines: list[str] = [
        "BHARAT SUPPLY CHAIN PVT LTD",
        "GSTIN: 29ABCDE1234F1Z5,Region: Karnataka",
        "Report Currency: INR (₹),Generated: 2025-04-01",
        "Invoice  ID#,Vendor / Supplier Name,Invoice Date,Amount (INR),Amount (INR),Remarks",
    ]

    vendors = (
        "Deccan Logistics",
        "Sahyadri Foods",
        "Kaveri Textiles",
        "Narmada Traders",
    )
    remarks_tokens = ("Approved", "N/A", "-", "Priority", "n/a")
    expected_clean: list[dict[str, Any]] = []

    for idx in range(rows):
        invoice_id = f"IN-{30000 + idx}"
        vendor = vendors[idx % len(vendors)]
        day = 1 + (idx % 28)
        month = 1 + (idx % 12)
        parsed_date = dt.date(2025, month, day)
        raw_date = parsed_date.isoformat()

        lakhs = 1 + (idx % 9)
        thousands = 10 + (idx % 85)
        hundreds = 100 + ((idx * 13) % 850)
        raw_inr = f"₹{lakhs},{thousands:02d},{hundreds:03d}"
        parsed_inr = Decimal(f"{lakhs}{thousands:02d}{hundreds:03d}")

        raw_remark = remarks_tokens[idx % len(remarks_tokens)]
        parsed_remark = None if raw_remark.lower() in ("n/a", "-") else raw_remark

        expected_clean.append(
            {
                "invoice_id": invoice_id,
                "vendor_name": vendor,
                "invoice_date": parsed_date,
                "amount_inr": parsed_inr,
                "remarks": parsed_remark,
            }
        )

        # Quote raw_inr because Indian grouping commas sit inside a comma-delimited CSV.
        lines.append(
            f'{invoice_id},{vendor},{raw_date},"{raw_inr}","{raw_inr}",{raw_remark}'
        )

    lines.append("Note: All figures in INR; subject to reconciliation.")
    path.write_bytes(b"\xef\xbb\xbf" + ("\n".join(lines) + "\n").encode("utf-8"))

    return FixtureSpec(
        name="vendor_in_bom.csv",
        path=path,
        spec_path=spec_path,
        schema=schema,
        date_order="ymd",
        total_data_rows=rows,
        expected_clean_rows=expected_clean,
        expected_bad_lines={},
    )


def _build_merged_xlsx_fixture(base_dir: Path, rows: int) -> FixtureSpec:
    """Create .xlsx with 2 title rows, merged super-headers, headers, data, and Grand Total."""
    path = base_dir / "vendor_merged.xlsx"
    spec_path = base_dir / "vendor_merged.heal.json"

    schema = tabheal.normalize_schema(
        {
            "record_id": "str",
            "supplier": "str",
            "posting_date": "date",
            "gross_total": "decimal",
            "cleared": "bool",
        }
    )

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Q4 Ledger"

    # Title rows (rows 1-2) and merged super-headers (row 3).
    ws["A1"] = "GLOBAL VENDOR SETTLEMENT REPORT"
    ws.merge_cells("A1:E1")
    ws["A2"] = "Fiscal Year 2025 - Multi-Region Export"
    ws.merge_cells("A2:E2")
    ws["A3"] = "Party Metadata"
    ws.merge_cells("A3:B3")
    ws["C3"] = "Payment Details"
    ws.merge_cells("C3:E3")

    ws.append(["Record ID", "Supplier", "Posting Date", "Gross Total", "Cleared"])

    suppliers = ("Nordic Freight AB", "Kansai Components KK", "Iberia Parts SL")
    bool_tokens = ("true", "false", "YES", "NO")
    expected_clean: list[dict[str, Any]] = []

    for idx in range(rows):
        record_id = f"XLS-{20000 + idx}"
        supplier = suppliers[idx % len(suppliers)]
        day = 1 + (idx % 28)
        month = 1 + (idx % 12)
        parsed_date = dt.date(2025, month, day)

        if idx % 3 == 0:
            cell_date: Any = parsed_date
        elif idx % 3 == 1:
            cell_date = parsed_date.isoformat()
        else:
            cell_date = parsed_date.strftime("%d-%b-%Y")

        whole = 100 + ((idx * 37) % 8900)
        cents = (idx * 11) % 100
        parsed_total = Decimal(f"{whole}.{cents:02d}")
        if idx % 3 == 0:
            cell_total: Any = f"${whole:,}.{cents:02d}"
        elif idx % 3 == 1:
            thousands_part = whole // 1000
            rem_part = whole % 1000
            if thousands_part > 0:
                cell_total = f"{thousands_part}.{rem_part:03d},{cents:02d}"
            else:
                cell_total = f"{whole},{cents:02d}"
        else:
            cell_total = float(parsed_total)
            parsed_total = Decimal(str(cell_total))

        raw_bool = bool_tokens[idx % len(bool_tokens)]
        parsed_bool = raw_bool.lower() in ("true", "yes")

        expected_clean.append(
            {
                "record_id": record_id,
                "supplier": supplier,
                "posting_date": parsed_date,
                "gross_total": parsed_total,
                "cleared": parsed_bool,
            }
        )
        ws.append([record_id, supplier, cell_date, cell_total, raw_bool])

    ws.append(["Grand Total", None, None, "999,999.00", None])
    wb.save(path)
    wb.close()

    return FixtureSpec(
        name="vendor_merged.xlsx",
        path=path,
        spec_path=spec_path,
        schema=schema,
        date_order="auto",
        total_data_rows=rows,
        expected_clean_rows=expected_clean,
        expected_bad_lines={},
    )


def _naive_coerce_row(raw: dict[str, Any], schema: TargetSchema) -> dict[str, Any] | None:
    """Attempt naive stdlib coercion using exact target column names."""
    out: dict[str, Any] = {}
    for col in schema.columns:
        if col.name not in raw:
            if col.required:
                return None
            out[col.name] = col.default
            continue
        val = raw[col.name]
        if val is None or val == "":
            if col.nullable:
                out[col.name] = None
                continue
            return None
        sval = str(val).strip()
        try:
            if col.type.value == "str":
                out[col.name] = sval
            elif col.type.value == "int":
                out[col.name] = int(sval)
            elif col.type.value in ("decimal", "float"):
                out[col.name] = Decimal(sval)
            elif col.type.value == "date":
                out[col.name] = dt.date.fromisoformat(sval)
            elif col.type.value == "bool":
                low = sval.lower()
                if low == "true":
                    out[col.name] = True
                elif low == "false":
                    out[col.name] = False
                else:
                    return None
            else:
                out[col.name] = sval
        except (ValueError, InvalidOperation):
            return None
    return out


def _evaluate_naive_dict_reader(fixture: FixtureSpec) -> MethodMetrics:
    """Run naive csv.DictReader(utf-8) baseline and score accuracy vs ground truth."""
    expected_clean = len(fixture.expected_clean_rows)
    expected_bad = len(fixture.expected_bad_lines)

    start = time.perf_counter()
    try:
        with fixture.path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            raw_rows = list(reader)
            recovered = 0
            for idx, raw_row in enumerate(raw_rows):
                parsed = _naive_coerce_row(raw_row, fixture.schema)
                if (
                    parsed is not None
                    and idx < expected_clean
                    and parsed == fixture.expected_clean_rows[idx]
                ):
                    recovered += 1
        elapsed_ms = (time.perf_counter() - start) * 1000.0
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return MethodMetrics(
            fixture=fixture.name,
            method="csv.DictReader (utf-8)",
            total_data_rows=fixture.total_data_rows,
            expected_clean=expected_clean,
            clean_recovered=0,
            expected_bad=expected_bad,
            bad_quarantined=0,
            corrupted_or_missed=fixture.total_data_rows,
            status=f"Crash ({type(exc).__name__})",
            latency_ms=elapsed_ms,
            throughput_rps=0.0,
        )

    rps = fixture.total_data_rows / max(elapsed_ms / 1000.0, 1e-9)
    corrupted = max(expected_clean - recovered, 0) + expected_bad
    if len(raw_rows) != fixture.total_data_rows and recovered == 0:
        corrupted = len(raw_rows)

    return MethodMetrics(
        fixture=fixture.name,
        method="csv.DictReader (utf-8)",
        total_data_rows=fixture.total_data_rows,
        expected_clean=expected_clean,
        clean_recovered=recovered,
        expected_bad=expected_bad,
        bad_quarantined=0,
        corrupted_or_missed=corrupted,
        status="Silently corrupted" if recovered < expected_clean else "OK",
        latency_ms=elapsed_ms,
        throughput_rps=rps,
    )


def _score_heal_result(
    fixture: FixtureSpec,
    method: str,
    result: HealResult,
    elapsed_ms: float,
) -> MethodMetrics:
    """Score a HealResult for exact clean recovery and exact line-level quarantine."""
    expected_clean = len(fixture.expected_clean_rows)
    expected_bad = len(fixture.expected_bad_lines)

    # Compare clean rows element-by-element against deterministic ground truth.
    clean_recovered = sum(
        1
        for actual, expected in zip(result.clean_rows, fixture.expected_clean_rows, strict=False)
        if actual == expected
    )
    extra_clean = max(0, len(result.clean_rows) - expected_clean)

    bad_quarantined = 0
    for qrow in result.quarantined_rows:
        expected_col = fixture.expected_bad_lines.get(qrow.source_line)
        if expected_col is not None and any(
            err.column == expected_col and bool(err.reason) for err in qrow.errors
        ):
            bad_quarantined += 1
    extra_bad = max(0, len(result.quarantined_rows) - bad_quarantined)

    corrupted_or_missed = (
        (expected_clean - clean_recovered)
        + (expected_bad - bad_quarantined)
        + extra_clean
        + extra_bad
    )
    rps = fixture.total_data_rows / max(elapsed_ms / 1000.0, 1e-9)

    return MethodMetrics(
        fixture=fixture.name,
        method=method,
        total_data_rows=fixture.total_data_rows,
        expected_clean=expected_clean,
        clean_recovered=clean_recovered,
        expected_bad=expected_bad,
        bad_quarantined=bad_quarantined,
        corrupted_or_missed=corrupted_or_missed,
        status="OK" if corrupted_or_missed == 0 else "Mismatch",
        latency_ms=elapsed_ms,
        throughput_rps=rps,
    )


def run_benchmark(rows: int = 1000) -> list[MethodMetrics]:
    """Generate deterministic dirty fixtures and benchmark DictReader vs heal vs replay."""
    if rows < 1:
        raise ValueError(f"rows must be >= 1, got {rows}")

    results: list[MethodMetrics] = []
    with tempfile.TemporaryDirectory(prefix="tabheal_bench_") as tmp_dir:
        base_dir = Path(tmp_dir)
        fixtures = [
            _build_eu_cp1252_fixture(base_dir, rows),
            _build_in_bom_fixture(base_dir, rows),
            _build_merged_xlsx_fixture(base_dir, rows),
        ]

        for fixture in fixtures:
            results.append(_evaluate_naive_dict_reader(fixture))

            start_heal = time.perf_counter()
            heal_result = tabheal.heal(
                fixture.path,
                fixture.schema,
                date_order=fixture.date_order,
            )
            heal_ms = (time.perf_counter() - start_heal) * 1000.0
            heal_result.spec.save(fixture.spec_path)
            results.append(_score_heal_result(fixture, "tabheal.heal", heal_result, heal_ms))

            start_replay = time.perf_counter()
            replay_result = tabheal.replay(fixture.path, fixture.spec_path)
            replay_ms = (time.perf_counter() - start_replay) * 1000.0
            results.append(
                _score_heal_result(fixture, "tabheal.replay", replay_result, replay_ms)
            )

    return results


def format_markdown_table(metrics: list[MethodMetrics]) -> str:
    """Format benchmark MethodMetrics into a clean Markdown table."""
    header = (
        "| Fixture | Method | Clean Recovered | Bad Quarantined | "
        "Corrupted/Missed | Status | Latency (ms) | Throughput (rows/s) |"
    )
    sep = (
        "|---|---|---:|---:|---:|---|---:|---:|"
    )
    lines = [header, sep]
    for m in metrics:
        clean_col = f"{m.clean_recovered}/{m.expected_clean}"
        bad_col = f"{m.bad_quarantined}/{m.expected_bad}"
        lines.append(
            f"| `{m.fixture}` | `{m.method}` | {clean_col} | {bad_col} | "
            f"{m.corrupted_or_missed} | {m.status} | {m.latency_ms:.2f} | {m.throughput_rps:,.1f} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the tabheal benchmark suite."""
    parser = argparse.ArgumentParser(
        description="Benchmark naive csv.DictReader vs tabheal.heal vs tabheal.replay"
    )
    parser.add_argument(
        "--rows",
        type=int,
        default=1000,
        help="Number of data rows to generate per dirty fixture (default: 1000)",
    )
    args = parser.parse_args(argv)

    metrics = run_benchmark(rows=args.rows)
    print(f"### tabheal Benchmark ({args.rows} data rows per fixture)\n")
    print(format_markdown_table(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
