"""Shared opt-in gate for unstable qdo behavior."""

from __future__ import annotations

import os

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def experimental_enabled() -> bool:
    """Return whether the caller explicitly enabled experimental behavior."""
    return os.environ.get("QDO_EXPERIMENTAL", "").strip().lower() in _TRUTHY
