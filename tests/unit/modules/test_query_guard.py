"""Exercise the two public SQL entry points with an isolated ODBC double."""

from decimal import Decimal

import pytest

from saltext.mssql.modules import win_mssql_mod as api


@pytest.fixture
def connections(monkeypatch):
    attempts = []

    def reject(*args, **kwargs):
        attempts.append(args)
        raise RuntimeError("Not a live connection")

    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", reject)
    return attempts


@pytest.mark.parametrize("method", [api.query, api.execute])
@pytest.mark.parametrize("options", [
    {"statement": None}, {"statement": "  "}, {"statement": "SELECT 1\x00"},
    {"parameters": "secret"}, {"parameters": {}}, {"parameters": [object()]},
    {"instance_name": None}, {"instance_name": "node,445"}, {"database": []},
    {"database": " "}, {"timeout": 0}, {"timeout": True}, {"timeout": 0.5},
    {"statement_timeout": 0}, {"statement_timeout": -1}, {"statement_timeout": False},
    {"statement_timeout": "3"}, {"statement_timeout": 2**32},
])
def test_invalid_input_never_connects(connections, method, options):
    args = {"statement": "SELECT 1", **options}
    if method is api.execute:
        args["confirm"] = True
    result = method(**args)
    assert result["result"] is False and result["error_type"] == "InvalidInput"
    assert not connections


@pytest.mark.parametrize("confirm", [False, 1, None, "True"])
def test_only_literal_confirmation(connections, confirm):
    result = api.execute("SELECT 1", confirm=confirm)
    assert not connections and result["result"] is False
    assert result["error_type"] == "InvalidInput" and "confirm=True" in result["error"]


READER = "saltext_mssql_reader"
SECRET = "not-for-the-log"
READ = "SELECT id FROM dbo.Reports WHERE label = ?"
WRITE = "UPDATE dbo.Reports SET label = ?"


class Cursor:
    __slots__ = ("db", "closed", "calls", "description", "rowcount")

    def __init__(self, db):
        self.db = db
        self.closed = False
        self.calls = []
        self.description = [("id",)]
        self.rowcount = 1

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if self.db.fail == "switch" and "EXECUTE AS" in sql:
            raise RuntimeError(SECRET)
        if self.db.fail == "execute" and (READ in sql or sql == WRITE):
            raise RuntimeError(SECRET)
        return self

    def fetchone(self):
        return self.db.proof

    def __iter__(self):
        yield (7,)

    def nextset(self):
        return None

    def close(self):
        self.closed = True


class Session:
    autocommit = True
    proof = ("Lab", READER)
    fail = None
    timeout = 0
    closed = False

    def __init__(self):
        self.connections = []
        self.cursors = []

    def connect(self, instance, pillar, timeout, database, *, restricted_reader=False):
        self.connections.append((instance, timeout, database))
        return self

    def cursor(self):
        cursor = Cursor(self)
        self.cursors.append((self.timeout, cursor))
        return cursor

    def close(self):
        self.closed = True

    @property
    def calls(self):
        return [call for _, cursor in self.cursors for call in cursor.calls]

    def check_closed(self):
        assert self.closed and self.cursors and all(c.closed for _, c in self.cursors)


@pytest.fixture
def db(monkeypatch, connections):
    session = Session()
    monkeypatch.setattr(api, "connect", session.connect)
    return session


def test_bound_read_after_restriction(db):
    result = api.query(READ, [SECRET], "TEST", "Lab", timeout=4, statement_timeout=9)
    assert result == {"result": True, "columns": ["id"], "rows": [{"id": 7}], "rowcount": 1}
    assert db.connections == [("TEST", 4, "Lab")]
    assert [timeout for timeout, _ in db.cursors] == [9]
    switch, check, read = db.calls
    assert switch == ("EXECUTE AS USER = 'saltext_mssql_reader' WITH NO REVERT", ())
    assert "sys.database_principals" in check[0] and "sys.database_permissions" in check[0]
    assert "sys.user_token" in check[0] and "authentication_type = 0" in check[0]
    assert READ in read[0] and SECRET not in read[0] and read[1] == (SECRET,)
    db.check_closed()


@pytest.mark.parametrize("proof", [None, ("Lab", "dbo"), ("Wrong", READER), ("Lab", None)])
def test_missing_or_unexpected_reader_proof(db, proof):
    db.proof = proof
    result = api.query(READ, (SECRET,), database="Lab")
    assert result["result"] is False and result["error_type"] == "ReadContextError"
    assert len(db.calls) == 2 and SECRET not in repr(db.calls)
    db.check_closed()


def test_no_fallback_on_impersonation_denial(db, caplog):
    db.fail = "switch"
    result = api.query(READ, [SECRET], database="Lab")
    assert result["result"] is False and result["error_type"] == "ReadContextError"
    assert len(db.calls) == len(db.connections) == 1
    assert SECRET not in repr(result) + caplog.text + repr(db.calls)
    db.check_closed()


