"""Tests for tabheal.adapters (heal_bytes, pandas/polars DataFrame adapters)."""

from __future__ import annotations

import io
import sys
import types
from decimal import Decimal
from typing import Any

import openpyxl
import pytest

import tabheal
from tabheal import (
    ColumnSpec,
    FieldType,
    HealResult,
    TargetSchema,
    heal_bytes,
    quarantine_to_pandas,
    quarantine_to_polars,
    to_pandas,
    to_polars,
)


def _make_orders_schema() -> TargetSchema:
    return TargetSchema(
        columns=(
            ColumnSpec("order_id", FieldType.INT, aliases=("id", "Order ID")),
            ColumnSpec("customer", FieldType.STR, aliases=("name", "Customer Name")),
            ColumnSpec("amount", FieldType.DECIMAL, aliases=("total", "Order Amount")),
        )
    )


def test_adapter_exports_and_version() -> None:
    expected = {
        "heal_bytes",
        "to_pandas",
        "quarantine_to_pandas",
        "to_polars",
        "quarantine_to_polars",
    }
    assert expected.issubset(set(tabheal.__all__))
    for name in expected:
        assert hasattr(tabheal, name)
    assert tabheal.__version__ == "0.2.0"


def test_heal_bytes_cp1252_csv() -> None:
    # Smart quotes (\x93, \x94) and Euro sign (\x80) are invalid UTF-8 and valid CP1252.
    payload = (
        b"ACME Export\n"
        b"id,customer,amount\n"
        b'1,\x93Alice\x94,"\x80 1.234,56"\n'
        b"bad_id,Bob,10.00\n"
    )
    result = heal_bytes(payload, _make_orders_schema(), filename="orders.csv")

    assert result.spec.encoding == "cp1252"
    assert result.spec.delimiter == ","
    assert result.spec.source_headers == ("id", "customer", "amount")
    assert result.clean_rows == [
        {
            "order_id": 1,
            "customer": "\u201cAlice\u201d",
            "amount": Decimal("1234.56"),
        }
    ]
    assert len(result.quarantined_rows) == 1
    qrow = result.quarantined_rows[0]
    assert qrow.source_line == 4
    assert qrow.raw_row == {"id": "bad_id", "customer": "Bob", "amount": "10.00"}
    assert qrow.errors[0].column == "order_id"


def test_heal_bytes_utf8_bom_csv() -> None:
    csv_text = "Order ID;Customer Name;Order Amount\n10;René Dupont;45,50\n11;Clara;100,00\n"
    payload = csv_text.encode("utf-8-sig")

    result = heal_bytes(payload, _make_orders_schema())

    assert result.ok is True
    assert result.spec.encoding == "utf-8-sig"
    assert result.spec.delimiter == ";"
    assert result.clean_rows == [
        {"order_id": 10, "customer": "René Dupont", "amount": Decimal("45.50")},
        {"order_id": 11, "customer": "Clara", "amount": Decimal("100.00")},
    ]


def test_heal_bytes_xlsx_merged_headers() -> None:
    wb = openpyxl.Workbook()
    ws_summary = wb.active
    ws_summary.title = "Summary"
    ws_summary["A1"] = "Cover"

    ws = wb.create_sheet("Orders")
    ws["A1"] = "Monthly Sales Report"
    ws["A2"] = "id"
    ws.merge_cells("A2:A3")
    ws["B2"] = "Customer Info"
    ws.merge_cells("B2:C2")
    ws["B3"] = "Customer Name"
    ws["C3"] = "Order Amount"

    ws.append([101, "Alice", "$1,250.00"])
    ws.append([102, "Bob", "not_a_number"])
    ws.append(["Total", "", "$1,250.00"])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    xlsx_bytes = buf.getvalue()

    result = heal_bytes(
        xlsx_bytes,
        _make_orders_schema(),
        filename="upload.xlsx",
        sheet="Orders",
    )
    assert result.spec.encoding == "xlsx"
    assert result.spec.sheet_name == "Orders"
    assert result.clean_rows == [
        {"order_id": 101, "customer": "Alice", "amount": Decimal("1250.00")}
    ]
    assert len(result.quarantined_rows) == 1
    assert result.quarantined_rows[0].source_line == 5
    assert result.report.skipped_footer_lines == (6,)

    # Also verify signature fallback when filename is omitted (e.g. raw webhook bytes).
    result_no_name = heal_bytes(xlsx_bytes, _make_orders_schema(), sheet=1)
    assert result_no_name.spec.encoding == "xlsx"
    assert result_no_name.clean_rows == result.clean_rows


