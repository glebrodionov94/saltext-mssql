"""Guards for caller-supplied SQL. Never expose driver diagnostics or bound values."""

import datetime
import decimal
import re
import uuid
from contextlib import contextmanager, suppress

from saltext.mssql.utils._sql import json_safe


_SCALARS = (str, bytes, int, float, bool, datetime.date, datetime.time, decimal.Decimal, uuid.UUID)


def failure(kind, message):
    return {"result": False, "error_type": kind, "error": message}


def _invalid(statement, parameters, instance, database, timeout, statement_timeout):
    """Return a safe reason before opening an ODBC connection, or None."""
    if not isinstance(statement, str) or not statement.strip() or "\0" in statement:
        return "statement must be a non-empty SQL string without NUL."
    if not isinstance(instance, str) or not re.fullmatch(r"[A-Za-z0-9_$#]{1,16}", instance):
        return "Invalid local instance_name."
    if (
        not isinstance(database, str)
        or not database.strip()
        or "\0" in database
        or len(database) > 128
    ):
        return "Invalid database name."
    if parameters is not None and (
        not isinstance(parameters, (list, tuple))
        or any(v is not None and not isinstance(v, _SCALARS) for v in parameters)
    ):
        return "parameters must be a list or tuple of scalar values."
    for seconds in (timeout, statement_timeout):
        if type(seconds) is not int or not 1 <= seconds <= 86400:
            return "timeout and statement_timeout must be integers from 1 to 86400 seconds."
    return None


# A deliberately small syntax filter, not an authorization mechanism. No
# arbitrary expressions, string literals, comments, batches or remote sources.
_NAME = r"(?:[a-z_][a-z0-9_]{0,127}|\[[a-z_][a-z0-9_]{0,127}\])"
_VALUE = (
    rf"(?:{_NAME}|\?|[0-9]+|(?:db_name|user_name)\(\)|count\(\*\)"
    r"|cast\(\?\s+as\s+(?:int|bigint|bit)\))"
)
_FIELD = rf"{_VALUE}(?:\s+as\s+{_NAME})?"
_FILTER = rf"{_NAME}\s*(?:=|<>|!=|<=|>=|<|>)\s*(?:\?|[0-9]+)"
_SELECT = re.compile(
    rf"\s*select\s+(?:top\s+(?:[0-9]+|\([0-9]+\))\s+)?"
    rf"(?:\*|{_FIELD}(?:\s*,\s*{_FIELD})*)"
    rf"(?:\s+from\s+(?:{_NAME}\.)?{_NAME})?"
    rf"(?:\s+where\s+{_FILTER}(?:\s+and\s+{_FILTER})*)?"
    rf"(?:\s+order\s+by\s+{_NAME}(?:\s+(?:asc|desc))?)?"
    r"\s*(?:;\s*)?",
    re.ASCII | re.IGNORECASE,
)


# Ad hoc, parameter-free and separate from caller SQL. An EXECUTE AS inside a
# stored procedure would end at procedure return. Never restore the caller.
_SWITCH = "EXECUTE AS USER = 'saltext_mssql_reader' WITH NO REVERT"
_PROOF = """
SELECT DB_NAME(), USER_NAME()
FROM sys.database_principals AS p
WHERE p.principal_id = USER_ID() AND p.principal_id > 4
  AND p.type = 'S' AND p.authentication_type = 0
  AND NOT EXISTS (SELECT 1 FROM sys.user_token
                  WHERE principal_id IS NULL OR principal_id NOT IN (USER_ID(), 0))
  AND NOT EXISTS (SELECT 1 FROM sys.schemas WHERE principal_id = USER_ID())
  AND NOT EXISTS (SELECT 1 FROM sys.objects WHERE principal_id = USER_ID())
  AND NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE owning_principal_id = USER_ID())
  AND NOT EXISTS (
      SELECT 1 FROM sys.database_permissions AS g
      WHERE g.grantee_principal_id IN (USER_ID(), 0) AND g.state IN ('G', 'W')
        AND NOT (
            (g.state = 'G' AND g.class = 0 AND g.permission_name IN
                ('CONNECT', 'VIEW ANY COLUMN ENCRYPTION KEY DEFINITION',
                 'VIEW ANY COLUMN MASTER KEY DEFINITION'))
            OR (g.state = 'G' AND g.class = 1 AND g.permission_name = 'SELECT')
            OR (g.grantee_principal_id = 0 AND g.class = 1 AND g.major_id < 0)
        )
  )
"""


