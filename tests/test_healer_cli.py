"""End-to-end tests for tabheal SDK (Healer, heal, replay) and CLI."""

from __future__ import annotations

import csv
import datetime as dt
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from pydantic import BaseModel, Field

import tabheal
from tabheal import (
    Healer,
    HealSpec,
    heal,
    ingest_text,
    replay,
)
from tabheal.cli import main


def test_public_api_exports() -> None:
    expected = {
        "heal",
        "replay",
        "Healer",
        "normalize_schema",
        "TargetSchema",
        "ColumnSpec",
        "FieldType",
        "ColumnMapping",
        "HealSpec",
        "HealResult",
        "HealReport",
        "QuarantinedRow",
        "CellError",
        "ingest_file",
        "ingest_text",
        "detect_header",
        "map_columns",
        "coerce_value",
    }
    assert expected.issubset(set(tabheal.__all__))
    for name in expected:
        assert hasattr(tabheal, name)


def test_heal_messy_csv_and_replay_spec(tmp_path: Path) -> None:
    csv_path = tmp_path / "orders_jan.csv"
    csv_content = "\n".join(
        [
            "ACME Corp - Monthly Sales Export",
            "Generated on: 2026-01-31",
            "",
            "Order ID;Customer Name;Order Date;Amount Paid;Is Active;Notes",
            "1001;Alice Smith;15/01/2026;$1,234.50;yes;first order",
            "",
            "1002;Bob Jones;16/01/2026;(45.00);0;N/A",
            "bad_id;Carol Lee;not-a-date;99.99;true;invalid row",
            "1004;Dan White;18/01/2026;EUR 2.500,00;maybe;bad bool",
            "Total;;;3,689.50;;",
        ]
    )
    csv_path.write_bytes(b"\xef\xbb\xbf" + csv_content.encode("utf-8"))

    schema = {
        "order_id": "int",
        "customer_name": {"type": "str", "aliases": ["Customer"]},
        "order_date": "date",
        "amount": {"type": "decimal", "aliases": ["Amount Paid"]},
        "active": {"type": "bool", "aliases": ["Is Active"]},
        "notes": {"type": "str", "required": False, "nullable": True},
    }

    result = heal(csv_path, schema, date_order="dmy")

    assert result.ok is False
    assert result.report.total_rows_read == 10
    assert result.report.data_rows_evaluated == 4
    assert result.report.clean_count == 2
    assert result.report.quarantined_count == 2
    assert result.report.skipped_preamble_lines == (1, 2, 3)
    assert result.report.skipped_empty_lines == (6,)
    assert result.report.skipped_footer_lines == (10,)
    assert result.report.missing_required_columns == ()
    assert result.report.error_counts_by_column == {
        "order_id": 1,
        "order_date": 1,
        "active": 1,
    }

    assert result.clean_rows == [
        {
            "order_id": 1001,
            "customer_name": "Alice Smith",
            "order_date": dt.date(2026, 1, 15),
            "amount": Decimal("1234.50"),
            "active": True,
            "notes": "first order",
        },
        {
            "order_id": 1002,
            "customer_name": "Bob Jones",
            "order_date": dt.date(2026, 1, 16),
            "amount": Decimal("-45.00"),
            "active": False,
            "notes": None,
        },
    ]

    q1, q2 = result.quarantined_rows
    assert q1.source_line == 8
    assert q1.raw_row["Order ID"] == "bad_id"
    assert [e.column for e in q1.errors] == ["order_id", "order_date"]
    assert q2.source_line == 9
    assert [e.column for e in q2.errors] == ["active"]

    spec_path = tmp_path / "orders.heal.json"
    result.spec.save(spec_path)
    loaded_spec = HealSpec.load(spec_path)
    assert loaded_spec.encoding == "utf-8-sig"
    assert loaded_spec.delimiter == ";"
    assert loaded_spec.header_row_index == 3
    assert loaded_spec.header_source_line == 4
    assert loaded_spec.date_order == "dmy"

    # Replay against a clean February export with the exact same layout.
    feb_path = tmp_path / "orders_feb.csv"
    feb_content = "\n".join(
        [
            "ACME Corp - Monthly Sales Export",
            "Generated on: 2026-02-28",
            "",
            "Order ID;Customer Name;Order Date;Amount Paid;Is Active;Notes",
            "2001;Eva Green;02/02/2026;$500.00;true;-",
            "Total;;;500.00;;",
        ]
    )
    feb_path.write_bytes(b"\xef\xbb\xbf" + feb_content.encode("utf-8"))

    replayed = replay(feb_path, spec_path)
    assert replayed.ok is True
    assert replayed.clean_rows == [
        {
            "order_id": 2001,
            "customer_name": "Eva Green",
            "order_date": dt.date(2026, 2, 2),
            "amount": Decimal("500.00"),
            "active": True,
            "notes": None,
        }
    ]
    assert replayed.report.skipped_preamble_lines == (1, 2, 3)
    assert replayed.report.skipped_footer_lines == (6,)


