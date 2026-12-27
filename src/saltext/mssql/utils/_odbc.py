"""Narrow pyodbc interface: never forward provider text to Salt callers."""

import re


class ODBCError(RuntimeError):
    """An ODBC operation failed; the outcome of a write may be unknown."""

    classification = None

    def __str__(self):
        # Keep the optional SQLSTATE available to consumers, not in log messages.
        return self.args[-1] if self.args else ""


# Only the primary SQL Server diagnostic, never matching numbers in echoed SQL.
_NATIVE = re.compile(r"\(([0-9]{3,5})\) \(SQL(?:ExecDirectW?|Execute|Fetch|MoreResults)\)(?:; |\Z)")
_DENIED = {"229", "230", "262", "297", "300", "916", "15247"}


def _classification(operation, args):
    if operation not in ("statement", "row fetch", "next result") or len(args) != 2:
        return None
    state, diagnostic = args
    if type(state) is not str or state != "42000" or type(diagnostic) is not str:
        return None
    if not re.match(
        r"\[42000\] \[Microsoft\]\[ODBC Driver 1[78] for SQL Server\]\[SQL Server\]", diagnostic
    ):
        return None
    matches = _NATIVE.findall(diagnostic)
    if len(matches) == 1:
        if matches[0] == "21028":
            return "replication_not_installed"
        if matches[0] in _DENIED:
            return "permission_denied"
    return None


def _failure(operation, exc):
    message = f"ODBC {operation} failed"
    state = exc.args[0] if exc.args else None
    if type(state) is str and state in ("HYT00", "HYT01", "S1T00", "HY008", "08001"):
        return ODBCError(state, message)
    error = ODBCError(message)
    error.classification = _classification(operation, exc.args)
    return error


def _call(operation, function, *args, **kwargs):
    # Provider messages can contain SQL, credentials or entire connection strings.
    # Raise outside the handler so no raw provider exception is chained.
    try:
        return function(*args, **kwargs)
    except Exception as exc:
        error = _failure(operation, exc)
    raise error


def installed_drivers(provider):
    return _call("driver enumeration", provider.drivers)


def open_connection(provider, connection_string, timeout):
    return _Connection(
        _call("connection", provider.connect, connection_string, timeout=timeout, autocommit=True)
    )


class _Handle:
    def __init__(self, handle):
        self._handle = handle

    def close(self):
        _call("close", self._handle.close)


class _Connection(_Handle):
    @property
    def timeout(self):
        return _call("timeout read", getattr, self._handle, "timeout")

    @timeout.setter
    def timeout(self, value):
        _call("timeout update", setattr, self._handle, "timeout", value)

    @property
    def autocommit(self):
        return _call("autocommit read", getattr, self._handle, "autocommit")

    @autocommit.setter
    def autocommit(self, value):
        _call("autocommit update", setattr, self._handle, "autocommit", value)

    def cursor(self):
        return _Cursor(_call("cursor creation", self._handle.cursor))

    def commit(self):
        _call("commit", self._handle.commit)

    def rollback(self):
        _call("rollback", self._handle.rollback)


class _Cursor(_Handle):
    @property
    def description(self):
        return _call("metadata read", getattr, self._handle, "description")

    @property
    def rowcount(self):
        return _call("row count", getattr, self._handle, "rowcount")

    def execute(self, statement, *params):
        _call("statement", self._handle.execute, statement, *params)
        return self

    def fetchone(self):
        return _call("row fetch", self._handle.fetchone)

    def fetchmany(self, size):
        return _call("row fetch", self._handle.fetchmany, size)

    def nextset(self):
        return _call("next result", self._handle.nextset)

    def __iter__(self):
        try:
            yield from self._handle
            return
        except Exception as exc:
            error = _failure("row fetch", exc)
        raise error
