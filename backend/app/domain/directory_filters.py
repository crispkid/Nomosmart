from __future__ import annotations


from ldap_filter import Filter, ParseError

from app.core.errors import AppError


def _escapes_are_hex_encoded(value: str) -> bool:
    index = 0
    hexadecimal = frozenset("0123456789abcdefABCDEF")
    while index < len(value):
        if value[index] != "\\":
            index += 1
            continue
        if index + 2 >= len(value) or value[index + 1] not in hexadecimal or value[index + 2] not in hexadecimal:
            return False
        index += 3
    return True


def validate_directory_filter(value: str) -> str:
    normalized = value.strip()
    if len(normalized.encode("utf-8")) > 2048:
        raise AppError("directory_filter_too_long", "Directory filter exceeds 2048 UTF-8 bytes", status_code=422)
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        raise AppError("directory_filter_invalid", "Directory filter contains control characters", status_code=422)
    if not normalized:
        return ""
    if not _escapes_are_hex_encoded(normalized):
        raise AppError("directory_filter_invalid", "Directory filter contains an invalid escape", status_code=422)
    try:
        Filter.parse(normalized)
    except (ParseError, ValueError, TypeError) as exc:
        raise AppError("directory_filter_invalid", "Directory filter is not a valid RFC 4515 filter", status_code=422) from exc
    return normalized




def validate_configured_filter(field: str, value: str) -> str:
    """CHG-518 LDAP518-001: the user and group filters of a new identity configuration are non-empty,
    parenthesized RFC 4515 filters; searches join them as (&{filter}{extra}). Checked only when a
    candidate is staged, never when a stored configuration is read for sign-in or sync."""
    try:
        normalized = validate_directory_filter(value)
    except AppError as exc:
        raise AppError(exc.code, exc.message, status_code=422, details={"field": field}) from exc
    if not normalized.startswith("(") or not normalized.endswith(")"):
        raise AppError("directory_filter_invalid", "Directory filter must be a parenthesized RFC 4515 filter",
                       status_code=422, details={"field": field})
    return normalized
