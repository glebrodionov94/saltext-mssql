"""Narrow pyodbc interface: never forward provider text to Salt callers."""


class ODBCError(RuntimeError):
    """An ODBC operation failed; the outcome of a write may be unknown."""

    def __str__(self):
        # Keep the optional SQLSTATE available to consumers, not in log messages.
        return self.args[-1] if self.args else ""


def _failure(operation, exc):
    message = f"ODBC {operation} failed"
    state = exc.args[0] if exc.args else None
    if type(state) is str and state in ("HYT00", "HYT01", "S1T00", "HY008", "08001"):
        return ODBCError(state, message)
    return ODBCError(message)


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
