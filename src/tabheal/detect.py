"""Header row detection and trailing summary/footer row identification."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import zip_longest

from tabheal.ingest import RawTable
from tabheal.models import TargetSchema

_NULL_LIKE_TOKENS = frozenset({"", "na", "n/a", "null", "none", "nil", "nan", "-", "--"})

_CURRENCY_CHARS = "$€£¥₹"
_NUMERIC_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_DATE_RE = re.compile(
    r"^(?:"
    r"\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[T\s]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    r"|"
    r"\d{1,2}[-/]\d{1,2}[-/]\d{2,4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[APap][Mm])?)?"
    r"|"
    r"\d{1,2}[-\s][A-Za-z]{3,9}[-\s]\d{2,4}"
    r"|"
    r"[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}"
    r")$"
)

_FOOTER_EXACT_LABELS = frozenset(
    {
        "total",
        "totals",
        "grand total",
        "subtotal",
        "sub-total",
        "sub total",
        "sum",
        "summary",
        "net total",
        "overall total",
        "average",
        "avg",
        "count",
    }
)

_FOOTER_PREFIX_RE = re.compile(
    r"^(?:"
    r"(?:grand\s+total|sub[\s-]?total|net\s+total|overall\s+total|totals?)(?:\s*:|\s*\(|\s+(?:amount|count|value|sum|for)\b|$)"
    r"|"
    r"sum(?:\s*:|\s*\(|\s+of\b|$)"
    r"|"
    r"(?:notes?|sources?|disclaimers?|footnotes?)\s*:"
    r"|"
    r"(?:generated|exported|printed|created)(?:\s+on|\s+at|\s+by|\s*:)"
    r"|"
    r"end\s+of\s+(?:report|table|file|data)\b"
    r")"
)

_RULE_LINE_RE = re.compile(r"^[-=_~]{3,}$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class HeaderDetection:
    """Result of header and preamble/footer detection on a RawTable."""

    header_row_index: int
    header_source_line: int
    headers: list[str]
    preamble_lines: list[int]
    footer_lines: list[int]
    confidence: float


def _is_blank_row(cells: Sequence[str]) -> bool:
    """Return True if all cells in a row are empty or whitespace."""
    return all(cell.strip() == "" for cell in cells)


def _normalize_token(name: str) -> str:
    """Normalize a header or schema label for comparison."""
    lowered = name.strip().lower()
    collapsed = _NON_ALNUM_RE.sub("_", lowered)
    return collapsed.strip("_")


def _classify_cell(value: str) -> str:
    """Classify a single cell string as empty, numeric, date, or text."""
    stripped = value.strip()
    if stripped.lower() in _NULL_LIKE_TOKENS:
        return "empty"

    # Check numeric including accounting parentheses, currency prefixes, grouping commas, and %.
    num_candidate = stripped
    if num_candidate.startswith("(") and num_candidate.endswith(")"):
        num_candidate = num_candidate[1:-1].strip()
    num_candidate = num_candidate.lstrip(_CURRENCY_CHARS).rstrip("%").strip()
    num_candidate = num_candidate.lstrip(_CURRENCY_CHARS).strip()
    num_candidate = num_candidate.replace(",", "").replace(" ", "")
    if _NUMERIC_RE.match(num_candidate):
        return "numeric"

    if _DATE_RE.match(stripped):
        return "date"

    return "text"


def is_footer_row(cells: Sequence[str], expected_width: int) -> bool:
    """Return True if a trailing row looks like a total/summary/note row rather than data."""
    stripped = [c.strip() for c in cells]
    non_empty = [c for c in stripped if c != ""]
    if not non_empty:
        return False

    first = non_empty[0]
    first_lower = first.lower()
    first_clean = first_lower.rstrip(":").strip()

    if first.startswith("*"):
        return True

    if _RULE_LINE_RE.match(first):
        return True

    if first_clean in _FOOTER_EXACT_LABELS:
        return True

    if _FOOTER_PREFIX_RE.match(first_lower):
        return True

    if expected_width >= 3 and len(non_empty) == 1:
        return True

    if expected_width >= 2 and len(non_empty) == 1 and stripped[0] == "":
        return True

    return bool(expected_width >= 4 and len(non_empty) <= 2 and stripped[0] == "")


def _estimate_table_width(table: RawTable, candidate_indices: list[int]) -> int:
    """Estimate expected non-empty column width of the core table."""
    counts = [
        sum(1 for c in table.rows[idx].cells if c.strip() != "") for idx in candidate_indices
    ]
    multi_counts = Counter(w for w in counts if w >= 2)
    repeated = [w for w, freq in multi_counts.items() if freq >= 2]
    if repeated:
        return max(repeated)
    return max(counts) if counts else 1


def _non_text_ratio(cells: Sequence[str]) -> float:
    """Return fraction of non-empty cells in a row that look numeric or date."""
    non_empty = [c for c in cells if c.strip() != ""]
    if not non_empty:
        return 0.0
    non_text = sum(1 for c in non_empty if _classify_cell(c) in ("numeric", "date"))
    return non_text / len(non_empty)


def _header_cells(table: RawTable, last: int, header_rows: int) -> list[str]:
    if header_rows == 1:
        return list(table.rows[last].cells)
    if header_rows < 1 or header_rows > last + 1:
        raise ValueError("header_rows does not fit the saved header position")

    rows = table.rows[last + 1 - header_rows : last + 1]
    headers = []
    for column in zip_longest(*(row.cells for row in rows), fillvalue=""):
        parts: list[str] = []
        for cell in column:
            label = cell.strip()
            # Excel ingestion repeats the same label down vertically merged cells.
            if label and (not parts or parts[-1] != label):
                parts.append(label)
        headers.append(" ".join(parts))
    return headers


def detect_header(
    table: RawTable,
    schema: TargetSchema | None = None,
    *,
    max_scan_rows: int = 30,
    header_rows: int = 1,
) -> HeaderDetection:
    """Score consecutive header rows as one label per column, reporting the last header row."""
    if not isinstance(header_rows, int) or isinstance(header_rows, bool) or header_rows < 1:
        raise ValueError("header_rows must be a positive integer")
    if not table.rows:
        raise ValueError("Cannot detect header: table is empty")

    non_blank_indices = [
        idx for idx, row in enumerate(table.rows) if not _is_blank_row(row.cells)
    ]
    if not non_blank_indices:
        raise ValueError("Cannot detect header: table contains only blank rows")

    scan_limit = max(1, max_scan_rows)
    scan_indices = non_blank_indices[:scan_limit]
    ref_width = _estimate_table_width(table, scan_indices)

    schema_tokens: set[str] = set()
    if schema is not None:
        for col in schema.columns:
            norm_name = _normalize_token(col.name)
            if norm_name:
                schema_tokens.add(norm_name)
            for alias in col.aliases:
                norm_alias = _normalize_token(alias)
                if norm_alias:
                    schema_tokens.add(norm_alias)

    best_idx = -1
    best_headers: list[str] = []
    best_score = float("-inf")
    best_confidence = 0.0

    for start in scan_indices:
        idx = start + header_rows - 1
        if idx >= len(table.rows):
            break
        if header_rows > 1 and _is_blank_row(table.rows[idx].cells):
            continue
        cells = _header_cells(table, idx, header_rows)
        non_empty = [c.strip() for c in cells if c.strip() != ""]
        n_non_empty = len(non_empty)

        density = min(1.0, n_non_empty / max(1, ref_width))
        classes = [_classify_cell(c) for c in non_empty]
        text_count = sum(1 for kind in classes if kind == "text")
        text_ratio = text_count / n_non_empty
        if header_rows > 1:
            # A text prefix must not disguise a numeric data row as column labels.
            text_ratio = min(text_ratio, 1.0 - _non_text_ratio(table.rows[idx].cells))
        unique_ratio = len({c.lower() for c in non_empty}) / n_non_empty

        penalty = 0.0
        if ref_width >= 3 and n_non_empty <= 2 and n_non_empty < ref_width * 0.5:
            penalty += 0.45
        if n_non_empty == 2 and non_empty[0].endswith(":"):
            penalty += 0.35
        if n_non_empty >= 2 and unique_ratio < 0.6:
            penalty += 0.40

        below_indices = [j for j in non_blank_indices if j > idx][:5]
        if below_indices:
            immediate_ratio = _non_text_ratio(table.rows[below_indices[0]].cells)
            window_ratios = [_non_text_ratio(table.rows[j].cells) for j in below_indices]
            window_ratio = sum(window_ratios) / len(window_ratios)
            transition_score = (0.5 * immediate_ratio + 0.5 * window_ratio) * text_ratio
        else:
            transition_score = 0.0

        if header_rows > 1 and unique_ratio == 1.0:
            groups = [c.strip() for c in table.rows[start].cells if c.strip()]
            # A merged group splitting into unique labels is evidence even above dirty data.
            if len(set(groups)) < len(groups):
                transition_score = text_ratio

        schema_score = 0.0
        if schema is not None and schema.columns and schema_tokens:
            matched = sum(1 for c in non_empty if _normalize_token(c) in schema_tokens)
            schema_score = 0.5 * (matched / len(schema.columns)) + 0.5 * (matched / n_non_empty)

        base_quality = (
            0.35 * density
            + 0.25 * text_ratio
            + 0.15 * unique_ratio
            + 0.25 * transition_score
        )
        score = base_quality + (0.60 * schema_score if schema is not None else 0.0) - penalty
        score -= 1e-4 * idx

        if score > best_score:
            best_score = score
            best_idx = idx
            best_headers = cells
            conf = base_quality - (0.5 * penalty)
            if schema is not None and schema_score > 0:
                conf = max(conf, 0.45 * density + 0.55 * schema_score)
            best_confidence = round(max(0.0, min(1.0, conf)), 4)

    if best_idx < 0:
        raise ValueError("Cannot detect header: not enough rows for header_rows")
    header_row = table.rows[best_idx]
    header_non_empty = sum(1 for c in best_headers if c.strip() != "")
    expected_width = max(ref_width, header_non_empty)

    preamble_lines = [row.source_line for row in table.rows[: best_idx + 1 - header_rows]]

    footer_lines: list[int] = []
    for idx in range(len(table.rows) - 1, best_idx, -1):
        row = table.rows[idx]
        if _is_blank_row(row.cells):
            continue
        if is_footer_row(row.cells, expected_width):
            footer_lines.append(row.source_line)
        else:
            break
    footer_lines.sort()

    return HeaderDetection(
        header_row_index=best_idx,
        header_source_line=header_row.source_line,
        headers=best_headers,
        preamble_lines=preamble_lines,
        footer_lines=footer_lines,
        confidence=best_confidence,
    )