def test_heal_bytes_rejects_non_bytes() -> None:
    with pytest.raises(TypeError, match="Expected bytes or bytearray"):
        heal_bytes("id,name\n1,Alice\n", _make_orders_schema())  # type: ignore[arg-type]


def _sample_result() -> HealResult:
    payload = b"id,customer,amount\n1,Alice,12.50\nbad,Bob,oops\n"
    return heal_bytes(payload, _make_orders_schema(), filename="sample.csv")


def test_pandas_adapters_missing_dependency_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pandas", None)
    result = _sample_result()
    expected = "Install pandas extra: pip install 'tabheal\\[pandas\\]'"

    with pytest.raises(ImportError, match=expected):
        to_pandas(result)

    with pytest.raises(ImportError, match=expected):
        quarantine_to_pandas(result)


def test_polars_adapters_missing_dependency_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "polars", None)
    result = _sample_result()
    expected = "Install polars extra: pip install 'tabheal\\[polars\\]'"

    with pytest.raises(ImportError, match=expected):
        to_polars(result)

    with pytest.raises(ImportError, match=expected):
        quarantine_to_polars(result)


def test_pandas_and_polars_dataframe_adapters_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakePandasDF:
        def __init__(self, data: list[dict[str, Any]]) -> None:
            self.data = data

    class FakePolarsDF:
        def __init__(self, data: list[dict[str, Any]]) -> None:
            self.data = data

    monkeypatch.setitem(sys.modules, "pandas", types.SimpleNamespace(DataFrame=FakePandasDF))
    monkeypatch.setitem(sys.modules, "polars", types.SimpleNamespace(DataFrame=FakePolarsDF))

    result = _sample_result()

    pd_clean = to_pandas(result)
    assert isinstance(pd_clean, FakePandasDF)
    assert pd_clean.data == result.clean_rows

    pl_clean = to_polars(result)
    assert isinstance(pl_clean, FakePolarsDF)
    assert pl_clean.data == result.clean_rows

    pd_quarantine = quarantine_to_pandas(result)
    assert isinstance(pd_quarantine, FakePandasDF)
    assert len(pd_quarantine.data) == 1
    q_rec = pd_quarantine.data[0]
    assert q_rec["__source_line"] == 3
    assert q_rec["id"] == "bad"
    assert q_rec["customer"] == "Bob"
    assert q_rec["amount"] == "oops"
    assert len(q_rec["__errors"]) == 2
    assert {e["column"] for e in q_rec["__errors"]} == {"order_id", "amount"}

    pl_quarantine = quarantine_to_polars(result)
    assert isinstance(pl_quarantine, FakePolarsDF)
    assert pl_quarantine.data == pd_quarantine.data


def test_quarantine_adapters_empty_quarantine(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeDF:
        def __init__(self, data: list[dict[str, Any]]) -> None:
            self.data = data

    monkeypatch.setitem(sys.modules, "pandas", types.SimpleNamespace(DataFrame=FakeDF))
    monkeypatch.setitem(sys.modules, "polars", types.SimpleNamespace(DataFrame=FakeDF))

    ok_result = heal_bytes(b"id,customer,amount\n1,Alice,12.50\n", _make_orders_schema())
    assert ok_result.ok is True
    assert quarantine_to_pandas(ok_result).data == []
    assert quarantine_to_polars(ok_result).data == []
