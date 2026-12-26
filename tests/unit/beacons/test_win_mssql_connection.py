"""Unit tests for the win_mssql_connection beacon."""
from __future__ import annotations
import saltext.mssql.beacons.win_mssql_connection_mod as beacon

def test_validate_accepts_supported_options():
    assert beacon.validate([{"instance_name": "MSSQLSERVER", "timeout": 3}])[0] is True

def test_validate_rejects_unknown_options():
    valid, message = beacon.validate([{"server": "remote-sql"}])
    assert valid is False
    assert "Unknown" in message

def test_beacon_emits_only_on_state_transition(monkeypatch):
    context = {}
    monkeypatch.setattr(beacon, "__context__", context, raising=False)
    monkeypatch.setattr(beacon, "__salt__", {
        "win_mssql.ping": lambda **kwargs: {"result": True, "connected": False},
    }, raising=False)
    assert beacon.beacon([{"instance_name": "MSSQLSERVER"}]) == []
    monkeypatch.setattr(beacon, "__salt__", {
        "win_mssql.ping": lambda **kwargs: {"result": True, "connected": True, "latency_ms": 2.5},
    }, raising=False)
    events = beacon.beacon([{"instance_name": "MSSQLSERVER"}])
    assert len(events) == 1
    assert events[0]["status"] == "up"
