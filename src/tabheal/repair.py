"""Cell-level sanitization and typed coercion utilities for tabheal."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from tabheal.models import CellError, ColumnSpec, FieldType

DEFAULT_NULL_TOKENS: frozenset[str] = frozenset(
    {
        "",
        "na",
        "n/a",
        "n/a.",
        "#n/a",
        "null",
        "none",
        "nil",
        "-",
        "--",
        "nan",
    }
)

_CURRENCY_SYMBOL_RE = re.compile(r"[$€£₹¥]")
_CURRENCY_CODE_RE = re.compile(r"(?<![A-Za-z])(?:CHF|USD|EUR|INR|GBP)(?![A-Za-z])", re.IGNORECASE)
_SPACE_GROUPED_RE = re.compile(r"^\d{1,3}(?:[\s\xa0\u202f\u2009]\d{3})+(?:[.,]\d+)?$")
_WHITESPACE_RE = re.compile(r"[\s\xa0\u202f\u2009]+")

_US_THOUSANDS_SINGLE_COMMA_RE = re.compile(r"^[1-9]\d{0,2},\d{3}$")
_US_THOUSANDS_MULTI_COMMA_RE = re.compile(r"^[1-9]\d{0,2}(?:,\d{3}){2,}$")
_INDIAN_GROUPING_RE = re.compile(r"^[1-9]\d?(?:,\d{2})*,\d{3}$")
_EU_THOUSANDS_MULTI_DOT_RE = re.compile(r"^[1-9]\d{0,2}(?:\.\d{3}){2,}$")
_EU_GROUPED_WITH_DEC_RE = re.compile(r"^[1-9]\d{0,2}(?:\.\d{3})+,\d+$")
_US_GROUPED_WITH_DEC_RE = re.compile(r"^[1-9]\d{0,2}(?:,\d{3})+\.\d+$")
_INDIAN_GROUPED_WITH_DEC_RE = re.compile(r"^[1-9]\d?(?:,\d{2})*,\d{3}\.\d+$")

_TRUE_BOOL_TOKENS: frozenset[str] = frozenset({"true", "t", "yes", "y", "1", "on"})
_FALSE_BOOL_TOKENS: frozenset[str] = frozenset({"false", "f", "no", "n", "0", "off"})

_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_NUMERIC_DATE_RE = re.compile(r"^(\d{1,4})([/.\-])(\d{1,2})\2(\d{1,4})(?:[T\s]+(.+))?$")
_DMY_MONTH_RE = re.compile(
    r"^(\d{1,2})[\s\-/]+([A-Za-z]+)[\s\-/,]+(\d{2,4})(?:[T\s]+(.+))?$"
)
_MDY_MONTH_RE = re.compile(
    r"^([A-Za-z]+)\s+(\d{1,2})(?:,?\s+|\s+)(\d{2,4})(?:[T\s]+(.+))?$"
)
_YMD_MONTH_RE = re.compile(
    r"^(\d{4})[\s\-/]+([A-Za-z]+)[\s\-/]+(\d{1,2})(?:[T\s]+(.+))?$"
)
_TIME_RE = re.compile(
    r"^(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?"
    r"(?:\s*(AM|PM))?"
    r"(?:\s*(Z|[+-]\d{2}:?\d{2}))?$",
    re.IGNORECASE,
)


def is_null_like(value: str, null_tokens: frozenset[str] = DEFAULT_NULL_TOKENS) -> bool:
    """Return True if value is a missing/null sentinel (e.g. '', 'N/A', 'null', '-', 'NaN')."""
    if value is None:
        return True
    cleaned = str(value).strip().lower()
    if null_tokens is DEFAULT_NULL_TOKENS:
        return cleaned in DEFAULT_NULL_TOKENS
    normalized = {token.strip().lower() for token in null_tokens}
    return cleaned in normalized


def _normalize_number_separators(body: str) -> str:
    """Normalize grouping and decimal separators in an unsigned numeric body string."""
    if _SPACE_GROUPED_RE.fullmatch(body):
        body = _WHITESPACE_RE.sub("", body)

    has_comma = "," in body
    has_dot = "." in body

    if has_comma and has_dot:
        last_comma = body.rfind(",")
        last_dot = body.rfind(".")
        if last_comma > last_dot:
            dot_count = body.count(".")
            comma_count = body.count(",")
            if comma_count == 1 and (dot_count == 1 or _EU_GROUPED_WITH_DEC_RE.fullmatch(body)):
                return body.replace(".", "").replace(",", ".")
            return body
        comma_count = body.count(",")
        dot_count = body.count(".")
        if dot_count == 1 and (
            comma_count == 1
            or _US_GROUPED_WITH_DEC_RE.fullmatch(body)
            or _INDIAN_GROUPED_WITH_DEC_RE.fullmatch(body)
        ):
            return body.replace(",", "")
        return body

    if has_comma:
        comma_count = body.count(",")
        if comma_count == 1:
            if _US_THOUSANDS_SINGLE_COMMA_RE.fullmatch(body):
                return body.replace(",", "")
            return body.replace(",", ".")
        if _US_THOUSANDS_MULTI_COMMA_RE.fullmatch(body) or _INDIAN_GROUPING_RE.fullmatch(body):
            return body.replace(",", "")
        return body

    if has_dot and body.count(".") > 1 and _EU_THOUSANDS_MULTI_DOT_RE.fullmatch(body):
        return body.replace(".", "")

    return body


def repair_number_text(value: str, *, allow_percent: bool = False) -> str:
    """Strip currency symbols, grouping separators, and accounting parens from number text."""
    text = value.strip()
    if not text:
        return ""

    text = _CURRENCY_SYMBOL_RE.sub("", text)
    text = _CURRENCY_CODE_RE.sub("", text)
    text = text.strip()

    percent_stripped = False
    if allow_percent and text.endswith("%"):
        text = text[:-1].strip()
        percent_stripped = True

    negative = False
    if len(text) >= 2 and text.startswith("(") and text.endswith(")"):
        inner = text[1:-1].strip()
        if inner:
            negative = True
            text = inner

    if allow_percent and not percent_stripped and text.endswith("%"):
        text = text[:-1].strip()

    if text.startswith("-"):
        negative = True
        text = text[1:].strip()
    elif text.startswith("+"):
        text = text[1:].strip()

    if not text:
        return "-" if negative else ""

    normalized = _normalize_number_separators(text)
    return f"-{normalized}" if negative else normalized


def _expand_two_digit_year(year: int) -> int:
    """Expand a 2-digit year using Python strptime %y convention (00-68 -> 20xx, 69-99 -> 19xx)."""
    return 2000 + year if year <= 68 else 1900 + year


def _parse_time_part(
    time_str: str,
) -> tuple[int, int, int, int, timezone | None] | None:
    """Parse time suffix into (hour, minute, second, microsecond, tzinfo) or return None."""
    match = _TIME_RE.fullmatch(time_str.strip())
    if not match:
        return None

    hour = int(match.group(1))
    minute = int(match.group(2))
    second = int(match.group(3)) if match.group(3) is not None else 0
    frac = match.group(4)
    ampm = match.group(5)
    tz_raw = match.group(6)

    microsecond = int((frac + "000000")[:6]) if frac is not None else 0

    if ampm is not None:
        if not 1 <= hour <= 12:
            return None
        ampm_upper = ampm.upper()
        if ampm_upper == "AM":
            if hour == 12:
                hour = 0
        elif hour != 12:
            hour += 12

    tzinfo: timezone | None = None
    if tz_raw is not None:
        if tz_raw.upper() == "Z":
            tzinfo = timezone.utc
        else:
            sign = 1 if tz_raw[0] == "+" else -1
            digits = tz_raw[1:].replace(":", "")
            tz_hours = int(digits[:2])
            tz_mins = int(digits[2:4])
            if tz_hours > 23 or tz_mins > 59:
                return None
            tzinfo = timezone(sign * timedelta(hours=tz_hours, minutes=tz_mins))

    return hour, minute, second, microsecond, tzinfo


def _build_datetime(
    year: int,
    month: int,
    day: int,
    time_str: str | None,
) -> datetime | None:
    """Construct a datetime if date and optional time components are valid."""
    if time_str is None:
        try:
            return datetime(year, month, day)
        except ValueError:
            return None

    parsed_time = _parse_time_part(time_str)
    if parsed_time is None:
        return None
    hour, minute, second, microsecond, tzinfo = parsed_time
    try:
        return datetime(year, month, day, hour, minute, second, microsecond, tzinfo=tzinfo)
    except ValueError:
        return None


def _parse_iso_datetime(text: str) -> datetime | None:
    """Parse ISO 8601 date or datetime strings, including trailing 'Z' on Python 3.10."""
    # Restrict ISO parsing to strings with YYYY-MM-DD prefix so non-ISO formats stay on their paths.
    if not re.match(r"^\d{4}-\d{2}-\d{2}(?:$|[T\s])", text):
        return None
    candidate = text
    if candidate.endswith(("Z", "z")):
        candidate = f"{candidate[:-1]}+00:00"
    try:
        return datetime.fromisoformat(candidate)
    except ValueError:
        return None


def _parse_month_name_datetime(text: str) -> datetime | None:
    """Parse date/datetime strings containing English month names or abbreviations."""
    m = _DMY_MONTH_RE.fullmatch(text)
    if m:
        day = int(m.group(1))
        month = _MONTH_MAP.get(m.group(2).lower())
        year_str = m.group(3)
        year = int(year_str) if len(year_str) == 4 else _expand_two_digit_year(int(year_str))
        if month is not None:
            return _build_datetime(year, month, day, m.group(4))

    m = _MDY_MONTH_RE.fullmatch(text)
    if m:
        month = _MONTH_MAP.get(m.group(1).lower())
        day = int(m.group(2))
        year_str = m.group(3)
        year = int(year_str) if len(year_str) == 4 else _expand_two_digit_year(int(year_str))
        if month is not None:
            return _build_datetime(year, month, day, m.group(4))

    m = _YMD_MONTH_RE.fullmatch(text)
    if m:
        year = int(m.group(1))
        month = _MONTH_MAP.get(m.group(2).lower())
        day = int(m.group(3))
        if month is not None:
            return _build_datetime(year, month, day, m.group(4))

    return None


def _parse_numeric_datetime(
    text: str,
    date_order: Literal["auto", "mdy", "dmy", "ymd"],
) -> datetime | None:
    """Parse separated numeric date/datetime strings respecting date_order."""
    m = _NUMERIC_DATE_RE.fullmatch(text)
    if not m:
        return None

    p1_raw, sep, p2_raw, p3_raw, time_str = m.groups()
    p1, p2, p3 = int(p1_raw), int(p2_raw), int(p3_raw)

    if len(p1_raw) == 4:
        # Four-digit leading year (e.g. YYYY/MM/DD or YYYY-MM-DD HH:MM).
        return _build_datetime(p1, p2, p3, time_str)

    if len(p3_raw) == 4:
        year = p3
        if date_order == "mdy":
            month, day = p1, p2
        elif date_order == "dmy":
            day, month = p1, p2
        elif date_order == "auto":
            if p1 > 12 and p2 <= 12:
                day, month = p1, p2
            elif p2 > 12 and p1 <= 12:
                month, day = p1, p2
            elif sep == ".":
                day, month = p1, p2
            else:
                month, day = p1, p2
        else:
            # date_order == "ymd" with trailing 4-digit year: disambiguate only if unambiguous.
            if p1 > 12 and p2 <= 12:
                day, month = p1, p2
            elif p2 > 12 and p1 <= 12:
                month, day = p1, p2
            else:
                return None
        return _build_datetime(year, month, day, time_str)

    if len(p1_raw) == 2 and len(p3_raw) == 2:
        if date_order == "ymd":
            return _build_datetime(_expand_two_digit_year(p1), p2, p3, time_str)
        if date_order == "mdy":
            return _build_datetime(_expand_two_digit_year(p3), p1, p2, time_str)
        if date_order == "dmy":
            return _build_datetime(_expand_two_digit_year(p3), p2, p1, time_str)
        # auto with 2-digit year
        year = _expand_two_digit_year(p3)
        if p1 > 12 and p2 <= 12:
            return _build_datetime(year, p2, p1, time_str)
        if p2 > 12 and p1 <= 12:
            return _build_datetime(year, p1, p2, time_str)
        if sep == ".":
            return _build_datetime(year, p2, p1, time_str)
        return _build_datetime(year, p1, p2, time_str)

    return None


def _coerce_date_or_datetime(
    raw_value: Any,
    spec: ColumnSpec,
    date_order: Literal["auto", "mdy", "dmy", "ymd"],
) -> date | datetime | None:
    """Coerce a non-null raw value to date or datetime, or return None on failure."""
    target_is_date = spec.type == FieldType.DATE

    if isinstance(raw_value, datetime):
        return raw_value.date() if target_is_date else raw_value
    if isinstance(raw_value, date):
        if target_is_date:
            return raw_value
        return datetime(raw_value.year, raw_value.month, raw_value.day)
    if not isinstance(raw_value, str):
        return None

    text = raw_value.strip()
    if not text:
        return None

    for fmt in spec.date_formats:
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.date() if target_is_date else parsed
        except ValueError:
            continue

    parsed_dt = (
        _parse_iso_datetime(text)
        or _parse_month_name_datetime(text)
        or _parse_numeric_datetime(text, date_order)
    )
    if parsed_dt is None:
        return None
    return parsed_dt.date() if target_is_date else parsed_dt


def _make_error(
    spec: ColumnSpec,
    source_column: str,
    raw_value: Any,
    reason: str,
    code: str = "coercion_error",
) -> CellError:
    """Build a structured CellError for a ColumnSpec."""
    return CellError(
        column=spec.name,
        source_column=source_column,
        raw_value=raw_value,
        expected_type=spec.type,
        reason=reason,
        code=code,
    )


def _coerce_int(raw_value: Any, text: str | None, *, allow_percent: bool = False) -> int | None:
    """Coerce value to int without silent precision loss, or return None."""
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, int):
        return raw_value
    if isinstance(raw_value, float):
        if math.isnan(raw_value) or math.isinf(raw_value) or not raw_value.is_integer():
            return None
        return int(raw_value)
    if isinstance(raw_value, Decimal):
        if not raw_value.is_finite() or raw_value != raw_value.to_integral_value():
            return None
        return int(raw_value)
    if text is None:
        return None

    cleaned = repair_number_text(text, allow_percent=allow_percent)
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        pass
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec != dec.to_integral_value():
        return None
    return int(dec)


def _coerce_float(
    raw_value: Any, text: str | None, *, allow_percent: bool = False
) -> float | None:
    """Coerce value to finite float, or return None."""
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, (int, float, Decimal)):
        val = float(raw_value)
        return None if (math.isnan(val) or math.isinf(val)) else val
    if text is None:
        return None

    cleaned = repair_number_text(text, allow_percent=allow_percent)
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if math.isnan(val) or math.isinf(val):
        return None
    return val


def _coerce_decimal(
    raw_value: Any, text: str | None, *, allow_percent: bool = False
) -> Decimal | None:
    """Coerce value to finite Decimal, or return None."""
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, Decimal):
        return raw_value if raw_value.is_finite() else None
    if isinstance(raw_value, int):
        return Decimal(raw_value)
    if isinstance(raw_value, float):
        if math.isnan(raw_value) or math.isinf(raw_value):
            return None
        return Decimal(str(raw_value))
    if text is None:
        return None

    cleaned = repair_number_text(text, allow_percent=allow_percent)
    if not cleaned:
        return None
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _coerce_bool(raw_value: Any, text: str | None) -> bool | None:
    """Coerce value to bool from native bool, 0/1, or standard boolean tokens."""
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, int):
        if raw_value == 1:
            return True
        if raw_value == 0:
            return False
        return None
    if isinstance(raw_value, float):
        if raw_value == 1.0:
            return True
        if raw_value == 0.0:
            return False
        return None
    if text is None:
        return None

    low = text.strip().lower()
    if low in _TRUE_BOOL_TOKENS:
        return True
    if low in _FALSE_BOOL_TOKENS:
        return False
    return None


def coerce_value(
    raw_value: Any,
    spec: ColumnSpec,
    *,
    source_line: int,
    source_column: str,
    date_order: Literal["auto", "mdy", "dmy", "ymd"] = "auto",
) -> tuple[Any, CellError | None]:
    """Sanitize and coerce a cell against ColumnSpec; return (value, None) or (None, CellError)."""
    _ = source_line
    if date_order not in ("auto", "mdy", "dmy", "ymd"):
        raise ValueError(f"Unsupported date_order {date_order!r}")

    is_missing = False
    if raw_value is None or (isinstance(raw_value, float) and math.isnan(raw_value)):
        is_missing = True
    elif isinstance(raw_value, str):
        preserve_whitespace_str = (
            spec.type == FieldType.STR
            and not spec.strip
            and raw_value != ""
            and raw_value.strip() == ""
        )
        if not preserve_whitespace_str and is_null_like(raw_value):
            is_missing = True

    if is_missing:
        if spec.default is not None:
            return spec.default, None
        if spec.nullable:
            return None, None
        return None, _make_error(
            spec,
            source_column,
            raw_value,
            f"Missing value in non-nullable column {spec.name!r}",
            code="null_value",
        )

    text: str | None = None
    if isinstance(raw_value, str):
        text = raw_value.strip() if spec.strip else raw_value

    value: Any
    if spec.type == FieldType.STR:
        if text is not None:
            value = text
        else:
            rendered = str(raw_value)
            value = rendered.strip() if spec.strip else rendered
    elif spec.type == FieldType.INT:
        value = _coerce_int(raw_value, text, allow_percent=spec.allow_percent)
    elif spec.type == FieldType.FLOAT:
        value = _coerce_float(raw_value, text, allow_percent=spec.allow_percent)
    elif spec.type == FieldType.DECIMAL:
        value = _coerce_decimal(raw_value, text, allow_percent=spec.allow_percent)
    elif spec.type == FieldType.BOOL:
        value = _coerce_bool(raw_value, text)
    elif spec.type in (FieldType.DATE, FieldType.DATETIME):
        value = _coerce_date_or_datetime(raw_value, spec, date_order)
    else:  # pragma: no cover - exhaustive over FieldType
        return None, _make_error(
            spec,
            source_column,
            raw_value,
            f"Unsupported target type {spec.type!r}",
        )

    if value is None:
        return None, _make_error(
            spec,
            source_column,
            raw_value,
            f"Cannot coerce {raw_value!r} to {spec.type.value}",
        )

    if spec.type in (FieldType.INT, FieldType.FLOAT, FieldType.DECIMAL):
        if spec.min_value is not None:
            min_bound = (
                Decimal(str(spec.min_value)) if isinstance(value, Decimal) else spec.min_value
            )
            if value < min_bound:
                return None, _make_error(
                    spec,
                    source_column,
                    raw_value,
                    f"Value {value!r} is below minimum {spec.min_value!r}",
                    code="range_error",
                )
        if spec.max_value is not None:
            max_bound = (
                Decimal(str(spec.max_value)) if isinstance(value, Decimal) else spec.max_value
            )
            if value > max_bound:
                return None, _make_error(
                    spec,
                    source_column,
                    raw_value,
                    f"Value {value!r} exceeds maximum {spec.max_value!r}",
                    code="range_error",
                )

    if spec.allowed_values is not None and value not in spec.allowed_values:
        return None, _make_error(
            spec,
            source_column,
            raw_value,
            f"Value {value!r} is not in allowed values {spec.allowed_values!r}",
            code="allowed_values_error",
        )

    return value, None
