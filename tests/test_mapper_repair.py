"""Unit tests for tabheal.mapper and tabheal.repair."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from tabheal.mapper import MappingResult, map_columns, normalize_header_name
from tabheal.models import CellError, ColumnMapping, ColumnSpec, FieldType, TargetSchema
from tabheal.repair import coerce_value, is_null_like, repair_number_text


def test_normalize_header_name_variants() -> None:
    assert normalize_header_name("\ufeffFirst Name") == "first_name"
    assert normalize_header_name("Café-Total / USD") == "cafe_total_usd"
    assert normalize_header_name("Amount ($)") == "amount"
    assert normalize_header_name("  Order -- ID # ") == "order_id"
    assert normalize_header_name("E-Mail: Address!") == "e_mail_address"
    assert normalize_header_name("User's Email") == "users_email"
    assert normalize_header_name("   ---   ") == ""


def test_map_columns_tiers_and_priority() -> None:
    schema = TargetSchema(
        columns=(
            ColumnSpec(name="id", type=FieldType.INT),
            ColumnSpec(name="email", type=FieldType.STR, aliases=("Email Address", "e-mail")),
            ColumnSpec(name="amount", type=FieldType.DECIMAL, aliases=("Total ($)",)),
            ColumnSpec(name="first_name", type=FieldType.STR),
            ColumnSpec(name="notes", type=FieldType.STR, required=False),
        )
    )
    headers = ["Email", "email", "Total ($)", "name_first", "id", "extra_col"]
    result = map_columns(headers, schema)

    assert isinstance(result, MappingResult)
    by_target = {m.target_column: m for m in result.mappings}

    # Exact match on index 1 ("email") must beat normalized match on index 0 ("Email").
    assert by_target["email"].source_index == 1
    assert by_target["email"].match_kind == "exact"
    assert by_target["email"].confidence == 1.0

    assert by_target["amount"].source_index == 2
    assert by_target["amount"].match_kind == "alias"

    # Multi-token reordered header matched via fuzzy (SequenceMatcher + token Jaccard).
    assert by_target["first_name"].source_index == 3
    assert by_target["first_name"].match_kind == "fuzzy"
    assert by_target["first_name"].confidence >= 0.78

    assert by_target["id"].source_index == 4
    assert by_target["id"].match_kind == "exact"

    assert [m.source_index for m in result.mappings] == sorted(
        m.source_index for m in result.mappings
    )
    assert result.unmapped_source_headers == ["Email", "extra_col"]
    assert result.missing_required_columns == []


def test_map_columns_duplicate_headers_and_missing_required() -> None:
    schema = TargetSchema(
        columns=(
            ColumnSpec(name="order_id", type=FieldType.INT, required=True),
            ColumnSpec(name="customer_email", type=FieldType.STR, required=True),
            ColumnSpec(name="coupon", type=FieldType.STR, required=False),
        )
    )
    headers = ["Order ID", "Order ID", "unknown"]
    result = map_columns(headers, schema)

    assert len(result.mappings) == 1
    assert result.mappings[0].target_column == "order_id"
    assert result.mappings[0].source_index == 0
    assert result.mappings[0].match_kind == "normalized"
    assert result.unmapped_source_headers == ["Order ID", "unknown"]
    assert result.missing_required_columns == ["customer_email"]


def test_map_columns_preset_mappings_and_fuzzy_threshold() -> None:
    schema = TargetSchema(
        columns=(
            ColumnSpec(name="email", type=FieldType.STR),
            ColumnSpec(name="status", type=FieldType.STR, required=False),
        )
    )
    presets = [
        ColumnMapping(
            source_header="contact_box",
            target_column="email",
            source_index=1,
            match_kind="manual",
            confidence=1.0,
        ),
        ColumnMapping(
            source_header="nonexistent",
            target_column="unknown_target",
            source_index=0,
            match_kind="manual",
            confidence=1.0,
        ),
    ]
    # Header shifted from index 1 to index 0; preset still resolves cleanly.
    result = map_columns(["contact_box", "statuz"], schema, preset_mappings=presets)
    by_target = {m.target_column: m for m in result.mappings}

    assert by_target["email"].source_index == 0
    assert by_target["email"].match_kind == "manual"
    assert by_target["status"].match_kind == "fuzzy"

    strict_result = map_columns(
        ["contact_box", "statuz"],
        schema,
        fuzzy_threshold=0.95,
        preset_mappings=presets,
    )
    assert "status" not in {m.target_column for m in strict_result.mappings}
    assert strict_result.unmapped_source_headers == ["statuz"]


def test_map_columns_normalized_alias_and_typo_fuzzy() -> None:
    schema = TargetSchema(
        columns=(
            ColumnSpec(name="phone", type=FieldType.STR, aliases=("Phone Number",)),
            ColumnSpec(name="email", type=FieldType.STR),
        )
    )
    result = map_columns(["phone-number", "emial"], schema)
    by_target = {m.target_column: m for m in result.mappings}

    assert by_target["phone"].match_kind == "alias"
    assert by_target["email"].match_kind == "fuzzy"


@pytest.mark.parametrize(
    "token",
    ["", "  ", "\xa0", "na", "NA", "n/a", "N/A.", "#N/A", "null", "None", "NIL", "-", "--", "NaN"],
)
def test_is_null_like_defaults(token: str) -> None:
    assert is_null_like(token) is True


@pytest.mark.parametrize("token", ["0", "false", "unknown", "a-b", "N/A value"])
def test_is_null_like_non_nulls(token: str) -> None:
    assert is_null_like(token) is False


def test_is_null_like_custom_tokens() -> None:
    custom = frozenset({"missing", "tbd"})
    assert is_null_like(" TBD ", custom) is True
    assert is_null_like("N/A", custom) is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("$1,234.56", "1234.56"),
        ("USD 1,234.56", "1234.56"),
        ("  € 1.234,56 \xa0", "1234.56"),
        ("£99.95", "99.95"),
        ("₹1,20,000", "120000"),
        ("INR 1,20,000.50", "120000.50"),
        ("¥ 1,234", "1234"),
        ("CHF 1,234.50", "1234.50"),
        ("EUR 45,67", "45.67"),
        ("GBP (45.00)", "-45.00"),
        ("($45.00)", "-45.00"),
        ("(1.234,56)", "-1234.56"),
        ("( 1.234,56 € )", "-1234.56"),
        ("1.234.567,89", "1234567.89"),
        ("1\xa0234,56", "1234.56"),
        ("0,123", "0.123"),
        ("1,234", "1234"),
        ("- $45.00", "-45.00"),
        ("+45.00", "45.00"),
    ],
)
def test_repair_number_text(raw: str, expected: str) -> None:
    assert repair_number_text(raw) == expected


@pytest.mark.parametrize(
    ("raw", "allow_percent", "expected"),
    [
        ("12.5%", False, "12.5%"),
        ("(3.2%)", False, "-3.2%"),
        ("12.5%", True, "12.5"),
        ("-3.2%", True, "-3.2"),
        ("+0.5%", True, "0.5"),
        ("(3.2%)", True, "-3.2"),
        ("( 3.2 % )", True, "-3.2"),
        (" 12.5 % ", True, "12.5"),
        ("1,234.5%", True, "1234.5"),
        ("1.234,56%", True, "1234.56"),
        ("( 1.234,56 % )", True, "-1234.56"),
        ("(3.2)%", True, "-3.2"),
        ("12.5%%", True, "12.5%"),
        ("%", True, ""),
        ("(%)", True, "-"),
    ],
)
def test_repair_number_text_percent(raw: str, allow_percent: bool, expected: str) -> None:
    assert repair_number_text(raw, allow_percent=allow_percent) == expected


@pytest.mark.parametrize(
    ("raw", "field_type", "expected"),
    [
        ("12.5%", FieldType.FLOAT, 12.5),
        ("-3.2%", FieldType.FLOAT, -3.2),
        ("(3.2%)", FieldType.FLOAT, -3.2),
        ("12.5%", FieldType.DECIMAL, Decimal("12.5")),
        ("(3.2%)", FieldType.DECIMAL, Decimal("-3.2")),
        ("25%", FieldType.INT, 25),
    ],
)
def test_coerce_value_percent_opt_in(
    raw: str,
    field_type: FieldType,
    expected: int | float | Decimal,
) -> None:
    pct_spec = ColumnSpec(name="rate", type=field_type, allow_percent=True)
    assert coerce_value(raw, pct_spec, source_line=2, source_column="Rate") == (expected, None)

    default_spec = ColumnSpec(name="rate", type=field_type)
    val, err = coerce_value(raw, default_spec, source_line=2, source_column="Rate")
    assert val is None and err is not None and err.code == "coercion_error"


def test_coerce_value_str_and_null_default() -> None:
    spec_strip = ColumnSpec(name="name", type=FieldType.STR, strip=True)
    val, err = coerce_value("  Alice  ", spec_strip, source_line=2, source_column="Name")
    assert err is None
    assert val == "Alice"

    spec_raw = ColumnSpec(name="code", type=FieldType.STR, strip=False)
    val, err = coerce_value("  AB  ", spec_raw, source_line=2, source_column="Code")
    assert err is None
    assert val == "  AB  "

    val, err = coerce_value("   ", spec_raw, source_line=2, source_column="Code")
    assert err is None
    assert val == "   "

    spec_default = ColumnSpec(name="country", type=FieldType.STR, nullable=False, default="US")
    val, err = coerce_value("N/A", spec_default, source_line=3, source_column="Country")
    assert err is None
    assert val == "US"

    spec_nullable = ColumnSpec(name="note", type=FieldType.STR, nullable=True)
    val, err = coerce_value("null", spec_nullable, source_line=4, source_column="Note")
    assert err is None
    assert val is None

    spec_required = ColumnSpec(name="id", type=FieldType.INT, nullable=False)
    val, err = coerce_value("-", spec_required, source_line=5, source_column="ID")
    assert val is None
    assert isinstance(err, CellError)
    assert err.code == "null_value"
    assert err.column == "id"
    assert err.source_column == "ID"


def test_coerce_value_numeric_types_and_bounds() -> None:
    int_spec = ColumnSpec(name="qty", type=FieldType.INT, min_value=1, max_value=100)
    assert coerce_value("42", int_spec, source_line=2, source_column="Qty") == (42, None)
    assert coerce_value(42.0, int_spec, source_line=2, source_column="Qty") == (42, None)
    assert coerce_value("$1,00.00", int_spec, source_line=2, source_column="Qty") == (100, None)

    val, err = coerce_value("42.5", int_spec, source_line=2, source_column="Qty")
    assert val is None and err is not None and err.code == "coercion_error"

    val, err = coerce_value(True, int_spec, source_line=2, source_column="Qty")
    assert val is None and err is not None

    val, err = coerce_value("0", int_spec, source_line=2, source_column="Qty")
    assert val is None and err is not None and err.code == "range_error"

    val, err = coerce_value("101", int_spec, source_line=2, source_column="Qty")
    assert val is None and err is not None and err.code == "range_error"

    float_spec = ColumnSpec(name="score", type=FieldType.FLOAT)
    assert coerce_value("($45.50)", float_spec, source_line=2, source_column="Score") == (
        -45.5,
        None,
    )
    val, err = coerce_value("inf", float_spec, source_line=2, source_column="Score")
    assert val is None and err is not None
    val, err = coerce_value("192.168.1.1", float_spec, source_line=2, source_column="Score")
    assert val is None and err is not None

    dec_spec = ColumnSpec(name="price", type=FieldType.DECIMAL, min_value=0.1)
    assert coerce_value("₹1,20,000.75", dec_spec, source_line=2, source_column="Price") == (
        Decimal("120000.75"),
        None,
    )
    assert coerce_value("0.1", dec_spec, source_line=2, source_column="Price") == (
        Decimal("0.1"),
        None,
    )


def test_coerce_value_bool_and_allowed_values() -> None:
    bool_spec = ColumnSpec(name="active", type=FieldType.BOOL)
    for truthy in ("true", "YES", "y", "1", "on", "T", True, 1):
        assert coerce_value(truthy, bool_spec, source_line=2, source_column="Active") == (
            True,
            None,
        )
    for falsy in ("false", "No", "n", "0", "off", "F", False, 0):
        assert coerce_value(falsy, bool_spec, source_line=2, source_column="Active") == (
            False,
            None,
        )

    val, err = coerce_value("maybe", bool_spec, source_line=2, source_column="Active")
    assert val is None and err is not None

    enum_spec = ColumnSpec(
        name="tier",
        type=FieldType.STR,
        allowed_values=("free", "pro", "enterprise"),
    )
    assert coerce_value(" pro ", enum_spec, source_line=2, source_column="Tier") == ("pro", None)
    val, err = coerce_value("gold", enum_spec, source_line=2, source_column="Tier")
    assert val is None and err is not None and err.code == "allowed_values_error"


def test_coerce_value_dates_and_datetimes() -> None:
    date_spec = ColumnSpec(name="d", type=FieldType.DATE)
    dt_spec = ColumnSpec(name="ts", type=FieldType.DATETIME)

    # ISO dates and datetimes
    assert coerce_value("2026-04-04", date_spec, source_line=2, source_column="D") == (
        date(2026, 4, 4),
        None,
    )
    assert coerce_value("2026/04/04", date_spec, source_line=2, source_column="D") == (
        date(2026, 4, 4),
        None,
    )
    assert coerce_value("2026-04-04T15:30:00Z", dt_spec, source_line=2, source_column="TS") == (
        datetime(2026, 4, 4, 15, 30, 0, tzinfo=timezone.utc),
        None,
    )
    assert coerce_value("2026-04-04T15:30:00Z", date_spec, source_line=2, source_column="D") == (
        date(2026, 4, 4),
        None,
    )

    # Unambiguous auto resolution
    assert coerce_value(
        "25/04/2026", date_spec, source_line=2, source_column="D", date_order="auto"
    ) == (date(2026, 4, 25), None)
    assert coerce_value(
        "04/25/2026", date_spec, source_line=2, source_column="D", date_order="auto"
    ) == (date(2026, 4, 25), None)

    # Ambiguous resolution controlled by date_order
    assert coerce_value(
        "04/05/2026", date_spec, source_line=2, source_column="D", date_order="mdy"
    ) == (date(2026, 4, 5), None)
    assert coerce_value(
        "04/05/2026", date_spec, source_line=2, source_column="D", date_order="dmy"
    ) == (date(2026, 5, 4), None)
    assert coerce_value(
        "26/04/05", date_spec, source_line=2, source_column="D", date_order="ymd"
    ) == (date(2026, 4, 5), None)

    # Strict date_order rejects invalid month
    val, err = coerce_value(
        "25/04/2026", date_spec, source_line=2, source_column="D", date_order="mdy"
    )
    assert val is None and err is not None

    # Month names
    assert coerce_value("04-Apr-2026", date_spec, source_line=2, source_column="D") == (
        date(2026, 4, 4),
        None,
    )
    assert coerce_value("April 4, 2026", date_spec, source_line=2, source_column="D") == (
        date(2026, 4, 4),
        None,
    )
    assert coerce_value(
        "April 4, 2026 2:15 PM", dt_spec, source_line=2, source_column="TS"
    ) == (datetime(2026, 4, 4, 14, 15), None)

    # Native Python date/datetime objects
    assert coerce_value(
        datetime(2026, 4, 4, 9, 0), date_spec, source_line=2, source_column="D"
    ) == (date(2026, 4, 4), None)
    assert coerce_value(date(2026, 4, 4), dt_spec, source_line=2, source_column="TS") == (
        datetime(2026, 4, 4, 0, 0),
        None,
    )

    # Custom date_formats on ColumnSpec
    custom_spec = ColumnSpec(name="d", type=FieldType.DATE, date_formats=("%Y%m%d",))
    assert coerce_value("20260404", custom_spec, source_line=2, source_column="D") == (
        date(2026, 4, 4),
        None,
    )

    # Invalid calendar date
    val, err = coerce_value("2026-02-30", date_spec, source_line=2, source_column="D")
    assert val is None and err is not None