def test_bound_write_without_reader(db):
    result = api.execute(WRITE, [SECRET], confirm=True, timeout=7, statement_timeout=13)
    assert result == {"result": True, "rowcount": 1}
    assert db.connections == [("MSSQLSERVER", 7, "master")]
    assert [timeout for timeout, _ in db.cursors] == [13]
    assert db.calls == [(WRITE, (SECRET,))]
    db.check_closed()


@pytest.mark.parametrize("method", [api.query, api.execute])
def test_sql_denied_without_leaks_or_retry(db, method, caplog):
    db.fail = "execute"
    if method is api.query:
        result = method(READ, [SECRET], database="Lab")
    else:
        result = method(WRITE, [SECRET], confirm=True)
    assert result["result"] is False and result["error_type"] == "SQLError"
    assert SECRET not in repr(result) + caplog.text
    assert len(db.connections) == 1
    db.check_closed()


@pytest.mark.parametrize("sql", [
    "SELECT id INTO dbo.Copy FROM dbo.Reports",
    "SELECT NEXT VALUE FOR dbo.seq",
    "SELECT 1 UPDATE dbo.Reports SET label = 1",
    "SELECT 1; SELECT 2", "SELECT 1 -- annotation", "SELECT * FROM Other.dbo.Reports",
    "SELECT id FROM dbo.Reports WHERE label = ?", "SELECT 1 /* ignored */",
])
def test_unsupported_read_or_missing_binding(connections, sql):
    result = api.query(sql)
    assert result["result"] is False and result["error_type"] == "InvalidInput"
    assert not connections


@pytest.mark.parametrize("sql, params", [
    ("SELECT DB_NAME() AS db, USER_NAME() AS reader", []),
    ("  select CAST(? AS int) AS n;", [7]),
    ("SELECT ? AS value", [SECRET]),
    ("SELECT COUNT(*) AS n FROM [dbo].[Lab]", []),
    ("SELECT TOP (2) id, label FROM dbo.Reports WHERE id >= ? ORDER BY id DESC", [1]),
])
def test_supported_reads(db, sql, params):
    assert api.query(sql, params, database="Lab")["result"] is True
    assert sql in db.calls[-1][0] and db.calls[-1][1] == tuple(params)


@pytest.mark.parametrize("method", [api.query, api.execute])
@pytest.mark.parametrize("stage, state, expected", [
    ("execute", "HYT00", "Timeout"), ("execute", "HY008", "Cancelled"),
    ("nextset", "42000", "SQLError"), ("nextset", "HY008", "Cancelled"),
])
def test_interruption_and_late_errors(db, monkeypatch, caplog, method, stage, state, expected):
    original = getattr(Cursor, stage)

    def interrupt(self, *args):
        if (stage == "execute" and (READ in args[0] or args[0] == WRITE)) or (
            stage == "nextset" and (READ in self.calls[-1][0] or self.calls[-1][0] == WRITE)
        ):
            raise RuntimeError(state, SECRET)
        return original(self, *args)

    monkeypatch.setattr(Cursor, stage, interrupt)
    if method is api.query:
        result = method(READ, [SECRET], database="Lab")
    else:
        result = method(WRITE, [SECRET], confirm=True)
    assert result["result"] is False and result["error_type"] == expected
    assert SECRET not in repr(result) + caplog.text and "rows" not in result
    db.check_closed()
    assert len(db.connections) == 1


def test_fetch_timeout_discards_partial_data(db, monkeypatch):
    def interrupted(self):
        yield (SECRET,)
        raise TimeoutError(SECRET)

    monkeypatch.setattr(Cursor, "__iter__", interrupted)
    result = api.query(READ, [SECRET], database="Lab")
    assert result["result"] is False and result["error_type"] == "Timeout"
    assert "rows" not in result and SECRET not in repr(result)
    db.check_closed()


def test_signal_propagates_after_cleanup(db, monkeypatch):
    def interrupted(self, *_):
        raise KeyboardInterrupt

    monkeypatch.setattr(Cursor, "execute", interrupted)
    with pytest.raises(KeyboardInterrupt):
        api.execute(WRITE, [SECRET], confirm=True)
    db.check_closed()


def test_no_cursor_without_statement_timeout(db, monkeypatch):
    def unsupported(*_):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(Session, "timeout", property(None, unsupported))
    result = api.execute(WRITE, [SECRET], confirm=True)
    assert not db.cursors and db.closed
    assert not result["result"] and SECRET not in repr(result)


def test_login_failure_has_no_diagnostics(monkeypatch, connections, caplog):
    def login(*args):
        raise RuntimeError("08001", SECRET)

    monkeypatch.setattr(api, "connect", login)
    result = api.query(READ, [SECRET], database="Lab")
    assert not result["result"] and result["error_type"] == "ConnectionError"
    assert SECRET not in repr(result) + caplog.text


def test_ignored_timeout_fails_closed(db, monkeypatch):
    monkeypatch.setattr(Session, "timeout", property(lambda _: 0, lambda *_: None))
    result = api.query(READ, [SECRET], database="Lab")
    assert result["result"] is False and not db.cursors and db.closed


