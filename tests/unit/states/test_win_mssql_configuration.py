"""Tests for generic SQL Server configuration state."""
from __future__ import annotations
import saltext.mssql.states.win_mssql_configuration_mod as state

def test_managed_is_idempotent(monkeypatch):
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_configuration.option_info": lambda name, instance: {
            "result": True, "exists": True, "option": {"value": 8}
        }
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    result = state.managed("max degree of parallelism", 8)
    assert result["result"] is True
    assert result["changes"] == {}
