"""Deterministic column mapping from source headers to TargetSchema columns."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from tabheal.models import ColumnMapping, TargetSchema

_SEPARATORS_RE = re.compile(r"[\s\-/\\_]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")


@dataclass(frozen=True, slots=True)
class MappingResult:
    """Result of mapping source headers to a TargetSchema."""

    mappings: list[ColumnMapping]
    unmapped_source_headers: list[str]
    missing_required_columns: list[str]


def normalize_header_name(name: str) -> str:
    """Normalize a header for comparison (lowercase, strip accents/punctuation, underscores)."""
    text = name.replace("\ufeff", "")
    # Decompose accents and strip combining marks.
    decomposed = unicodedata.normalize("NFKD", text)
    stripped_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    lowered = stripped_accents.lower()
    # Collapse spaces, hyphens, slashes, backslashes, and underscores to a single underscore.
    collapsed = _SEPARATORS_RE.sub("_", lowered)
    # Strip remaining punctuation while keeping word characters (letters, digits, underscore).
    cleaned = "".join(ch for ch in collapsed if ch == "_" or ch.isalnum())
    return _MULTI_UNDERSCORE_RE.sub("_", cleaned).strip("_")


def _fuzzy_similarity(norm_source: str, norm_target: str) -> float:
    """Compute bounded similarity in [0.0, 1.0] combining SequenceMatcher and token Jaccard."""
    if not norm_source or not norm_target:
        return 0.0
    if norm_source == norm_target:
        return 1.0

    seq_ratio = SequenceMatcher(None, norm_source, norm_target).ratio()
    src_tokens = [tok for tok in norm_source.split("_") if tok]
    tgt_tokens = [tok for tok in norm_target.split("_") if tok]
    if not src_tokens or not tgt_tokens:
        return seq_ratio

    src_set = set(src_tokens)
    tgt_set = set(tgt_tokens)
    jaccard = len(src_set & tgt_set) / len(src_set | tgt_set)
    sorted_seq = SequenceMatcher(
        None,
        " ".join(sorted(src_tokens)),
        " ".join(sorted(tgt_tokens)),
    ).ratio()

    # Keep single-token typos driven by character sequence, while letting multi-token
    # reordered headers benefit from token Jaccard + sorted-token SequenceMatcher.
    if len(src_tokens) == 1 and len(tgt_tokens) == 1:
        return seq_ratio

    token_score = 0.95 * (0.5 * sorted_seq + 0.5 * jaccard)
    return max(seq_ratio, token_score)


def map_columns(
    source_headers: Sequence[str],
    schema: TargetSchema,
    *,
    fuzzy_threshold: float = 0.78,
    preset_mappings: Sequence[ColumnMapping] | None = None,
) -> MappingResult:
    """Map source headers to TargetSchema columns deterministically."""
    if not 0.0 <= fuzzy_threshold <= 1.0:
        raise ValueError(f"fuzzy_threshold must be between 0.0 and 1.0, got {fuzzy_threshold!r}")

    source_list = list(source_headers)
    norm_sources = [normalize_header_name(h) for h in source_list]

    target_cols = list(schema.columns)
    valid_targets = {col.name for col in target_cols}
    norm_targets = {col.name: normalize_header_name(col.name) for col in target_cols}
    norm_aliases = {
        col.name: tuple(normalize_header_name(alias) for alias in col.aliases)
        for col in target_cols
    }

    mapped_src_indices: set[int] = set()
    mapped_targets: set[str] = set()
    mappings: list[ColumnMapping] = []

    def _claim(
        src_idx: int,
        target_name: str,
        match_kind: str,
        confidence: float,
    ) -> None:
        mapped_src_indices.add(src_idx)
        mapped_targets.add(target_name)
        mappings.append(
            ColumnMapping(
                source_header=source_list[src_idx],
                target_column=target_name,
                source_index=src_idx,
                match_kind=match_kind,
                confidence=confidence,
            )
        )

    # Tier 0: preset_mappings (exact index+header first, then header fallback if shifted).
    if preset_mappings:
        deferred_presets: list[ColumnMapping] = []
        for pm in preset_mappings:
            if pm.target_column not in valid_targets or pm.target_column in mapped_targets:
                continue
            if (
                0 <= pm.source_index < len(source_list)
                and pm.source_index not in mapped_src_indices
                and source_list[pm.source_index] == pm.source_header
            ):
                _claim(pm.source_index, pm.target_column, pm.match_kind, pm.confidence)
            else:
                deferred_presets.append(pm)

        for pm in deferred_presets:
            if pm.target_column not in valid_targets or pm.target_column in mapped_targets:
                continue
            for idx, src in enumerate(source_list):
                if idx not in mapped_src_indices and src == pm.source_header:
                    _claim(idx, pm.target_column, pm.match_kind, pm.confidence)
                    break

    # Tier 1: exact header name match.
    for idx, src in enumerate(source_list):
        if idx in mapped_src_indices:
            continue
        for col in target_cols:
            if col.name not in mapped_targets and src == col.name:
                _claim(idx, col.name, "exact", 1.0)
                break

    # Tier 2: normalized header name match.
    for idx, norm_src in enumerate(norm_sources):
        if idx in mapped_src_indices or not norm_src:
            continue
        for col in target_cols:
            if col.name not in mapped_targets and norm_src == norm_targets[col.name]:
                _claim(idx, col.name, "normalized", 0.95)
                break

    # Tier 3a: raw alias match.
    for idx, src in enumerate(source_list):
        if idx in mapped_src_indices:
            continue
        for col in target_cols:
            if col.name not in mapped_targets and src in col.aliases:
                _claim(idx, col.name, "alias", 0.95)
                break

    # Tier 3b: normalized alias match.
    for idx, norm_src in enumerate(norm_sources):
        if idx in mapped_src_indices or not norm_src:
            continue
        for col in target_cols:
            if col.name in mapped_targets:
                continue
            if any(norm_alias and norm_src == norm_alias for norm_alias in norm_aliases[col.name]):
                _claim(idx, col.name, "alias", 0.9)
                break

    # Tier 4: deterministic greedy 1-to-1 fuzzy match across remaining source/target pairs.
    candidates: list[tuple[float, int, int, str]] = []
    for src_idx, norm_src in enumerate(norm_sources):
        if src_idx in mapped_src_indices or not norm_src:
            continue
        for tgt_idx, col in enumerate(target_cols):
            if col.name in mapped_targets:
                continue
            best_score = _fuzzy_similarity(norm_src, norm_targets[col.name])
            for norm_alias in norm_aliases[col.name]:
                if norm_alias:
                    best_score = max(best_score, _fuzzy_similarity(norm_src, norm_alias))
            if best_score >= fuzzy_threshold:
                candidates.append((best_score, src_idx, tgt_idx, col.name))

    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    for score, src_idx, _tgt_idx, target_name in candidates:
        if src_idx in mapped_src_indices or target_name in mapped_targets:
            continue
        _claim(src_idx, target_name, "fuzzy", round(score, 4))

    mappings.sort(key=lambda m: m.source_index)
    unmapped_source_headers = [
        src for idx, src in enumerate(source_list) if idx not in mapped_src_indices
    ]
    missing_required_columns = [
        col.name for col in target_cols if col.required and col.name not in mapped_targets
    ]

    return MappingResult(
        mappings=mappings,
        unmapped_source_headers=unmapped_source_headers,
        missing_required_columns=missing_required_columns,
    )
