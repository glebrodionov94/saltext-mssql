"""Offline provider and cleanup failures at the Salt boundary."""

import sys
from unittest.mock import Mock
from unittest.mock import PropertyMock

import pytest

from saltext.mssql.modules import win_mssql_mod as api
from saltext.mssql.utils import _connection
from saltext.mssql.utils import _odbc

DRIVER = "ODBC Driver 18 for SQL Server"
PRIVATE = "private-provider-diagnostic"


@pytest.fixture
def provider(monkeypatch):
    driver = Mock()
    driver.drivers.return_value = [DRIVER]
    monkeypatch.setitem(sys.modules, "pyodbc", driver)
    monkeypatch.setattr(_connection, "require_windows", lambda: None)
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    return driver


@pytest.mark.parametrize("method", ["drivers", "connect", "cursor", "execute", "close"])
def test_method_lookup_is_inside_provider_boundary(provider, method, caplog):
    conn = provider.connect.return_value
    cursor = conn.cursor.return_value
    cursor.description = None
    cursor.rowcount = 0
    owner = {"drivers": provider, "connect": provider, "cursor": conn}.get(method, cursor)
    lookup = PropertyMock(side_effect=RuntimeError(PRIVATE))
    setattr(type(owner), method, lookup)
    result = api.ping()
    assert result["result"] is False
    assert PRIVATE not in repr(result) + caplog.text
    assert result["error_type"] == "ODBCError"
    lookup.assert_called_once_with()
    if owner is not provider:
        conn.close.assert_called_once_with()


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("kind", ["partial", "scalar", "invalid_item"])
def test_only_complete_driver_inventory_can_authorize_connect(provider, cached, kind):
    def interrupted():
        yield DRIVER
        raise RuntimeError(PRIVATE)

    names = {"partial": interrupted(), "scalar": DRIVER + " extra", "invalid_item": [DRIVER, None]}
    inventory = names[kind]
    provider.drivers.return_value = inventory
    with pytest.raises(_odbc.ODBCError, match="driver enumeration") as caught:
        _connection.connect(drivers=inventory if cached else None)
    assert caught.value.__context__ is caught.value.__cause__ is None
    provider.connect.assert_not_called()
    assert provider.drivers.call_count == (0 if cached else 1)


def test_one_pass_driver_inventory_prefers_18(provider):
    drivers = iter(["ODBC Driver 17 for SQL Server", DRIVER])
    _connection.connect(drivers=drivers).close()
    provider.drivers.assert_not_called()
    assert provider.connect.call_args.args[0].startswith(f"DRIVER={{{DRIVER}}};")


