"""Command-line interface for tabheal (`heal`, `replay`, `inspect`)."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from tabheal.detect import detect_header
from tabheal.healer import heal, replay
from tabheal.ingest import RawTable, ingest_file
from tabheal.models import HealResult, TargetSchema
from tabheal.schema import normalize_schema


def _json_default(obj: Any) -> Any:
    """Serialize Decimal, date, and datetime objects for JSON output."""
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (dt.datetime, dt.date)):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _format_csv_value(val: Any) -> Any:
    """Format a Python value for CSV cell output."""
    if val is None:
        return ""
    if isinstance(val, (dt.datetime, dt.date)):
        return val.isoformat()
    if isinstance(val, Decimal):
        return str(val)
    return val


def _ratio_type(raw: str) -> float:
    """argparse type for a float in the inclusive range 0.0..1.0."""
    try:
        value = float(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid ratio {raw!r}") from None
    if not 0.0 <= value <= 1.0:
        raise argparse.ArgumentTypeError(f"ratio must be between 0.0 and 1.0, got {raw}")
    return value


def _normalize_delimiter(delimiter: str | None) -> str | None:
    """Convert CLI escape sequences such as '\\t' into literal delimiter characters."""
    if delimiter is None:
        return None
    if delimiter == r"\t":
        return "\t"
    return delimiter


def _load_schema_file(path: str | Path) -> TargetSchema:
    """Load and normalize a JSON schema definition file."""
    schema_path = Path(path)
    if not schema_path.exists():
        raise FileNotFoundError(f"Schema file not found: {schema_path}")
    payload = json.loads(schema_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Schema file {schema_path} must contain a JSON object")
    return normalize_schema(payload)


def _ingest_for_cli(
    path: str | Path,
    *,
    encoding: str | None,
    delimiter: str | None,
    sheet: str | None,
) -> RawTable:
    """Ingest a file for CLI commands, supporting both sheet names and 0-based indices."""
    norm_delim = _normalize_delimiter(delimiter)
    try:
        return ingest_file(path, encoding=encoding, delimiter=norm_delim, sheet=sheet)
    except ValueError:
        if sheet is not None and sheet.isdigit():
            return ingest_file(path, encoding=encoding, delimiter=norm_delim, sheet=int(sheet))
        raise


def _write_clean_rows(path: str | Path, result: HealResult) -> Path:
    """Write clean healed rows to CSV or JSON based on output file extension."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if out_path.suffix.lower() == ".json":
        payload = json.dumps(
            result.clean_rows,
            indent=2,
            ensure_ascii=False,
            default=_json_default,
        )
        out_path.write_text(payload + "\n", encoding="utf-8")
        return out_path

    if result.spec.schema is not None:
        fieldnames = list(result.spec.schema.column_names)
    elif result.clean_rows:
        fieldnames = list(result.clean_rows[0].keys())
    else:
        fieldnames = []

    with out_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        if fieldnames:
            writer.writeheader()
            for row in result.clean_rows:
                writer.writerow({k: _format_csv_value(row.get(k)) for k in fieldnames})
    return out_path


