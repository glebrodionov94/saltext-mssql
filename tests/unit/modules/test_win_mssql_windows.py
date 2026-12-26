"""Unit tests for local Windows management platform guards."""
from __future__ import annotations
import saltext.mssql.modules.win_mssql_windows_mod as module

def test_virtual_rejects_non_windows(monkeypatch):
    monkeypatch.setattr(module, "is_windows", lambda: False)
    assert module.__virtual__() == (False, "win_mssql_windows is supported only on Windows Minions")

def test_service_control_requires_confirmation(monkeypatch):
    result = module.service_control(action="restart", confirm=False)
    assert result["result"] is False
    assert "confirm=True" in result["error"]

def test_set_tcp_port_requires_confirmation(monkeypatch):
    result = module.set_tcp_port(port=1433, confirm=False)
    assert result["result"] is False
    assert "confirm=True" in result["error"]
