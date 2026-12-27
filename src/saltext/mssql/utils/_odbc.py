"""Narrow pyodbc interface: never forward provider text to Salt callers."""

import re
from collections.abc import Mapping


class ODBCError(RuntimeError):
    """An ODBC operation failed; the outcome of a write may be unknown."""

    classification = None
    _session = None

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
    match = _NATIVE.search(diagnostic)
    if not match or _NATIVE.search(diagnostic, match.end()):
        return None
    # An unrecognized primary diagnostic can be followed by a known code.
    if re.search(r";\s*\[[0-9A-Z]{5}\]", diagnostic[:match.start()]):
        return None
    if match[1] == "21028":
        return "replication_not_installed"
    if match[1] in _DENIED:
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


def installed_drivers(provider, cached=None):
    def inventory():
        names = provider.drivers() if cached is None else cached
        if isinstance(names, (str, bytes, Mapping)):
            raise ValueError
        names = tuple(names)
        if any(type(name) is not str or not name.strip() for name in names):
            raise ValueError
        return names

    return _call("driver enumeration", inventory)


def open_connection(provider, connection_string, timeout):
    def connect():
        return provider.connect(connection_string, timeout=timeout, autocommit=True)

    return _Connection(_call("connection", connect))


class _Handle:
    def __init__(self, handle, session=None):
        self._handle = handle
        self._session = object() if session is None else session

    def _call(self, operation, function, *args):
        try:
            return _call(operation, function, *args)
        except ODBCError as error:
            error._session = self._session
            raise

    def _method(self, operation, name, *args):
        return self._call(operation, lambda: getattr(self._handle, name)(*args))

    def close(self):
        try:
            self._method("close", "close")
        except ODBCError as error:
            # A failing finally block must not replace an interrupt or this
            # session's original SQLSTATE. Unrelated errors do not mask close.
            primary = error.__context__
            interrupted = primary is not None and not isinstance(primary, Exception)
            same_session = isinstance(primary, ODBCError) and primary._session is self._session
            if not interrupted and not same_session:
                raise
        else:
            return
        raise primary


class _Connection(_Handle):
    @property
    def timeout(self):
        return self._call("timeout read", getattr, self._handle, "timeout")

    @timeout.setter
    def timeout(self, value):
        self._call("timeout update", setattr, self._handle, "timeout", value)

    @property
    def autocommit(self):
        return self._call("autocommit read", getattr, self._handle, "autocommit")

    @autocommit.setter
    def autocommit(self, value):
        self._call("autocommit update", setattr, self._handle, "autocommit", value)

    def cursor(self):
        return _Cursor(self._method("cursor creation", "cursor"), self._session)

    def commit(self):
        self._method("commit", "commit")

    def rollback(self):
        self._method("rollback", "rollback")


class _Cursor(_Handle):
    @property
    def description(self):
        return self._call("metadata read", getattr, self._handle, "description")

    @property
    def rowcount(self):
        return self._call("row count", getattr, self._handle, "rowcount")

    def execute(self, statement, *params):
        self._method("statement", "execute", statement, *params)
        return self

    def fetchone(self):
        return self._method("row fetch", "fetchone")

    def fetchmany(self, size):
        return self._method("row fetch", "fetchmany", size)

    def nextset(self):
        return self._method("next result", "nextset")

    def __iter__(self):
        try:
            yield from self._handle
            return
        except Exception as exc:
            error = _failure("row fetch", exc)
            error._session = self._session
        raise error