def _write_quarantined_rows(path: str | Path, result: HealResult) -> Path:
    """Write quarantined rows with __source_line and __errors to CSV or JSON."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    raw_key_order: dict[str, None] = {}
    for header in result.spec.source_headers:
        if header and header not in ("__source_line", "__errors"):
            raw_key_order.setdefault(header, None)

    for qrow in result.quarantined_rows:
        for key in qrow.raw_row:
            if key not in ("__source_line", "__errors"):
                raw_key_order.setdefault(key, None)
        records.append(
            {
                "__source_line": qrow.source_line,
                **{k: v for k, v in qrow.raw_row.items() if k not in ("__source_line", "__errors")},
                "__errors": [err.to_dict() for err in qrow.errors],
            }
        )

    if out_path.suffix.lower() == ".json":
        payload = json.dumps(
            records,
            indent=2,
            ensure_ascii=False,
            default=_json_default,
        )
        out_path.write_text(payload + "\n", encoding="utf-8")
        return out_path

    fieldnames = ["__source_line", *raw_key_order.keys(), "__errors"]
    with out_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for rec in records:
            csv_row = {
                k: _format_csv_value(rec.get(k))
                for k in fieldnames
                if k != "__errors"
            }
            csv_row["__errors"] = json.dumps(
                rec["__errors"], ensure_ascii=False, default=_json_default
            )
            writer.writerow(csv_row)
    return out_path


def _write_report(path: str | Path, result: HealResult) -> Path:
    """Write HealReport summary as formatted JSON."""
    report_path = Path(path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(result.report.to_dict(), indent=2, ensure_ascii=False) + "\n"
    report_path.write_text(payload, encoding="utf-8")
    return report_path


def _emit_heal_outputs(args: argparse.Namespace, result: HealResult) -> int:
    """Persist requested CLI artifacts and return appropriate exit code."""
    if getattr(args, "out", None):
        _write_clean_rows(args.out, result)
    if getattr(args, "quarantine", None):
        _write_quarantined_rows(args.quarantine, result)
    if getattr(args, "save_spec", None):
        result.spec.save(args.save_spec)
    if getattr(args, "report", None):
        _write_report(args.report, result)

    if result.report.missing_required_columns:
        missing = ", ".join(result.report.missing_required_columns)
        print(f"error: Missing required column(s): {missing}", file=sys.stderr)
        return 1

    print(
        f"Healed {result.report.clean_count} clean row(s), "
        f"{result.report.quarantined_count} quarantined row(s) "
        f"({result.report.data_rows_evaluated}/{result.report.total_rows_read} rows)."
    )

    max_ratio = getattr(args, "max_quarantine_ratio", None)
    evaluated = result.report.data_rows_evaluated
    if max_ratio is not None and evaluated > 0:
        ratio = result.report.quarantined_count / evaluated
        if ratio > max_ratio:
            print(
                f"error: Quarantine ratio {ratio:.4f} ({result.report.quarantined_count}/"
                f"{evaluated}) exceeds --max-quarantine-ratio {max_ratio}",
                file=sys.stderr,
            )
            return 1
    return 0


def _cmd_heal(args: argparse.Namespace) -> int:
    """Handle `tabheal heal` subcommand."""
    schema = _load_schema_file(args.schema)
    table = _ingest_for_cli(
        args.input,
        encoding=args.encoding,
        delimiter=args.delimiter,
        sheet=args.sheet,
    )
    result = heal(
        table,
        schema,
        fuzzy_threshold=args.fuzzy_threshold,
        date_order=args.date_order,
        drop_empty_rows=not args.keep_empty_rows,
    )
    return _emit_heal_outputs(args, result)


def _cmd_replay(args: argparse.Namespace) -> int:
    """Handle `tabheal replay` subcommand."""
    schema = _load_schema_file(args.schema) if args.schema else None
    result = replay(args.input, args.spec, schema=schema)
    return _emit_heal_outputs(args, result)


def _cmd_inspect(args: argparse.Namespace) -> int:
    """Handle `tabheal inspect` subcommand."""
    table = _ingest_for_cli(
        args.input,
        encoding=args.encoding,
        delimiter=args.delimiter,
        sheet=args.sheet,
    )
    detection = detect_header(table)
    footer_set = set(detection.footer_lines)
    sample_row_count = sum(
        1
        for row in table.rows[detection.header_row_index + 1 :]
        if row.source_line not in footer_set and any(c.strip() != "" for c in row.cells)
    )

    delim_display = repr(table.delimiter) if table.delimiter is not None else "none"
    sheet_display = table.sheet_name if table.sheet_name is not None else "none"

    print(f"Source: {table.source_path or args.input}")
    print(f"Encoding: {table.encoding}")
    print(f"Delimiter: {delim_display}")
    print(f"Sheet: {sheet_display}")
    print(f"Header line: {detection.header_source_line} (confidence: {detection.confidence})")
    print(f"Headers: {detection.headers}")
    print(f"Preamble lines: {detection.preamble_lines}")
    print(f"Footer lines: {detection.footer_lines}")
    print(f"Sample row count: {sample_row_count}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="tabheal",
        description="Dirty tabular sanitizer and schema healer with .heal.json replay.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    heal_parser = subparsers.add_parser(
        "heal",
        help="Ingest, detect headers, map columns, coerce values, and optionally save .heal.json.",
    )
    heal_parser.add_argument("input", help="Input CSV/TSV/delimited file or .xlsx workbook")
    heal_parser.add_argument("--schema", required=True, help="Path to target schema JSON file")
    heal_parser.add_argument("--out", help="Output path for clean rows (.csv or .json)")
    heal_parser.add_argument(
        "--quarantine", help="Output path for quarantined rows (.csv or .json)"
    )
    heal_parser.add_argument("--save-spec", help="Output path for deterministic .heal.json spec")
    heal_parser.add_argument("--report", help="Output path for JSON HealReport summary")
    heal_parser.add_argument(
        "--max-quarantine-ratio",
        type=_ratio_type,
        help="Exit with code 1 if quarantined/evaluated data rows exceeds this ratio (0.0 to 1.0)",
    )
    heal_parser.add_argument("--delimiter", help="Override delimiter (e.g. ',' or '\\t')")
    heal_parser.add_argument("--encoding", help="Override text encoding (e.g. utf-8, cp1252)")
    heal_parser.add_argument("--sheet", help="Worksheet name or 0-based index for .xlsx files")
    heal_parser.add_argument(
        "--date-order",
        choices=("auto", "mdy", "dmy", "ymd"),
        default="auto",
        help="Ambiguous numeric date order (default: auto)",
    )
    heal_parser.add_argument(
        "--fuzzy-threshold",
        type=float,
        default=0.78,
        help="Fuzzy column matching threshold in [0.0, 1.0] (default: 0.78)",
    )
    heal_parser.add_argument(
        "--keep-empty-rows",
        action="store_true",
        help="Do not drop blank rows between data rows",
    )

    replay_parser = subparsers.add_parser(
        "replay",
        help="Deterministically replay a saved .heal.json spec against a new input file.",
    )
    replay_parser.add_argument("input", help="Input CSV/TSV/delimited file or .xlsx workbook")
    replay_parser.add_argument("--spec", required=True, help="Path to saved .heal.json spec")
    replay_parser.add_argument(
        "--schema", help="Optional target schema JSON file overriding embedded spec schema"
    )
    replay_parser.add_argument("--out", help="Output path for clean rows (.csv or .json)")
    replay_parser.add_argument(
        "--quarantine", help="Output path for quarantined rows (.csv or .json)"
    )
    replay_parser.add_argument("--report", help="Output path for JSON HealReport summary")
    replay_parser.add_argument(
        "--max-quarantine-ratio",
        type=_ratio_type,
        help="Exit with code 1 if quarantined/evaluated data rows exceeds this ratio (0.0 to 1.0)",
    )

    inspect_parser = subparsers.add_parser(
        "inspect",
        help="Inspect encoding, delimiter, sheet, header row, preamble/footer, and sample count.",
    )
    inspect_parser.add_argument("input", help="Input CSV/TSV/delimited file or .xlsx workbook")
    inspect_parser.add_argument("--delimiter", help="Override delimiter")
    inspect_parser.add_argument("--encoding", help="Override text encoding")
    inspect_parser.add_argument("--sheet", help="Worksheet name or 0-based index for .xlsx files")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning exit code (0 on success, non-zero on error/fatal validation)."""
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    try:
        if args.command == "heal":
            return _cmd_heal(args)
        if args.command == "replay":
            return _cmd_replay(args)
        if args.command == "inspect":
            return _cmd_inspect(args)
        parser.print_help(sys.stderr)
        return 2
    except (FileNotFoundError, ValueError, TypeError, json.JSONDecodeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
