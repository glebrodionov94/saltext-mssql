"""Unit tests for the SQL Server service state."""
from __future__ import annotations
import saltext.mssql.states.win_mssql_service_mod as state

def test_stopped_requires_explicit_opt_in():
    result = state.stopped("MSSQLSERVER")
    assert result["result"] is False
    assert "allow_stop=True" in result["comment"]

def test_running_is_idempotent(monkeypatch):
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_windows.service_status": lambda instance: {"result": True, "state": "running"},
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    result = state.running("MSSQLSERVER")
    assert result["result"] is True
    assert result["changes"] == {}