def test_heal_with_dataclass_and_pydantic_schemas() -> None:
    @dataclass
    class LedgerRow:
        tx_id: int
        account: str
        amount: Decimal = field(metadata={"aliases": ["Value"], "min_value": 0})
        note: str | None = None

    class LedgerModel(BaseModel):
        tx_id: int = Field(alias="Transaction ID")
        account: str
        amount: float = Field(alias="Value")
        posted: bool = True

    raw = ingest_text(
        "Transaction ID,Account,Value,Posted\n"
        "10,Ops,$120.50,yes\n"
        "11,Sales,-5.00,no\n"
    )

    dc_res = heal(
        raw,
        LedgerRow,
        spec=HealSpec(
            header_row_index=0,
            header_source_line=1,
            mappings=(),
        ),
    )
    # Note: Transaction ID fuzzy/alias isn't on LedgerRow, so missing_required_columns triggers.
    assert dc_res.ok is False
    assert dc_res.report.missing_required_columns == ("tx_id",)

    pyd_res = Healer(LedgerModel).heal(raw)
    assert pyd_res.ok is True
    assert pyd_res.clean_rows == [
        {"tx_id": 10, "account": "Ops", "amount": 120.5, "posted": True},
        {"tx_id": 11, "account": "Sales", "amount": -5.0, "posted": False},
    ]

    # Dataclass with matching header and optional default
    raw_dc = ingest_text("tx_id,account,Value\n1,Core,$50.00\n2,Core,-10\n")
    dc_ok = heal(raw_dc, LedgerRow)
    assert dc_ok.report.clean_count == 1
    assert dc_ok.clean_rows == [
        {"tx_id": 1, "account": "Core", "amount": Decimal("50.00"), "note": None}
    ]
    assert dc_ok.quarantined_rows[0].source_line == 3
    assert dc_ok.quarantined_rows[0].errors[0].code == "range_error"


def test_heal_xlsx_merged_headers_and_replay(tmp_path: Path) -> None:
    wb = openpyxl.Workbook()
    ws_cover = wb.active
    ws_cover.title = "Cover"
    ws_cover["A1"] = "Workbook Cover"

    ws = wb.create_sheet("Transactions")
    ws.merge_cells("A1:D1")
    ws["A1"] = "Q1 Financial Report"
    ws["A2"] = "Confidential"

    ws.append(["Tx ID", "Customer", "Tx Date", "Total"])
    ws.append([101, "Alpha", dt.date(2026, 3, 1), "$400.00"])
    ws.append([102, "Beta", "2026-03-02", "oops"])
    ws.append(["Grand Total", None, None, 400])

    xlsx_path = tmp_path / "q1.xlsx"
    wb.save(xlsx_path)

    schema = {
        "tx_id": "int",
        "customer": "str",
        "tx_date": "date",
        "total": "decimal",
    }

    result = heal(xlsx_path, schema, sheet="Transactions")
    assert result.spec.encoding == "xlsx"
    assert result.spec.sheet_name == "Transactions"
    assert result.spec.header_source_line == 3
    assert result.report.skipped_preamble_lines == (1, 2)
    assert result.report.skipped_footer_lines == (6,)
    assert result.clean_rows == [
        {
            "tx_id": 101,
            "customer": "Alpha",
            "tx_date": dt.date(2026, 3, 1),
            "total": Decimal("400.00"),
        }
    ]
    assert len(result.quarantined_rows) == 1
    assert result.quarantined_rows[0].source_line == 5

    spec_path = tmp_path / "tx.heal.json"
    result.spec.save(spec_path)

    # Create Q2 workbook and replay without specifying sheet name explicitly.
    wb2 = openpyxl.Workbook()
    wb2.active.title = "Cover"
    ws2 = wb2.create_sheet("Transactions")
    ws2.merge_cells("A1:D1")
    ws2["A1"] = "Q2 Financial Report"
    ws2["A2"] = "Confidential"
    ws2.append(["Tx ID", "Customer", "Tx Date", "Total"])
    ws2.append([201, "Gamma", dt.date(2026, 4, 1), "$950.25"])
    ws2.append(["Grand Total", None, None, 950.25])
    q2_path = tmp_path / "q2.xlsx"
    wb2.save(q2_path)

    replayed = replay(q2_path, spec_path)
    assert replayed.ok is True
    assert replayed.clean_rows == [
        {
            "tx_id": 201,
            "customer": "Gamma",
            "tx_date": dt.date(2026, 4, 1),
            "total": Decimal("950.25"),
        }
    ]


