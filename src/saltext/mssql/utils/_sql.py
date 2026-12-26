"""SQL result normalization and identifier quoting."""
from __future__ import annotations
import datetime
import decimal
from typing import Any

def quote_identifier(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("SQL identifier must be a non-empty string")
    return "[" + value.replace("]", "]]") + "]"

def json_safe(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def iter_rows(cursor, columns):
    """Normalize rows incrementally without keeping a second, raw result set."""
    for row in cursor:
        yield {name: json_safe(value) for name, value in zip(columns, row)}


def execute_query(connection, statement: str, parameters=()):
    cursor = connection.cursor()
    try:
        cursor.execute(statement, tuple(parameters))
        columns = [str(c[0]) for c in cursor.description] if cursor.description else []
        rows = list(iter_rows(cursor, columns)) if columns else []
        return {"rows": rows, "columns": columns, "rowcount": int(cursor.rowcount)}
    finally:
        cursor.close()
