"""LIKE/ILIKE pattern helpers. Use the patterns with a backslash escape character so user text matches literally."""
from __future__ import annotations


def escape_like(value: str) -> str:
    """Escape the LIKE wildcards and the escape character itself in user text."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def contains_pattern(value: str) -> str:
    """A pattern matching ``value`` anywhere, with wildcards in ``value`` taken literally."""
    return f"%{escape_like(value)}%"
