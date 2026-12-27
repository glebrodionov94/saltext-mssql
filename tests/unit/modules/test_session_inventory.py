"""Offline session inventory contracts."""

import json
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_session_mod as session


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr(session, "__pillar__", {}, raising=False)
    connect = Mock()
    query = Mock(side_effect=[{"rows": [{"allowed": 1}]}, {"rows": []}])
    monkeypatch.setattr(session, "connect", connect)
    monkeypatch.setattr(session, "execute_query", query)
    return connect, query


def test_inventory(reader):
    connect, query = reader
    rows = [{"spid": 71, "request_count": 2, "blocked": True}, {"spid": 72}]
    query.side_effect = [{"rows": [{"allowed": 1}]}, {"rows": rows}]
    name = "foo' OR 1=1 --"
    result = session.list("ERP", name, "alice", True, True, 12, 1)
    assert json.loads(json.dumps(result)) == {
        "result": True,
        "sessions": rows[:1],
        "truncated": True,
    }
    connect.assert_called_once_with("ERP", {}, 10, "master")
    connect.return_value.close.assert_called_once_with()
    assert query.call_count == 2
    permission, inventory = query.call_args_list
    assert "VIEW SERVER PERFORMANCE STATE" in permission.args[1]
    assert "VIEW SERVER STATE" in permission.args[1]
    conn, sql, params = inventory.args
    assert conn is connect.return_value is permission.args[0]
    assert name not in sql and "alice" not in sql
    assert params == (2, name, "alice", 1, 1, 12000)
    assert sql.count("?") == len(params)
    assert "@@SPID" in sql and "is_user_process" in sql
    assert "PARTITION BY" in sql and "rn = 1" in sql
    assert "sql_text" not in sql and "sql_handle" not in sql


def test_defaults(reader):
    _, query = reader
    assert session.list() == {"result": True, "sessions": [], "truncated": False}
    assert query.call_args.args[2] == (501, None, None, 0, 0, 0)


@pytest.mark.parametrize("allowed", [0, None])
def test_refuses_partial_visibility(reader, allowed):
    connect, query = reader
    query.side_effect = [{"rows": [{"allowed": allowed}]}, {"rows": []}]
    result = session.list()
    assert result["result"] is False and "VIEW SERVER" in result["error"]
    query.assert_called_once()
    connect.return_value.close.assert_called_once_with()


def test_driver_failure(reader):
    connect, query = reader
    query.side_effect = [{"rows": [{"allowed": 1}]}, RuntimeError("secret")]
    result = session.list()
    assert result["result"] is False and "secret" not in str(result)
    connect.return_value.close.assert_called_once_with()


@pytest.mark.parametrize(
    "options",
    [
        {"login": " "},
        {"login": "\x00"},
        {"database": "x" * 129},
        {"database": 4},
        {"active_only": "False"},
        {"include_system": 1},
        {"limit": True},
        {"limit": 0},
        {"limit": 10001},
        {"min_duration_seconds": -1},
        {"min_duration_seconds": 1.5},
        {"min_duration_seconds": 2147484},
    ],
)
def test_invalid_before_connect(reader, options):
    connect, _ = reader
    assert session.list(**options)["result"] is False
    connect.assert_not_called()