@pytest.mark.parametrize("error", [ImportError, OSError, RuntimeError])
def test_provider_load_error_has_no_chain(provider, monkeypatch, error):
    original = __import__

    def load(name, *args, **kwargs):
        if name == "pyodbc":
            raise error(PRIVATE)
        return original(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", load)
    with pytest.raises(RuntimeError) as caught:
        _connection.connect()
    assert PRIVATE not in str(caught.value)
    assert caught.value.__context__ is caught.value.__cause__ is None
    provider.connect.assert_not_called()


@pytest.mark.parametrize(
    "cursor_error,connection_error", [(True, False), (False, True), (True, True)]
)
def test_ping_keeps_statement_state_through_close_failures(
    provider, caplog, cursor_error, connection_error
):
    conn = provider.connect.return_value
    cursor = conn.cursor.return_value
    cursor.execute.side_effect = RuntimeError("HYT00", PRIVATE)
    if cursor_error:
        cursor.close.side_effect = RuntimeError("HY008", PRIVATE)
    if connection_error:
        conn.close.side_effect = RuntimeError(PRIVATE)
    result = api.ping()
    assert result["result"] is False
    assert result.get("sqlstate") == "HYT00"
    assert result["error"] == "ODBC statement failed"
    assert PRIVATE not in repr(result) + caplog.text
    cursor.execute.assert_called_once()
    cursor.close.assert_called_once_with()
    conn.close.assert_called_once_with()


def test_other_session_error_does_not_hide_close_failure(provider):
    first = _connection.connect()
    second = _connection.connect()
    raw = provider.connect.return_value
    raw.cursor.side_effect = RuntimeError("HYT00", PRIVATE)
    raw.close.side_effect = RuntimeError(PRIVATE)
    try:
        first.cursor()
    except _odbc.ODBCError:
        with pytest.raises(_odbc.ODBCError, match="ODBC close failed"):
            second.close()
    else:
        pytest.fail("Expected cursor failure")


@pytest.mark.parametrize(
    "options", [{"database": "x" * 129}, {"timeout": 2**31}, {"timeout": PRIVATE}]
)
def test_invalid_connection_settings_stop_before_enumeration(provider, options):
    with pytest.raises(ValueError) as caught:
        _connection.connect(**options)
    assert caught.value.__context__ is caught.value.__cause__ is None
    assert PRIVATE not in str(caught.value)
    provider.drivers.assert_not_called()
    provider.connect.assert_not_called()


@pytest.mark.parametrize("value,expected", [("05", 5), (0, 1), (-1, 1), (2**31 - 1, 2**31 - 1)])
def test_login_timeout_preserves_supported_coercions(provider, value, expected):
    _connection.connect(timeout=value, database="d" * 128).close()
    call = provider.connect.call_args
    assert call.kwargs == {"timeout": expected, "autocommit": True}
    assert f"Connection Timeout={expected};" in call.args[0]


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_failed_cleanup_does_not_convert_interrupt_into_ping_result(provider, interrupt):
    conn = provider.connect.return_value
    cursor = conn.cursor.return_value
    cursor.execute.side_effect = interrupt()
    cursor.close.side_effect = RuntimeError(PRIVATE)
    conn.close.side_effect = RuntimeError(PRIVATE)
    with pytest.raises(interrupt):
        api.ping()
    cursor.close.assert_called_once_with()
    conn.close.assert_called_once_with()


def test_pillar_provider_error_does_not_retain_credentials(provider):
    class FailedProfile(dict):
        def get(self, key, default=None):
            if key == "password":
                raise RuntimeError(PRIVATE)
            return super().get(key, default)

    cfg = FailedProfile(authentication="sql", username="fixture")
    pillar = {"win_mssql": {"instances": {"MSSQLSERVER": cfg}}}
    with pytest.raises(_connection.InvalidProfile) as caught:
        _connection.connect(pillar=pillar)
    assert caught.value.__context__ is caught.value.__cause__ is None
    assert PRIVATE not in str(caught.value)
    provider.drivers.assert_not_called()
    provider.connect.assert_not_called()


@pytest.mark.parametrize("first", ["(0)", "(-1)", "(100001)", "(207) (SQLPrepareW)"])
def test_secondary_diagnostic_cannot_reclassify_primary_failure(provider, first):
    prefix = f"[42000] [Microsoft][{DRIVER}][SQL Server]"
    diagnostic = f"{prefix}{PRIVATE} {first}; {prefix}secondary (21028) (SQLExecDirectW)"
    raw = provider.connect.return_value.cursor.return_value
    raw.execute.side_effect = RuntimeError("42000", diagnostic)
    cursor = _connection.connect().cursor()
    with pytest.raises(_odbc.ODBCError) as caught:
        cursor.execute("SELECT 1")
    assert caught.value.classification is None
    assert PRIVATE not in repr(caught.value)


@pytest.mark.parametrize("stage", ["commit", "rollback", "iteration"])
def test_cleanup_preserves_primary_error_without_retry_or_raw_chain(provider, stage):
    conn = _connection.connect()
    raw = provider.connect.return_value
    raw.close.side_effect = RuntimeError("HY008", PRIVATE)
    failure = RuntimeError("08001", PRIVATE)
    if stage == "iteration":
        method = Mock(side_effect=failure)
        raw.cursor.return_value.__iter__ = method
    else:
        method = getattr(raw, stage)
        method.side_effect = failure
    with pytest.raises(_odbc.ODBCError) as caught:
        try:
            if stage == "iteration":
                list(conn.cursor())
            else:
                getattr(conn, stage)()
        finally:
            conn.close()
    assert caught.value.args[0] == "08001"
    assert caught.value.__context__ is caught.value.__cause__ is None
    method.assert_called_once()
    raw.close.assert_called_once_with()


def test_restricted_reads_do_not_share_odbc_pool_keys(provider):
    provider.connect.side_effect = RuntimeError(PRIVATE)
    for _ in range(2):
        assert not api.query('SELECT 1')['result']
    assert not api.execute('SELECT 1', confirm=True)['result']
    first, second, normal = [c.args[0] for c in provider.connect.call_args_list]
    assert len({first, second, normal}) == 3
    assert 'APP=saltext-mssql;' in normal
