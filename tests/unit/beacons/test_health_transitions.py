"""Exercise health transitions via the public beacon API with a local cursor double."""
from concurrent.futures import Future
from datetime import datetime, timedelta
from importlib import import_module
from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _monitoring

CASES = [
    ("ag", "PrivateGroup", (1, 0), (1, 2), "unhealthy"),
    ("replication", 55, (30000, 300, 3), (29999, 300, 3), "lag"),
    ("endpoint", "PrivateEndpoint", (2,), (0,), "not_started"),
    ("security", "xp_cmdshell", (1,), (0,), "drift"),
    ("audit", "PrivateAudit", (1, 2), (1, 1), "failed"),
    ("audit", "PrivateAudit", (0, None), (1, 1), "disabled"),
]


def _reader(monkeypatch):
    conn = Mock()
    monkeypatch.setattr(_monitoring._connection, "connect", lambda **kw: conn)
    return conn.cursor.return_value


@pytest.mark.parametrize(
    "kind,target,permission,legacy",
    [
        ("ag", "PrivateGroup", "VIEW SERVER PERFORMANCE STATE", True),
        ("audit", "PrivateAudit", "VIEW SERVER SECURITY STATE", True),
        ("endpoint", "PrivateEndpoint", "VIEW SERVER SECURITY STATE", False),
        ("security", "xp_cmdshell", "VIEW SERVER PERFORMANCE STATE", False),
        ("replication", 55, "VIEW ANY DATABASE", False),
    ],
)
def test_denied_probe_stops_before_target(monkeypatch, kind, target, permission, legacy):
    opts = _monitoring._options(kind, [{"target": target}])
    cursor = _reader(monkeypatch)
    cursor.fetchone.return_value = ("unavailable",)
    assert _monitoring._sample(kind, opts, {}) == {"instance": "unavailable"}
    cursor.execute.assert_called_once()
    probe, *args = cursor.execute.call_args.args
    assert "VIEW ANY DEFINITION" in probe
    assert permission in probe
    assert ("'VIEW SERVER STATE'" in probe) is legacy
    if kind == "replication":
        assert args == ["distribution", "distribution"]
        assert probe.count("?") == len(args)
        assert probe.index(permission) < probe.index("is_distributor")
        assert "is_distributor IS NULL" in probe
        assert "state <> 0" in probe
    else:
        assert ">= 16" in probe
        assert not args


def _poller(monkeypatch, kind, target, recover=True):
    """Submit one completed cursor sample, then collect it on the next poll."""
    beacon = import_module(f"saltext.mssql.beacons.win_mssql_{kind}_mod")
    monkeypatch.setattr(beacon, "__context__", {}, raising=False)
    monkeypatch.setattr(beacon, "__salt__", {}, raising=False)
    config = [{"target": target}, {"tag": "check1"}, {"emit_recovery": recover}]
    cursor = _reader(monkeypatch)
    pending = Future()

    def submit(*args):
        nonlocal pending
        pending = Future()
        return pending

    monkeypatch.setattr(_monitoring, "_submit", submit)
    assert beacon.beacon(config) == []
    opts = _monitoring._options(kind, config)

    def poll(row=None, *, probe="ready"):
        cursor.reset_mock()
        if kind == "replication" and isinstance(row, tuple) and len(row) == 3:
            latency, age, status = row
            now = datetime(2026, 1, 1)
            observed = now - timedelta(seconds=age) if age is not None else None
            row = (latency, observed, status, now)
        cursor.fetchone.side_effect = [(probe,), row]
        try:
            pending.set_result(_monitoring._sample(kind, opts, {}))
        except PermissionError as exc:
            pending.set_exception(exc)
        assert cursor.execute.call_count == (2 if probe == "ready" else 1)
        if probe == "ready":
            query, bound = cursor.execute.call_args.args
            assert bound == target and "?" in query
        return beacon.beacon(config)

    return poll


def _event(kind, status, **data):
    return {"tag": f"check1/MSSQLSERVER/{status}", "status": status,
            "instance_name": "MSSQLSERVER", "resource": "check1", "metric": kind, **data}