def _restrict(cursor, database):
    cursor.execute(_SWITCH)
    if cursor.nextset():
        return False
    cursor.execute(_PROOF)
    row = cursor.fetchone()
    return (
        row is not None
        and tuple(row) == (database, "saltext_mssql_reader")
        and not cursor.nextset()
    )


@contextmanager
def _closing(handle):
    """Keep the original SQLSTATE or interrupt if cleanup also fails."""
    try:
        yield handle
    except BaseException:
        with suppress(Exception):
            handle.close()
        raise
    else:
        handle.close()


def _cell(value, typed):
    if not typed:
        return json_safe(value)
    if isinstance(value, decimal.Decimal):
        return {"type": "decimal", "value": str(value)}
    if isinstance(value, bytes):
        return {"type": "binary", "value": value.hex()}
    return {"type": type(value).__name__, "value": json_safe(value)}


def run(connect, statement, parameters, instance, database, timeout, statement_timeout, *, read, typed=False):
    """Use a single short-lived session. Never replay a possibly committed write."""
    if type(typed) is not bool:
        return failure("InvalidInput", "typed must be boolean")
    reason = _invalid(statement, parameters, instance, database, timeout, statement_timeout)
    if reason:
        return failure("InvalidInput", reason)
    if read:
        if not _SELECT.fullmatch(statement):
            return failure("InvalidInput", "query() accepts simple SELECT statements only.")
        if statement.count("?") != len(parameters or ()):
            return failure("InvalidInput", "Expected one parameter per ? marker.")

    context_error = failure("ReadContextError", "Cannot verify the restricted SQL reader.")
    error = failure("ConnectionError", "Cannot open the SQL connection.")
    try:
        with _closing(connect(instance, timeout, database)) as conn:
            conn.timeout = statement_timeout
            actual_timeout = conn.timeout
            if type(actual_timeout) is not int or actual_timeout != statement_timeout:
                return failure("ConnectionError", "Cannot enforce the statement timeout.")
            # Changing manual commit mode can itself commit pending work.
            if not read and conn.autocommit is not True:
                return failure("ConnectionError", "Cannot verify autocommit for execute().")
            with _closing(conn.cursor()) as cursor:
                if read:
                    error = context_error
                    if not _restrict(cursor, database):
                        return context_error
                    # Check again in the caller batch in case the driver reconnects.
                    statement = (
                        "IF USER_NAME() = N'saltext_mssql_reader'\nBEGIN\n" + statement + "\nEND"
                    )
                error = failure("SQLError", "SQL failed. Verify the outcome before retrying.")
                cursor.execute(statement, tuple(parameters or ()))
                result = {"result": True}
                if read:
                    description = cursor.description
                    if not description:
                        return context_error
                    columns = [column[0] for column in description]
                    if (any(type(name) is not str for name in columns)
                            or len({name.casefold() for name in columns}) != len(columns)):
                        return failure("SQLError", "Use unique column aliases for query results.")
                    rows = [
                        {name: _cell(value, typed) for name, value in zip(columns, row, strict=True)}
                        for row in cursor
                    ]
                    result.update(columns=columns, rows=rows)
                count = cursor.rowcount
                if type(count) is not int or count < -1:
                    return error
                result["rowcount"] = count
                # ODBC can defer SQL errors until later result sets.
                while cursor.nextset():
                    if read:
                        return failure("SQLError", "Unexpected additional read result.")
                return result
    except Exception as exc:
        state = exc.args[0] if exc.args else None
        if isinstance(exc, TimeoutError) or state in ("HYT00", "HYT01", "S1T00"):
            return failure("Timeout", "ODBC timeout. Verify the outcome before retrying.")
        if state == "HY008":
            return failure("Cancelled", "ODBC cancelled. Verify the outcome before retrying.")
        return error
