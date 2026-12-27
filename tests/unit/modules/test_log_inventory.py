"""Offline current error log inventory checks."""

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

NOW = datetime(2026, 1, 2, 12)
HEADER = "Error: 18456, Severity: 14, State: 8."


@pytest.fixture
def reader(monkeypatch):
    from saltext.mssql.modules import win_mssql_log_mod as log

    connect = MagicMock()
    cursor = connect.return_value.cursor.return_value
    cursor.fetchone.return_value = (NOW,)
    cursor.nextset.return_value = False
    monkeypatch.setattr(log, "connect", connect)
    monkeypatch.setattr(log, "__pillar__", {}, raising=False)
    return log.errors, connect, cursor


def test_current_engine_headers_only(reader):
    errors, connect, cursor = reader
    cursor.__iter__.return_value = [
        (NOW, "secret", HEADER + " secret"),
        (NOW, "secret", "secret " + HEADER),
        (NOW - timedelta(hours=25), "secret", HEADER),
        (NOW + timedelta(seconds=1), "secret", HEADER),
        (NOW - timedelta(hours=24), "secret", HEADER),
        (NOW, "secret", HEADER),
    ]
    result = errors(limit=1)
    assert result["result"] is True
    assert result["errors"] == [
        {"timestamp": NOW.isoformat(), "error": 18456, "severity": 14, "state": 8}
    ]
    assert result["truncated"] is True
    assert "secret" not in json.dumps(result)
    connect.assert_called_once_with("MSSQLSERVER", {}, 15)
    conn = connect.return_value
    assert conn.timeout == 15
    assert cursor.execute.call_count == 2
    assert "sp_readerrorlog 0, 1" in cursor.execute.call_args.args[0]
    cursor.close.assert_called_once()
    conn.close.assert_called_once()


@pytest.mark.parametrize("arg", [{"hours": 169}, {"hours": False}, {"limit": 0},
                                 {"limit": 501}, {"limit": "secret"}, {"hours": 1.5}])
def test_bounds_before_connection(reader, arg):
    errors, connect, _ = reader
    result = errors(**arg)
    assert result["result"] is False
    assert "secret" not in json.dumps(result)
    connect.assert_not_called()


@pytest.mark.parametrize("stage", ["execute", "__iter__", "nextset", "close"])
def test_no_partial_or_driver_diagnostics(reader, stage):
    errors, connect, cursor = reader
    cursor.__iter__.return_value = [(NOW, "secret", HEADER)]
    getattr(cursor, stage).side_effect = PermissionError("secret")
    result = errors()
    assert result["result"] is False
    assert "error" in result and "errors" not in result
    assert "secret" not in json.dumps(result)
    connect.return_value.close.assert_called_once()


def test_unsupported_format_never_implies_healthy(reader):
    errors, _, cursor = reader
    cursor.__iter__.return_value = [(NOW, "secret", "Fehler: 100, Schweregrad: 16, Status: 1.")]
    result = errors()
    assert result["errors"] == []
    assert "English" in result["coverage"] and "not evidence" in result["coverage"]
    assert "secret" not in json.dumps(result)