def test_heal_sequence_of_mappings() -> None:
    rows: list[dict[str, Any]] = [
        {"User ID": "1", "Email": "a@example.com", "Signup": "2026-01-10"},
        {"User ID": "  ", "Email": ""},
        {"User ID": "bad", "Email": "b@example.com", "Signup": "2026-01-11"},
        {"User ID": 3, "Email": "c@example.com", "Signup": "N/A"},
    ]
    schema = {
        "user_id": "int",
        "email": "str",
        "signup": {"type": "date", "required": False, "nullable": True},
        "tier": {"type": "str", "required": False, "default": "free"},
    }

    res = heal(rows, schema)
    assert res.report.total_rows_read == 4
    assert res.report.skipped_empty_lines == (2,)
    assert res.report.data_rows_evaluated == 3
    assert res.clean_rows == [
        {
            "user_id": 1,
            "email": "a@example.com",
            "signup": dt.date(2026, 1, 10),
            "tier": "free",
        },
        {
            "user_id": 3,
            "email": "c@example.com",
            "signup": None,
            "tier": "free",
        },
    ]
    assert len(res.quarantined_rows) == 1
    assert res.quarantined_rows[0].source_line == 3


def test_heal_custom_null_tokens_and_drop_empty_false() -> None:
    table = ingest_text("id,name\n1,Alice\n,\n2,MISSING\n")
    schema = {"id": "int", "name": {"type": "str", "nullable": True}}
    spec = HealSpec(
        header_row_index=0,
        header_source_line=1,
        null_tokens=("", "missing"),
        drop_empty_rows=False,
    )
    res = heal(table, schema, spec=spec, drop_empty_rows=False)
    assert res.report.skipped_empty_lines == ()
    assert res.clean_rows == [
        {"id": 1, "name": "Alice"},
        {"id": 2, "name": None},
    ]
    assert len(res.quarantined_rows) == 1
    assert res.quarantined_rows[0].source_line == 3


def test_heal_validation_errors_on_bad_inputs() -> None:
    with pytest.raises(ValueError, match="date_order"):
        heal([{"id": 1}], {"id": "int"}, date_order="invalid")  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="Unsupported source type"):
        heal(12345, {"id": "int"})  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="Expected Mapping"):
        heal(["not-a-mapping"], {"id": "int"})  # type: ignore[list-item]

    with pytest.raises(ValueError, match="schema"):
        replay([{"id": 1}], HealSpec(schema=None))


