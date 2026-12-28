"""Unit tests for SQL Server security loader behavior."""
from __future__ import annotations
import saltext.mssql.modules.win_mssql_security_mod as module

def test_virtual_rejects_non_windows(monkeypatch):
    monkeypatch.setattr(module, "is_windows", lambda: False)
    assert module.__virtual__() == (False, "win_mssql_security is supported only on Windows Minions")

def test_create_login_requires_confirmation():
    result = module.create_login("DOMAIN\\user", confirm=False)
    assert result["result"] is False
    assert "confirm=True" in result["error"]["message"]

def test_drop_login_requires_confirmation():
    result = module.drop_login("app_login", confirm=False)
    assert result["result"] is False
    assert "confirm=True" in result["error"]["message"]
