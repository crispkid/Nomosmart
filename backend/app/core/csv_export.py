"""CSV export cells that spreadsheet programs open as text, never as formulas (CSV517-001)."""
from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable

# Characters that make Excel, LibreOffice and Google Sheets read a cell as a formula (OWASP CSV injection).
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_NUMBER = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?")


def spreadsheet_text(value: str) -> str:
    """Prefix a single quote when the text would start a formula; plain numbers such as "-3" stay."""
    if value.startswith(FORMULA_PREFIXES) and not _PLAIN_NUMBER.fullmatch(value):
        return "'" + value
    return value


def csv_row(values: Iterable[object]) -> str:
    """One CRLF-terminated CSV row; None is empty, text is made formula-safe, numbers stay numbers."""
    output = io.StringIO()
    csv.writer(output, lineterminator="\r\n").writerow(
        ["" if value is None else spreadsheet_text(value) if isinstance(value, str) else value for value in values]
    )
    return output.getvalue()
