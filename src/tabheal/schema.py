"""Schema normalization utilities supporting dicts, dataclasses, and optional Pydantic v2."""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections.abc import Mapping
from decimal import Decimal
from types import UnionType
from typing import Annotated, Any, Union, get_args, get_origin, get_type_hints

from tabheal.models import ColumnSpec, FieldType, TargetSchema

_PY_TYPE_TO_FIELD_TYPE: dict[type[Any], FieldType] = {
    str: FieldType.STR,
    int: FieldType.INT,
    float: FieldType.FLOAT,
    Decimal: FieldType.DECIMAL,
    bool: FieldType.BOOL,
    dt.date: FieldType.DATE,
    dt.datetime: FieldType.DATETIME,
}


def _unwrap_annotation(annotation: Any) -> tuple[Any, bool]:
    """Unwrap Optional/Union/Annotated annotations and return (base_type, is_nullable)."""
    is_nullable = False
    current = annotation

    while True:
        origin = get_origin(current)
        if origin is Annotated:
            args = get_args(current)
            current = args[0] if args else str
            continue
        if origin is Union or origin is UnionType:
            args = get_args(current)
            non_none = [arg for arg in args if arg is not type(None)]
            if len(non_none) < len(args):
                is_nullable = True
            if len(non_none) == 1:
                current = non_none[0]
                continue
        break

    return current, is_nullable


def _annotation_to_field_type(annotation: Any) -> tuple[FieldType, bool]:
    """Map a Python type annotation to (FieldType, is_nullable)."""
    base, is_nullable = _unwrap_annotation(annotation)
    if base in _PY_TYPE_TO_FIELD_TYPE:
        return _PY_TYPE_TO_FIELD_TYPE[base], is_nullable
    if isinstance(base, str):
        return FieldType.coerce(base), is_nullable
    return FieldType.STR, is_nullable


def _column_from_mapping_entry(name: str, spec: Any) -> ColumnSpec:
    """Convert a dict/mapping schema entry into a ColumnSpec."""
    if isinstance(spec, ColumnSpec):
        return spec if spec.name == name else dataclasses.replace(spec, name=name)

    if isinstance(spec, FieldType):
        return ColumnSpec(name=name, type=spec)

    if isinstance(spec, str):
        return ColumnSpec(name=name, type=FieldType.coerce(spec))

    if isinstance(spec, type) or get_origin(spec) is not None:
        ftype, is_nullable = _annotation_to_field_type(spec)
        return ColumnSpec(
            name=name,
            type=ftype,
            required=not is_nullable,
            nullable=is_nullable,
        )

    if isinstance(spec, Mapping):
        raw_type = spec.get("type", FieldType.STR)
        ftype = (
            raw_type
            if isinstance(raw_type, FieldType)
            else _annotation_to_field_type(raw_type)[0]
            if isinstance(raw_type, type) or get_origin(raw_type) is not None
            else FieldType.coerce(raw_type)
        )
        aliases = tuple(str(a) for a in spec.get("aliases", ()))
        date_formats = tuple(str(f) for f in spec.get("date_formats", ()))
        allowed = spec.get("allowed_values")
        return ColumnSpec(
            name=name,
            type=ftype,
            required=bool(spec.get("required", True)),
            nullable=bool(spec.get("nullable", False)),
            default=spec.get("default"),
            aliases=aliases,
            strip=bool(spec.get("strip", True)),
            date_formats=date_formats,
            min_value=spec.get("min_value"),
            max_value=spec.get("max_value"),
            allowed_values=tuple(allowed) if allowed is not None else None,
            allow_percent=bool(spec.get("allow_percent", False)),
        )

    raise TypeError(f"Unsupported column specification for {name!r}: {spec!r}")


