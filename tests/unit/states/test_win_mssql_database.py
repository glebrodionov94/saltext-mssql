"""Unit tests for the win_mssql_database state module."""
from __future__ import annotations
import saltext.mssql.states.win_mssql_database_mod as state
from saltext.mssql.utils._sql import quote_identifier

def test_present_is_idempotent_when_database_matches(monkeypatch):
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql.server_info": lambda **kw: {"result": True, "server": {"product_version": "16.0.1000.6"}},
        "win_mssql.database_info": lambda *args, **kwargs: {
            "result": True, "exists": True,
            "database": {
                "name": "ERP", "database_id": 5, "create_date": "2025-01-01T00:00:00",
                "recovery_model": "FULL", "compatibility_level": 160,
                "collation_name": "Latin1_General_100_CI_AS_SC", "owner": "sa",
            },
            "files": [],
        },
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    result = state.present(
        "ERP", settings=dict(recovery_model="FULL", compatibility_level=160,
        collation="Latin1_General_100_CI_AS_SC", owner="sa"),
    )
    assert result["result"] is True
    assert result["changes"] == {}

def test_absent_requires_explicit_allow_drop(monkeypatch):
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql.database_info": lambda *args, **kwargs: {
            "result": True, "exists": True, "database": {"name": "ERP", "database_id": 5, "create_date": "2025-01-01T00:00:00"},
        },
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    result = state.absent("ERP")
    assert result["result"] is False
    assert "allow_drop=True" in result["comment"]

def test_quote_identifier_escapes_closing_bracket():
    assert quote_identifier("odd]name") == "[odd]]name]"