def test_cli_heal_replay_and_inspect(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schema_path = tmp_path / "schema.json"
    schema_path.write_text(
        json.dumps(
            {
                "id": "int",
                "name": {"type": "str", "aliases": ["Full Name"]},
                "amount": {"type": "decimal", "aliases": ["Total"]},
                "joined": {"type": "date"},
            }
        ),
        encoding="utf-8",
    )

    input_csv = tmp_path / "dirty.csv"
    input_csv.write_text(
        "Monthly Report\n"
        "id|Full Name|Total|joined\n"
        "1|Alice|$100.50|25/12/2025\n"
        "2|Bob|bad_num|26/12/2025\n"
        "Total||100.50|\n",
        encoding="utf-8",
    )

    # 1. inspect
    rc_inspect = main(["inspect", str(input_csv)])
    assert rc_inspect == 0
    inspect_out = capsys.readouterr().out
    assert "Encoding: utf-8" in inspect_out
    assert "Delimiter: '|'" in inspect_out
    assert "Header line: 2" in inspect_out
    assert "Preamble lines: [1]" in inspect_out
    assert "Footer lines: [5]" in inspect_out
    assert "Sample row count: 2" in inspect_out

    # 2. heal with CSV outputs, spec, and report
    clean_csv = tmp_path / "clean.csv"
    bad_csv = tmp_path / "bad.csv"
    spec_file = tmp_path / "run.heal.json"
    report_file = tmp_path / "report.json"

    rc_heal = main(
        [
            "heal",
            str(input_csv),
            "--schema",
            str(schema_path),
            "--out",
            str(clean_csv),
            "--quarantine",
            str(bad_csv),
            "--save-spec",
            str(spec_file),
            "--report",
            str(report_file),
            "--date-order",
            "dmy",
        ]
    )
    assert rc_heal == 0
    capsys.readouterr()

    with clean_csv.open(encoding="utf-8", newline="") as f:
        clean_rows = list(csv.DictReader(f))
    assert clean_rows == [
        {"id": "1", "name": "Alice", "amount": "100.50", "joined": "2025-12-25"}
    ]

    with bad_csv.open(encoding="utf-8", newline="") as f:
        bad_rows = list(csv.DictReader(f))
    assert len(bad_rows) == 1
    assert bad_rows[0]["__source_line"] == "4"
    parsed_errors = json.loads(bad_rows[0]["__errors"])
    assert parsed_errors[0]["column"] == "amount"

    report_data = json.loads(report_file.read_text(encoding="utf-8"))
    assert report_data["clean_count"] == 1
    assert report_data["quarantined_count"] == 1
    assert report_data["skipped_preamble_lines"] == [1]
    assert report_data["skipped_footer_lines"] == [5]

    # 3. replay into JSON outputs
    next_csv = tmp_path / "next.csv"
    next_csv.write_text(
        "Monthly Report\n"
        "id|Full Name|Total|joined\n"
        "10|Cara|$250.00|01/02/2026\n",
        encoding="utf-8",
    )
    clean_json = tmp_path / "clean.json"
    bad_json = tmp_path / "bad.json"

    rc_replay = main(
        [
            "replay",
            str(next_csv),
            "--spec",
            str(spec_file),
            "--out",
            str(clean_json),
            "--quarantine",
            str(bad_json),
        ]
    )
    assert rc_replay == 0
    assert json.loads(clean_json.read_text(encoding="utf-8")) == [
        {"id": 10, "name": "Cara", "amount": "250.00", "joined": "2026-02-01"}
    ]
    assert json.loads(bad_json.read_text(encoding="utf-8")) == []


def test_cli_xlsx_sheet_and_error_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wb = openpyxl.Workbook()
    wb.active.title = "First"
    ws2 = wb.create_sheet("Second")
    ws2.append(["id", "name"])
    ws2.append([1, "Ok"])
    xlsx_path = tmp_path / "multi.xlsx"
    wb.save(xlsx_path)

    # Inspect second sheet by 0-based index
    rc_idx = main(["inspect", str(xlsx_path), "--sheet", "1"])
    assert rc_idx == 0
    assert "Sheet: Second" in capsys.readouterr().out

    # Missing required column triggers non-zero exit code and populates report
    schema_path = tmp_path / "strict_schema.json"
    schema_path.write_text(json.dumps({"id": "int", "required_col": "str"}), encoding="utf-8")
    report_path = tmp_path / "missing_report.json"

    rc_missing = main(
        [
            "heal",
            str(xlsx_path),
            "--schema",
            str(schema_path),
            "--sheet",
            "Second",
            "--report",
            str(report_path),
        ]
    )
    assert rc_missing == 1
    assert "Missing required column(s): required_col" in capsys.readouterr().err
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["missing_required_columns"] == ["required_col"]

    # Nonexistent file and bad CLI flags
    assert main(["inspect", str(tmp_path / "missing.csv")]) == 1
    capsys.readouterr()
    assert main(["unknown-cmd"]) == 2
    capsys.readouterr()


def test_cli_dry_run_skips_writes_for_heal_and_replay(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schema_path = tmp_path / "schema.json"
    schema_path.write_text(json.dumps({"id": "int", "amount": "decimal"}), encoding="utf-8")
    input_csv = tmp_path / "in.csv"
    input_csv.write_text("id,amount\n1,5\n2,bad\n", encoding="utf-8")
    spec_path = tmp_path / "spec.heal.json"
    heal_args = ["heal", str(input_csv), "--schema", str(schema_path)]
    assert main([*heal_args, "--save-spec", str(spec_path)]) == 0
    capsys.readouterr()

    out_path = tmp_path / "clean.csv"
    new_spec = tmp_path / "new.heal.json"
    code = main([*heal_args, "--dry-run", "--out", str(out_path), "--save-spec", str(new_spec)])
    summary = json.loads(capsys.readouterr().out)
    assert code == 0
    assert summary["dry_run"] is True
    assert summary["report"]["clean_count"] == 1
    assert summary["report"]["quarantined_count"] == 1
    assert {m["target_column"] for m in summary["mappings"]} == {"id", "amount"}
    assert not out_path.exists()
    assert not new_spec.exists()

    replay_args = ["replay", str(input_csv), "--spec", str(spec_path), "--dry-run"]
    assert main([*replay_args, "--out", str(out_path)]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert not out_path.exists()