def _from_dataclass(cls: type[Any]) -> TargetSchema:
    """Build a TargetSchema from a Python dataclass type."""
    try:
        hints = get_type_hints(cls)
    except Exception:
        hints = {}

    columns: list[ColumnSpec] = []
    for f in dataclasses.fields(cls):
        annotation = hints.get(f.name, f.type)
        ftype, is_nullable = _annotation_to_field_type(annotation)

        has_default = f.default is not dataclasses.MISSING
        has_factory = f.default_factory is not dataclasses.MISSING
        default_val = f.default if has_default else None
        if has_factory:
            default_val = f.default_factory()

        meta = f.metadata or {}
        aliases = tuple(str(a) for a in meta.get("aliases", ()))
        date_formats = tuple(str(fmt) for fmt in meta.get("date_formats", ()))
        allowed = meta.get("allowed_values")

        required = meta.get("required", not (has_default or has_factory or is_nullable))
        nullable = meta.get("nullable", is_nullable or default_val is None and has_default)

        columns.append(
            ColumnSpec(
                name=f.name,
                type=ftype,
                required=bool(required),
                nullable=bool(nullable),
                default=default_val,
                aliases=aliases,
                strip=bool(meta.get("strip", True)),
                date_formats=date_formats,
                min_value=meta.get("min_value"),
                max_value=meta.get("max_value"),
                allowed_values=tuple(allowed) if allowed is not None else None,
                allow_percent=bool(meta.get("allow_percent", False)),
            )
        )

    return TargetSchema(columns=tuple(columns), name=cls.__name__)


def _is_pydantic_v2_model(schema: Any) -> bool:
    """Check lazily whether schema is a Pydantic v2 BaseModel subclass."""
    if not isinstance(schema, type):
        return False
    try:
        from pydantic import BaseModel  # type: ignore[import-not-found]
    except ImportError:
        return False
    return issubclass(schema, BaseModel)


def _from_pydantic_model(model_cls: type[Any]) -> TargetSchema:
    """Build a TargetSchema from a Pydantic v2 BaseModel subclass."""
    from pydantic_core import PydanticUndefined  # type: ignore[import-not-found]

    columns: list[ColumnSpec] = []
    for name, field_info in model_cls.model_fields.items():
        ftype, is_nullable = _annotation_to_field_type(field_info.annotation)
        is_required = bool(field_info.is_required())
        default_val = None if field_info.default is PydanticUndefined else field_info.default

        aliases: list[str] = []
        if field_info.alias:
            aliases.append(str(field_info.alias))
        if field_info.validation_alias and isinstance(field_info.validation_alias, str):
            aliases.append(field_info.validation_alias)

        extra = (
            field_info.json_schema_extra
            if isinstance(field_info.json_schema_extra, dict)
            else {}
        )
        if "aliases" in extra:
            aliases.extend(str(a) for a in extra["aliases"])

        # Deduplicate aliases while preserving order
        deduped_aliases = tuple(dict.fromkeys(aliases))

        columns.append(
            ColumnSpec(
                name=name,
                type=ftype,
                required=is_required,
                nullable=is_nullable or (not is_required and default_val is None),
                default=default_val,
                aliases=deduped_aliases,
                allow_percent=bool(extra.get("allow_percent", False)),
            )
        )

    return TargetSchema(columns=tuple(columns), name=model_cls.__name__)


def normalize_schema(schema: TargetSchema | Mapping[str, Any] | type[Any]) -> TargetSchema:
    """Normalize a TargetSchema, mapping, dataclass, or Pydantic v2 model into TargetSchema."""
    if isinstance(schema, TargetSchema):
        return schema

    if isinstance(schema, Mapping):
        if "columns" in schema and isinstance(schema["columns"], (list, tuple)):
            return TargetSchema.from_dict(dict(schema))
        cols = tuple(_column_from_mapping_entry(str(k), v) for k, v in schema.items())
        return TargetSchema(columns=cols)

    if dataclasses.is_dataclass(schema) and isinstance(schema, type):
        return _from_dataclass(schema)

    if _is_pydantic_v2_model(schema):
        return _from_pydantic_model(schema)

    raise TypeError(
        f"Unsupported schema type {type(schema).__name__!r}; "
        "expected TargetSchema, dict/Mapping, dataclass class, or Pydantic BaseModel subclass"
    )
