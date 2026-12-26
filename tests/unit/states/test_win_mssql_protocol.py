"""Unit tests for SQL Server protocol states."""
from __future__ import annotations
import saltext.mssql.states.win_mssql_protocol_mod as protocol_state
import saltext.mssql.states.win_mssql_protocol_tcpip_mod as tcp_state

def test_protocol_managed_is_idempotent(monkeypatch):
    monkeypatch.setattr(protocol_state, "__salt__", {
        "win_mssql_windows.protocol_info": lambda instance: {
            "result": True, "protocols": {"tcp": {"enabled": True}}
        }
    }, raising=False)
    monkeypatch.setattr(protocol_state, "__opts__", {}, raising=False)
    result = protocol_state.managed("tcp", True)
    assert result["result"] is True
    assert result["changes"] == {}

def test_tcpip_state_plans_port_change(monkeypatch):
    monkeypatch.setattr(tcp_state, "__salt__", {
        "win_mssql_windows.protocol_info": lambda instance: {
            "result": True, "protocols": {"tcp": {"enabled": True, "ip_all": {"tcp_port": "", "dynamic_ports": "0"}}}
        }
    }, raising=False)
    monkeypatch.setattr(tcp_state, "__opts__", {"test": True}, raising=False)
    result = tcp_state.managed(port=1433)
    assert result["result"] is None
    assert result["changes"]["tcp_port"]["new"] == "1433"
