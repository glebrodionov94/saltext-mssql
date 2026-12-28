"""Tests for generic SQL Server configuration state."""
from __future__ import annotations
import saltext.mssql.states.win_mssql_configuration_mod as state

from saltext.mssql.modules import win_mssql_configuration_mod as cfg


def test_managed_is_idempotent(monkeypatch):
    monkeypatch.setattr(state, "__salt__", {"win_mssql_configuration.set_option": cfg.set_option}, raising=False)
    monkeypatch.setattr(cfg, "_read_option", lambda name, instance: {
            "result": True, "exists": True, "option": {
                "name": name, "value": 8, "value_in_use": 8, "minimum": 0,
                "maximum": 1024, "is_dynamic": True, "is_advanced": True,
            }
        }
    )
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    result = state.managed("max degree of parallelism", 8)
    assert result["result"] is True
    assert result["changes"] == {}