def test_incomplete_proof_stops_before_caller_sql(db, monkeypatch):
    def interrupted(self):
        if "sys.database_principals" in self.calls[-1][0]:
            raise RuntimeError("HY008", SECRET)
        return None

    monkeypatch.setattr(Cursor, "nextset", interrupted)
    result = api.query(READ, [SECRET], database="Lab")
    assert result["result"] is False and result["error_type"] == "Cancelled"
    assert SECRET not in repr(db.calls) + repr(result)
    db.check_closed()


def test_caller_batch_itself_requires_reader(db):
    assert api.query(READ, [SECRET], database="Lab")["result"] is True
    sql, params = db.calls[-1]
    assert sql.startswith("IF USER_NAME() = N'saltext_mssql_reader'\nBEGIN\n")
    assert sql.endswith("\nEND") and params == (SECRET,)


@pytest.mark.parametrize("names, values", [
    (("id", "id"), (7, SECRET)), (("id", "ID"), (7, SECRET)),
    (("", ""), (7, SECRET)), ((None,), (SECRET,)),
    (("id",), (7, SECRET)), (("id", "label"), (7,)),
])
def test_ambiguous_or_incomplete_rows_are_not_projected(db, monkeypatch, names, values):
    original = Cursor.execute

    def execute(self, sql, params=()):
        self.description = [(name,) for name in names]
        return original(self, sql, params)

    monkeypatch.setattr(Cursor, "execute", execute)
    monkeypatch.setattr(Cursor, "__iter__", lambda _: iter([values]))
    result = api.query("SELECT * FROM dbo.Reports", database="Lab")
    assert result["result"] is False and result["error_type"] == "SQLError"
    assert "rows" not in result and SECRET not in repr(result)
    db.check_closed()



@pytest.mark.parametrize("mode", [False, 1, None, "True"])
def test_execute_requires_verified_autocommit(db, mode):
    db.autocommit = mode
    result = api.execute(WRITE, [SECRET], confirm=True)
    assert result["result"] is False and result["error_type"] == "ConnectionError"
    assert db.closed and not db.cursors and len(db.connections) == 1
    assert db.autocommit is mode


@pytest.mark.parametrize("observed", [True, 1.0])
def test_timeout_readback_requires_integer(db, monkeypatch, observed):
    monkeypatch.setattr(Session, "timeout", property(lambda _: observed, lambda *_: None))
    result = api.query(READ, [SECRET], database="Lab", statement_timeout=1)
    assert result["result"] is False and not db.cursors and db.closed


@pytest.mark.parametrize("count", [True, "1", 1.5, -2])
def test_invalid_driver_count_is_not_coerced(db, monkeypatch, count):
    original = Cursor.execute

    def execute(self, sql, params=()):
        self.rowcount = count
        return original(self, sql, params)

    monkeypatch.setattr(Cursor, "execute", execute)
    result = api.execute(WRITE, [SECRET], confirm=True)
    assert result["result"] is False and result["error_type"] == "SQLError"
    assert db.calls == [(WRITE, (SECRET,))]
    db.check_closed()


@pytest.mark.parametrize("state, expected", [("HYT00", "Timeout"), ("HY008", "Cancelled")])
def test_failed_cleanup_does_not_mask_primary_interruption(db, monkeypatch, state, expected):
    def interrupted(*args):
        raise RuntimeError(state, SECRET)

    def broken_close(handle):
        handle.closed = True
        raise RuntimeError(SECRET)

    monkeypatch.setattr(Cursor, "nextset", interrupted)
    monkeypatch.setattr(Cursor, "close", broken_close)
    monkeypatch.setattr(Session, "close", broken_close)
    result = api.execute(WRITE, [SECRET], confirm=True)
    assert result["result"] is False and result["error_type"] == expected
    assert SECRET not in repr(result) and db.calls == [(WRITE, (SECRET,))]
    db.check_closed()


def test_cleanup_failure_alone_does_not_return_success(db, monkeypatch):
    def broken_close(handle):
        handle.closed = True
        raise RuntimeError(SECRET)

    monkeypatch.setattr(Cursor, "close", broken_close)
    result = api.execute(WRITE, [SECRET], confirm=True)
    assert result["result"] is False and result["error_type"] == "SQLError"
    assert SECRET not in repr(result) and len(db.calls) == 1
    db.check_closed()

@pytest.mark.parametrize("value,kind,text", [
    (Decimal("9007199254740993.1000"), "decimal", "9007199254740993.1000"),
    (b"abc", "binary", "616263"), ("616263", "str", "616263"),
])
def test_typed_query_preserves_values(db, monkeypatch, value, kind, text):
    import json
    monkeypatch.setattr(Cursor, "__iter__", lambda self: iter([(value,)]))
    result = api.query(READ, [SECRET], "TEST", "Lab", typed=True)
    assert json.loads(json.dumps(result))["rows"] == [{"id": {"type": kind, "value": text}}]


def test_invalid_typed_never_connects(connections):
    assert api.query("SELECT 1", typed=1)["result"] is False and not connections
