"""Metadata field vocabulary and provenance — the shared read model.

Stored metadata fields may be plain scalars/lists or provenance-wrapped dicts
(``{value, source, confidence, ...}``). Both core readers and every output
renderer need the same field classifications and wrapper recognition, so these
concepts live in one leaf module instead of being repeated across metadata and
bundle operations.
"""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict, TypeGuard


class Provenance(TypedDict):
    """Metadata field shape written by deterministic capture operations."""

    value: Any
    source: str
    confidence: float
    written_at: NotRequired[str]
    author: NotRequired[str]
    session: NotRequired[str]


MACHINE_TABLE_FIELDS = frozenset({"row_count", "table_comment"})
MACHINE_COLUMN_FIELDS = frozenset(
    {
        "type",
        "nullable",
        "primary_key",
        "distinct_count",
        "null_count",
        "null_pct",
        "min_val",
        "max_val",
        "min_length",
        "max_length",
        "sample_values",
    }
)

# Refresh preserves these authored-policy fields while replacing live machine
# observations. Authorship of a value itself is determined by provenance, not
# by membership in these sets.
REFRESH_PRESERVED_TABLE_FIELDS = frozenset(
    {"table_description", "data_owner", "update_frequency", "notes"}
)
REFRESH_PRESERVED_COLUMN_FIELDS = frozenset({"description", "pii", "valid_values"})

DERIVED_COLUMN_FIELDS = frozenset({"valid_values", "temporal", "likely_sparse"})
IMPORTABLE_TABLE_FIELDS = REFRESH_PRESERVED_TABLE_FIELDS
SURFACEABLE_COLUMN_FIELDS = (
    "description",
    "valid_values",
    "pii",
    "temporal",
    "likely_sparse",
)
IMPORTABLE_COLUMN_FIELDS = frozenset(SURFACEABLE_COLUMN_FIELDS)
PII_REDACTED_COLUMN_FIELDS = frozenset({"sample_values", "min_val", "max_val", "valid_values"})


def is_provenance(value: object) -> TypeGuard[Provenance]:
    """Return whether *value* has the canonical captured-field shape."""
    return (
        isinstance(value, dict)
        and "value" in value
        and "source" in value
        and "confidence" in value
    )


def is_wrapped_field(value: object) -> TypeGuard[dict[str, Any]]:
    """Return whether *value* is readable as a legacy or current wrapper."""
    return isinstance(value, dict) and "value" in value and "source" in value


def unwrap_field(value: object) -> object | None:
    """Unwrap a stored metadata value to its plain form for read-back.

    * Provenance-wrapped values (``{value, source, confidence, ...}``) are
      unwrapped to their ``value``.
    * Placeholder strings (``<description>``), empty strings, and empty
      lists return ``None`` so callers can treat them as absent.
    """
    if is_wrapped_field(value):
        value = value.get("value")
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.startswith("<"):
            return None
        return stripped
    if isinstance(value, list) and not value:
        return None
    return value
