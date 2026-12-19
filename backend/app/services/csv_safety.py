"""Neutralise spreadsheet formula injection in exported CSV cells.

A cell whose first non-whitespace character is one of = + - @ is treated as a
formula by Excel, LibreOffice Calc and Google Sheets. Device-reported names,
versions and board strings, and operator-supplied free text (justifications,
audit detail), reach CSV exports verbatim, so any such value is prefixed with a
single quote to force text interpretation. Benign values are returned
unchanged. See OWASP "CSV Injection".
"""

_TRIGGERS = ("=", "+", "-", "@")
_LEAD = "\t\r\n\x00 "


def csv_safe(value) -> str:
    """Return a CSV-safe string representation of ``value``."""
    if value is None:
        return ""
    s = str(value)
    if s and s.lstrip(_LEAD)[:1] in _TRIGGERS:
        return "'" + s
    return s


def safe_row(values) -> list[str]:
    """Apply :func:`csv_safe` to each cell of a data row."""
    return [csv_safe(v) for v in values]