@pytest.mark.parametrize("kind,target,bad,good,condition", CASES)
@pytest.mark.parametrize("recover", [True, False])
def test_incident_survives_permission_loss(monkeypatch, kind, target, bad, good, condition, recover):
    poll = _poller(monkeypatch, kind, target, recover)
    details = dict(value=30000, unit="ms", threshold=30000) if kind == "replication" else {}
    incident = [_event(kind, "incident", condition=condition, **details)]
    assert poll(good) == []
    assert poll(bad) == incident
    assert poll(bad) == []
    assert poll(probe="unavailable") == [_event(kind, "unavailable")]
    assert poll(probe="unavailable") == []
    assert poll(bad) == []
    assert poll(PermissionError("secret")) == [_event(kind, "unavailable")]
    assert poll(PermissionError("different secret")) == []
    assert poll(probe="unsupported") == [_event(kind, "unsupported")]
    assert poll(probe="unsupported") == []
    assert poll(None) == [_event(kind, "unconfigured")]
    assert poll(None) == []
    assert poll(bad) == []
    assert poll(good) == ([_event(kind, "recovery")] if recover else [])
    assert poll(good) == []
    assert poll(bad) == incident


def test_enabled_audit_without_status_is_not_a_confirmed_failure(monkeypatch):
    poll = _poller(monkeypatch, "audit", "PrivateAudit")
    disabled = [_event("audit", "incident", condition="disabled")]
    assert poll((0, None)) == disabled
    assert poll((1, None)) == [_event("audit", "unavailable")]
    assert poll((1, None)) == []
    assert poll((0, None)) == []
    assert poll((1, 3)) == [_event("audit", "incident", condition="failed")]
    assert poll((1, 1)) == [_event("audit", "recovery")]


def test_local_ag_role_does_not_clear_incident(monkeypatch):
    poll = _poller(monkeypatch, "ag", "PrivateGroup")
    assert poll((1, 2)) == []
    assert poll((0, None)) == [
        _event("ag", "role_changed", previous_role="primary", role="resolving"),
        _event("ag", "incident", condition="unhealthy"),
    ]
    assert poll((0, None)) == []
    assert poll((None, None)) == [_event("ag", "unavailable")]
    assert poll((2, 0)) == [
        _event("ag", "role_changed", previous_role="resolving", role="secondary")
    ]
    assert poll((2, 2)) == [_event("ag", "recovery")]
    assert poll((2, 2)) == []


def test_replication_lag_needs_fresh_evidence_to_recover(monkeypatch):
    poll = _poller(monkeypatch, "replication", 55)
    assert poll((32000, 1, 3)) == [
        _event("replication", "incident", condition="lag", value=32000, unit="ms", threshold=30000)
    ]
    assert poll((0, 301, 3)) == [_event("replication", "unavailable")]
    assert poll((0, -1, 3)) == []
    assert poll((None, None, None)) == []
    assert poll((-1, 5, 3)) == []
    assert poll((30000, 300, 3)) == []
    assert poll((0, 300, 3)) == [_event("replication", "recovery")]
    assert poll((0, 1, 3)) == []


@pytest.mark.parametrize("unexpected", ["healthy", "secret"])
def test_unknown_probe_result_cannot_recover_or_enter_payload(monkeypatch, unexpected):
    poll = _poller(monkeypatch, "endpoint", "PrivateEndpoint")
    assert poll((1,)) == [_event("endpoint", "incident", condition="not_started")]
    assert poll(probe=unexpected) == [_event("endpoint", "unavailable")]
    assert poll((2,)) == []
    assert poll((0,)) == [_event("endpoint", "recovery")]


@pytest.mark.parametrize("uncertain", [(0, 1, 1), (0, 1, None), (0, 1, 7), (0, 1)])
def test_replication_failure_survives_permission_loss_and_restart(monkeypatch, uncertain):
    poll = _poller(monkeypatch, "replication", 55)
    failure = [_event("replication", "incident", condition="failed")]
    unavailable = [_event("replication", "unavailable")]
    assert poll((0, 1, 6)) == failure
    assert poll(probe="unavailable") == unavailable
    assert poll(PermissionError("secret")) == []
    assert poll((0, 1, 6)) == []
    assert poll(uncertain) == unavailable
    assert poll((0, 1, 6)) == []
    assert poll((0, 1, 4)) == [_event("replication", "recovery")]
    assert poll((0, 1, 4)) == []
