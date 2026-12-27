"""Offline session inventory contract."""

import json
from unittest.mock import MagicMock

import pytest

from saltext.mssql.utils import _connection


@pytest.fixture
def reader(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(_connection, "connect", connect)
    return connect, connect.return_value.cursor.return_value


def read(include_system=False):
    from saltext.mssql.utils import _session_summary

    return _session_summary.summary({"profile": "private"}, "ERP", include_system)


def test_summary(reader):
    connect, cursor = reader
    cursor.__iter__.return_value = [
        (1, 51, "Sales", "alice", "app", "web", 1, 0, 1),
        (1, 52, "Sales", "bob", "app", None, 0, 1, 0),
        (1, 53, "Other", "bob", None, "web", 1, 0, 0),
    ]
    result = read()
    assert json.loads(json.dumps(result)) == result
    assert result["result"] is True
    assert result["totals"] == dict(total=3, active=2, sleeping=1, blocked=1)
    assert result["by_database"][0] == dict(
        database="Sales", total=2, active=1, sleeping=1, blocked=1
    )
    assert result["by_login"][1] == dict(login="bob", total=2, active=1, sleeping=1, blocked=0)
    assert result["by_host"][0] == dict(host="web", total=2, active=2, sleeping=0, blocked=1)
    assert result["by_program"][1] == dict(program=None, total=1, active=1, sleeping=0, blocked=0)
    connect.assert_called_once_with(instance_name="ERP", pillar={"profile": "private"})
    cursor.execute.assert_called_once()
    sql, flag = cursor.execute.call_args.args
    assert flag == 0
    sql = " ".join(sql.lower().split())
    assert sql.startswith("select ") and sql.count("select ") == 1
    assert "s.session_id <> @@spid" in sql and "s.is_user_process = 1" in sql
    assert "left join sys.dm_exec_requests" in sql and "group by" in sql
    assert "max(case when r.blocking_session_id <> 0" in sql
    assert "sql_text" not in sql and "sql_handle" not in sql
    cursor.close.assert_called_once_with()
    connect.return_value.close.assert_called_once_with()


def test_empty_authorized_sample(reader):
    _, cursor = reader
    cursor.__iter__.return_value = [(1, None, None, None, None, None, 0, 0, 0)]
    result = read(True)
    assert cursor.execute.call_args.args[1] == 1
    assert result["totals"] == dict(total=0, active=0, sleeping=0, blocked=0)
    assert all(result[key] == [] for key in ("by_database", "by_login", "by_program", "by_host"))


@pytest.mark.parametrize("allowed", [None, 0])
def test_denied(reader, allowed):
    _, cursor = reader
    cursor.__iter__.return_value = [(allowed, None, None, None, None, None, 0, 0, 0)]
    result = read()
    assert result["result"] is False and "VIEW SERVER" in result["error"]
    sql = cursor.execute.call_args.args[0]
    assert "HAS_PERMS_BY_NAME" in sql and "ProductMajorVersion" in sql
    assert "VIEW SERVER PERFORMANCE STATE" in sql and "VIEW SERVER STATE" in sql


@pytest.mark.parametrize("stage", ["connect", "execute", "close", "missing"])
def test_safe_failure(reader, stage):
    connect, cursor = reader
    if stage != "missing":
        target = {"connect": connect, "execute": cursor.execute, "close": cursor.close}[stage]
        target.side_effect = RuntimeError("private")
    result = read()
    assert result["result"] is False and "private" not in json.dumps(result)
    assert set(result) == {"result", "error"}
    if stage != "connect":
        connect.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("value", [1, "False", None])
def test_flag_must_be_boolean(reader, value):
    assert read(value)["result"] is False
    reader[0].assert_not_called()
