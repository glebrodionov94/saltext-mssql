"""Local health beacon policies and sanitized event contracts."""
from concurrent.futures import Future
from datetime import datetime
from importlib import import_module
from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _monitoring

NOW = datetime(2026, 1, 1)
CASES = [
    ("ag", "PrivateAG", (1, 0), (1, 2)),
    ("replication", 55, (60000, NOW, 3, NOW), (12, NOW, 3, NOW)),
    ("endpoint", "PrivateEndpoint", (1,), (0,)),
    ("security", "xp_cmdshell", (1,), (0,)),
    ("audit", "PrivateAudit", (1, 2), (1, 1)),
    ("audit", "PrivateAudit", (0, None), (1, 1)),
]


@pytest.mark.parametrize("kind,target,bad,good", CASES)
def test_poll(kind, target, bad, good, monkeypatch):
    beacon = import_module(f"saltext.mssql.beacons.win_mssql_{kind}_mod")
    config = [{"target": target}, {"tag": "check1"}]
    assert beacon.validate(config)[0]
    assert not beacon.validate([])[0]
    assert not beacon.validate([{"target": "x;SQL" if kind in ("security", "replication") else ""}])[0]
    monkeypatch.setattr(beacon, "__context__", {}, raising=False)
    monkeypatch.setattr(beacon, "__salt__", {}, raising=False)
    conn = Mock()
    cursor = conn.cursor.return_value
    monkeypatch.setattr(_monitoring._connection, "connect", lambda **kw: conn)
    samples = iter([bad, bad, PermissionError("secret"), good, good, None, good, good])

    def submit(kind, opts, salt):
        future = Future()
        cursor.fetchone.side_effect = [("ready",), next(samples)]
        try:
            future.set_result(_monitoring._sample(kind, opts, {}))
        except Exception as exc:
            future.set_exception(exc)
        return future

    monkeypatch.setattr(_monitoring, "_submit", submit)
    events = [event for _ in range(8) for event in beacon.beacon(config)]
    assert [event["status"] for event in events] == [
        "incident", "unavailable", "recovery", "unconfigured", "recovery"
    ]
    assert "secret" not in str(events) and "Private" not in str(events)
    assert conn.timeout == 5


def test_local_role_change():
    opts = _monitoring._options("ag", [{"target": "lab"}])
    state = {}
    def events(row):
        return _monitoring._events("ag", opts, state, {"instance": row})
    assert not events((1, 2))
    assert events((2, 2))[0]["status"] == "role_changed"
    assert not events((2, 2))
    assert events("unsupported")[0]["status"] == "unsupported"
    assert not events("unsupported")


def test_replication_stale_and_invalid_database():
    beacon = import_module("saltext.mssql.beacons.win_mssql_replication_mod")
    assert not beacon.validate([{"target": 1}, {"distribution_database": "a].remote"}])[0]
    opts = _monitoring._options("replication", [{"target": 1}])
    events = _monitoring._events("replication", opts, {}, {"instance": (0, 301, 3)})
    assert events[0]["status"] == "unavailable"


def test_health_examples():
    from pathlib import Path
    import yaml

    doc = Path(__file__).resolve().parents[3] / "docs/topics/monitoring.md"
    config = yaml.safe_load(doc.read_text(encoding="utf8").split("```yaml")[2].split("```")[0])
    for kind, *_ in CASES:
        name = f"win_mssql_{kind}"
        beacon = import_module(f"saltext.mssql.beacons.{name}_mod")
        assert beacon.validate(config["beacons"][name])[0]
