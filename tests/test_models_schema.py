"""Smoke and unit tests for tabheal.models and tabheal.schema."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel, Field

from tabheal import (
    ColumnMapping,
    ColumnSpec,
    FieldType,
    HealSpec,
    TargetSchema,
    normalize_schema,
)


def test_healspec_roundtrip(tmp_path: Path) -> None:
    schema = TargetSchema(
        name="Orders",
        columns=(
            ColumnSpec(name="order_id", type=FieldType.INT),
            ColumnSpec(name="amount", type=FieldType.DECIMAL, aliases=("total",)),
            ColumnSpec(name="tax_rate", type=FieldType.DECIMAL, allow_percent=True),
            ColumnSpec(name="paid_at", type=FieldType.DATE, required=False, nullable=True),
        ),
    )
    spec = HealSpec(
        encoding="utf-8-sig",
        delimiter=",",
        header_row_index=2,
        header_source_line=3,
        source_headers=("Order ID", "Total", "Paid Date"),
        mappings=(
            ColumnMapping("Order ID", "order_id", 0, "normalized", 1.0),
            ColumnMapping("Total", "amount", 1, "alias", 1.0),
            ColumnMapping("Paid Date", "paid_at", 2, "fuzzy", 0.85),
        ),
        schema=schema,
    )

    spec_path = tmp_path / "orders.heal.json"
    spec.save(spec_path)
    loaded = HealSpec.load(spec_path)

    assert loaded == spec
    assert loaded.to_json() == spec.to_json()


def test_normalize_schema_dict_and_columnspec() -> None:
    schema = normalize_schema(
        {
            "id": int,
            "price": {"type": "decimal", "aliases": ["amt"], "min_value": 0},
            "tax_rate": {"type": "float", "allow_percent": True},
            "note": str | None,
            "active": ColumnSpec(name="ignored_name", type=FieldType.BOOL, required=False),
        }
    )
    assert schema.column_names == ("id", "price", "tax_rate", "note", "active")
    assert schema.get("id").type == FieldType.INT
    assert schema.get("price").type == FieldType.DECIMAL
    assert schema.get("price").aliases == ("amt",)
    assert schema.get("tax_rate").allow_percent is True
    assert schema.get("price").allow_percent is False
    assert schema.get("note").nullable is True
    assert schema.get("note").required is False
    assert schema.get("active").name == "active"
    assert schema.get("active").type == FieldType.BOOL


def test_normalize_schema_dataclass() -> None:
    @dataclass
    class Customer:
        id: int
        email: str
        signup_date: dt.date | None = None
        balance: Decimal = field(default=Decimal("0.00"), metadata={"aliases": ["bal"]})

    schema = normalize_schema(Customer)
    assert schema.name == "Customer"
    assert schema.get("id").required is True
    assert schema.get("signup_date").nullable is True
    assert schema.get("signup_date").required is False
    assert schema.get("balance").type == FieldType.DECIMAL
    assert schema.get("balance").aliases == ("bal",)


def test_normalize_schema_pydantic() -> None:
    class Invoice(BaseModel):
        invoice_no: str = Field(alias="Invoice #")
        total: float
        issued_at: dt.datetime | None = None

    schema = normalize_schema(Invoice)
    assert schema.name == "Invoice"
    assert schema.get("invoice_no").aliases == ("Invoice #",)
    assert schema.get("total").type == FieldType.FLOAT
    assert schema.get("issued_at").type == FieldType.DATETIME
    assert schema.get("issued_at").nullable is True


def test_normalize_schema_invalid_raises() -> None:
    with pytest.raises(TypeError):
        normalize_schema(123)  # type: ignore[arg-type]
