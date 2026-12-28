"""Unit tests for the win_mssql_connection beacon."""
from __future__ import annotations

import pytest
from saltext.mssql.utils import _monitoring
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
    monkeypatch.setattr(beacon, "__salt__", {}, raising=False)
    sample = {"result": True, "connected": False}
    monkeypatch.setattr(_monitoring, "read_sample", lambda *args: (True, sample))
    assert beacon.beacon([{"instance_name": "MSSQLSERVER"}]) == []
    sample.update(connected=True, latency_ms=2.5)
    events = beacon.beacon([{"instance_name": "MSSQLSERVER"}])
    assert len(events) == 1
    assert events[0]["status"] == "up"




@pytest.mark.parametrize("cfg", [dict(timeout=v) for v in [True, 1.9, "5", float("inf"), 31]] + [
    dict(emit_recovery="false"), dict(emit_initial_down=1), dict(instance_name="bad/path"),
    dict(instance_name="bad\n"), dict(_beacon_name="bad/path"), dict(interval=True),
])
def test_invalid_policy_never_calls_provider(cfg, monkeypatch):
    monkeypatch.setattr(beacon, "__salt__", {}, raising=False)
    assert not beacon.validate([cfg])[0]
    assert beacon.beacon([cfg]) == []


def test_named_policies_and_redaction(monkeypatch, caplog):
    monkeypatch.setattr(beacon, "__context__", {}, raising=False)
    monkeypatch.setattr(beacon, "__salt__", {}, raising=False)
    sample = {"error": "SECRET", "latency_ms": "SECRET", "result": 1, "connected": True}
    monkeypatch.setattr(_monitoring, "read_sample", lambda *a: (True, sample), raising=False)
    cfg = [dict(instance_name="1#LAB", interval=10, beacon_module="win_mssql_connection")]
    assert beacon.validate(cfg)[0]
    assert not beacon.validate(cfg + [dict(interval=20)])[0]
    assert not beacon.beacon(cfg)
    named = cfg + [dict(_beacon_name="fast", emit_initial_down=True)]
    event, = beacon.beacon(named)
    assert event["status"] == "down" and event["previous_status"] is None
    assert event["error"] and event["latency_ms"] is None
    assert "SECRET" not in str(event) + caplog.text
    assert not beacon.beacon(named)
    sample.update(result=True)
    assert beacon.beacon(cfg)[0]["status"] == "up"
    assert beacon.beacon(named)[0]["status"] == "up"
