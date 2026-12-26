"""Unit tests for the win_mssql execution module."""
from __future__ import annotations
import saltext.mssql.modules.win_mssql_mod as module

def test_virtual_rejects_non_windows(monkeypatch):
    monkeypatch.setattr(module, "is_windows", lambda: False)
    assert module.__virtual__() == (False, "win_mssql is supported only on Windows Minions")

def test_query_rejects_non_select_without_connecting(monkeypatch):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("connection should not be opened")
    monkeypatch.setattr(module, "_query", fail_if_called)
    result = module.query("DROP DATABASE master")
    assert result["result"] is False
    assert "SELECT statements only" in result["error"]

def test_execute_requires_explicit_confirmation(monkeypatch):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("connection should not be opened")
    monkeypatch.setattr(module, "_query", fail_if_called)
    result = module.execute("DROP DATABASE [test]")
    assert result["result"] is False
    assert "confirm=True" in result["error"]
