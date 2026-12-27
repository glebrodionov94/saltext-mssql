"""Offline SQL listener inventory."""

import json
from datetime import datetime
from unittest.mock import MagicMock

import pytest

from saltext.mssql.modules import win_mssql_network_mod as module
from saltext.mssql.utils import _connection
from saltext.mssql.utils import _odbc


@pytest.fixture
def connect(monkeypatch):
    provider = MagicMock()
    monkeypatch.setattr(module, "__pillar__", {}, raising=False)
    monkeypatch.setattr(_connection, "connect", provider)
    return provider


def test_listener_snapshot(connect):
    session = connect.return_value
    cursor = session.cursor.return_value
    cursor.__iter__.return_value = [
        (1, "0.0.0.0", 1433, 0, "TSQL", 0, "ONLINE", datetime(2025, 1, 2, 3, 4)),
        (2, "::", 1433, 0, "TSQL", 1, "PENDING_RESTART", None),
    ]
    result = module.listeners("ERP")
    connect.assert_called_once_with("ERP", module.__pillar__)
    session.cursor.assert_called_once_with()
    cursor.execute.assert_called_once()
    sql = " ".join(cursor.execute.call_args.args[0].lower().split())
    assert sql == (
        "select listener_id, ip_address, port, type, type_desc, state, state_desc, "
        "start_time from sys.dm_tcp_listener_states order by listener_id"
    )
    cursor.close.assert_called_once_with()
    session.close.assert_called_once_with()
    assert json.loads(json.dumps(result)) == {
        "result": True,
        "instance_name": "ERP",
        "listeners": [
            {"listener_id": 1, "ip_address": "0.0.0.0", "port": 1433, "type": 0,
             "type_desc": "TSQL", "state": 0, "state_desc": "ONLINE",
             "start_time": "2025-01-02T03:04:00"},
            {"listener_id": 2, "ip_address": "::", "port": 1433, "type": 0,
             "type_desc": "TSQL", "state": 1, "state_desc": "PENDING_RESTART",
             "start_time": None},
        ],
    }


def test_denied_is_not_empty(connect):
    session = connect.return_value
    cursor = session.cursor.return_value
    denied = _odbc.ODBCError("sensitive diagnostic")
    denied.classification = "permission_denied"
    cursor.execute.side_effect = denied
    result = module.listeners()
    assert result["result"] is False and "listeners" not in result
    assert "permission" in result["error"].lower()
    assert "sensitive" not in json.dumps(result)
    cursor.close.assert_called_once_with()
    session.close.assert_called_once_with()


def test_connection_error(connect):
    connect.side_effect = RuntimeError("sensitive diagnostic")
    result = module.listeners()
    assert result["result"] is False and "listeners" not in result
    assert "sensitive" not in json.dumps(result)


def test_empty(connect):
    assert module.listeners() == {"result": True, "instance_name": "MSSQLSERVER", "listeners": []}
    connect.assert_called_once_with("MSSQLSERVER", module.__pillar__)
