"""Exercise query classification through the real adapter with a synthetic driver."""

import sys
from unittest.mock import MagicMock

import pytest

from saltext.mssql.modules import win_mssql_mod as api
from saltext.mssql.utils import _connection
from saltext.mssql.utils import _odbc


SECRET = "private-bound-value"
SQL = "UPDATE dbo.Fixture SET label = ?"
DIAGNOSTIC = f"driver detail: {SQL} {SECRET}"


@pytest.fixture
def driver(monkeypatch):
    provider = MagicMock()
    provider.drivers.return_value = ["ODBC Driver 18 for SQL Server"]
    monkeypatch.setitem(sys.modules, "pyodbc", provider)
    monkeypatch.setattr(_connection, "require_windows", lambda: None)
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    return provider


@pytest.mark.parametrize(
    "stage, state, expected",
    [
        ("execute", "HYT00", "Timeout"),
        ("execute", "S1T00", "Timeout"),
        ("nextset", "HY008", "Cancelled"),
        ("nextset", "42000", "SQLError"),
        ("connect", "HYT01", "Timeout"),
        ("connect", "08001", "ConnectionError"),
    ],
)
def test_execution_failure(driver, stage, state, expected, caplog):
    conn = driver.connect.return_value
    raw = conn.cursor.return_value
    conn.autocommit = True
    raw.rowcount = 1
    method = driver.connect if stage == "connect" else getattr(raw, stage)
    method.side_effect = RuntimeError(state, DIAGNOSTIC)

    result = api.execute(SQL, [SECRET], confirm=True)

    assert result["result"] is False and result["error_type"] == expected
    assert SECRET not in repr(result) + caplog.text
    assert SQL not in repr(result) + caplog.text
    driver.connect.assert_called_once()
    if stage != "connect":
        raw.execute.assert_called_once_with(SQL, (SECRET,))
        raw.close.assert_called_once_with()
        conn.close.assert_called_once_with()


@pytest.mark.parametrize("state", ["HYT00", "HYT01", "S1T00", "HY008", "08001"])
def test_only_sqlstate_survives(driver, state):
    driver.connect.side_effect = RuntimeError(state, DIAGNOSTIC)
    with pytest.raises(_odbc.ODBCError) as caught:
        _connection.connect()
    error = caught.value
    assert error.args[0] == state
    assert str(error) == "ODBC connection failed"
    assert SECRET not in repr(error) and SQL not in repr(error)
    assert error.__cause__ is error.__context__ is None


@pytest.mark.parametrize(
    "args",
    [(), ("42000", "HY008"), ("hyt00",), ("HYT00 " + DIAGNOSTIC,), (["08001"],), (b"HY008",)],
)
def test_no_inference_from_diagnostics(driver, args):
    driver.connect.side_effect = RuntimeError(*args)
    with pytest.raises(_odbc.ODBCError) as caught:
        _connection.connect()
    assert caught.value.args == ("ODBC connection failed",)
    assert caught.value.__cause__ is caught.value.__context__ is None


@pytest.mark.parametrize("state, expected", [("HYT00", "Timeout"), ("HY008", "Cancelled")])
def test_interrupted_read_discards_partial_rows(driver, state, expected, caplog):
    def interrupted():
        yield (SECRET,)
        raise RuntimeError(state, DIAGNOSTIC)

    conn = driver.connect.return_value
    raw = conn.cursor.return_value
    raw.nextset.return_value = None
    raw.fetchone.return_value = ("Lab", "saltext_mssql_reader")
    raw.description = [("label",)]
    raw.__iter__.side_effect = interrupted

    result = api.query("SELECT ? AS label", [SECRET], database="Lab")

    assert result["result"] is False and result["error_type"] == expected
    assert "rows" not in result and SECRET not in repr(result) + caplog.text
    driver.connect.assert_called_once()
    raw.close.assert_called_once_with()
    conn.close.assert_called_once_with()
