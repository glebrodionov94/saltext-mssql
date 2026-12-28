"""Offline checks for the single-snapshot configuration inventory."""
import json
from unittest.mock import Mock

import pytest

import saltext.mssql.modules.win_mssql_configuration_mod as cfg


def _row(name, value, active, dynamic):
    return {"name": name, "value": value, "value_in_use": active, "is_dynamic": dynamic}


def test_pending_single_read(monkeypatch):
    conn = Mock()
    connect = Mock(return_value=conn)
    rows = [
        _row("remote access", 0, 1, 0),
        _row("max degree of parallelism", 4, 0, True),
        _row("Min Server Memory (MB)", 0, 16, 1),
        _row("max server memory (MB)", 0, 2147483647, True),
        _row("show advanced options", 0, 0, True),
    ]
    query = Mock(return_value={"rows": rows})
    monkeypatch.setattr(cfg, "__pillar__", {}, raising=False)
    monkeypatch.setattr(cfg, "connect", connect)
    monkeypatch.setattr(cfg, "execute_query", query)
    result = cfg.pending("LAB")
    connect.assert_called_once_with("LAB", {}, 5, "master")
    query.assert_called_once()
    sql = query.call_args.args[1].lower().strip()
    assert sql.startswith("select ") and "from sys.configurations" in sql and ";" not in sql
    conn.close.assert_called_once_with()
    assert result == json.loads(json.dumps(result)) == {
        "result": True,
        "pending_restart": {"remote access": {"value": 0, "value_in_use": 1}},
        "pending_dynamic": {"max degree of parallelism": {"value": 4, "value_in_use": 0}},
        "unknown": {},
    }


def test_unknown_is_not_a_restart(monkeypatch):
    rows = [_row("a", None, 1, False), _row("b", 1, 0, None), _row("c", 1, None, True)]
    reader = Mock(return_value={"result": True, "options": rows})
    monkeypatch.setattr(cfg, "_options", reader)
    result = cfg.pending()
    reader.assert_called_once_with("MSSQLSERVER")
    assert result["unknown"] == {
        "a": {"value": None, "value_in_use": 1},
        "b": {"value": 1, "value_in_use": 0},
        "c": {"value": 1, "value_in_use": None},
    }
    assert not result["pending_restart"] and not result["pending_dynamic"]


@pytest.mark.parametrize("rows", [[], [{}], [_row("x", "secret", 1, True)],
                                  [_row("x", 0, 1, True), _row("X", 0, 1, False)]])
def test_invalid_snapshot(monkeypatch, rows):
    monkeypatch.setattr(cfg, "_options", Mock(return_value={"result": True, "options": rows}))
    assert cfg.pending() == {"result": False, "error": "Cannot read SQL Server configuration"}


def test_permission_denied(monkeypatch):
    conn = Mock()
    monkeypatch.setattr(cfg, "__pillar__", {}, raising=False)
    monkeypatch.setattr(cfg, "connect", Mock(return_value=conn))
    query = Mock(side_effect=PermissionError("denied: PWD=secret"))
    monkeypatch.setattr(cfg, "execute_query", query)
    assert cfg.pending() == {"result": False, "error": "Cannot read SQL Server configuration"}
    query.assert_called_once()
    conn.close.assert_called_once_with()
