"""Verify incomplete or unrecognized SQL evidence never clears an incident."""

from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _monitoring


@pytest.mark.parametrize(
    "kind,bad,uncertain,good",
    [
        ("audit", (False, None), (2, 1), (True, 1)),
        ("audit", (True, 3), ("0", 1), (True, 1)),
        ("audit", (True, 2), (True, 255), (True, 1)),
        ("audit", (True, 2), (True,), (True, 1)),
        ("audit", (True, 2), (True, True), (True, 1)),
        ("endpoint", (1,), (255,), (0,)),
        ("endpoint", (2,), (False,), (0,)),
        ("endpoint", (2,), (0, None), (0,)),
        ("endpoint", (2,), (), (0,)),
        ("ag", (2, 1), (2, 255), (2, 2)),
        ("ag", (2, 1), (True, 2), (2, 2)),
        ("ag", (2, 1), (2,), (2, 2)),
        ("ag", (2, 1), (2, 2, None), (2, 2)),
    ],
)
def test_unknown_sql_row_preserves_incident(monkeypatch, kind, bad, uncertain, good):
    opts = _monitoring._options(kind, [{"target": "private"}])
    states = {}
    conn = Mock()
    monkeypatch.setattr(_monitoring._connection, "connect", lambda **kw: conn)

    def poll(row):
        conn.cursor.return_value.fetchone.side_effect = [("ready",), row]
        sample = _monitoring._sample(kind, opts, {})
        events = _monitoring._events(kind, opts, states, sample)
        assert "private" not in str(events)
        return [event["status"] for event in events]

    assert poll(bad) == ["incident"]
    assert poll(uncertain) == ["unavailable"]
    assert poll(uncertain) == []
    assert poll(bad) == []
    assert poll(good) == ["recovery"]
    assert poll(good) == []


@pytest.mark.parametrize("kind", ["ag", "endpoint", "audit"])
def test_unknown_capability_cannot_fall_through_to_ready(monkeypatch, kind):
    conn = Mock()
    monkeypatch.setattr(_monitoring._connection, "connect", lambda **kw: conn)
    opts = _monitoring._options(kind, [{"target": "private"}])
    cursor = conn.cursor.return_value
    cursor.fetchone.return_value = ("unavailable",)
    assert _monitoring._sample(kind, opts, {}) == {"instance": "unavailable"}
    cursor.execute.assert_called_once()
    probe = " ".join(cursor.execute.call_args.args[0].split())
    assert "WHEN SERVERPROPERTY('ProductMajorVersion') IS NULL THEN 'unavailable'" in probe
    if kind == "ag":
        assert "SERVERPROPERTY('EngineEdition') IS NULL" in probe
        assert "SERVERPROPERTY('Edition') IS NULL" in probe
        assert "SERVERPROPERTY('IsHadrEnabled') IS NULL" in probe
        assert probe.index("'IsHadrEnabled') IS NULL") < probe.index("'unconfigured'")


@pytest.mark.parametrize("probe", [None, (), ("ready", None), ("ready", "secret")])
def test_invalid_probe_shape_stops_before_read(monkeypatch, probe):
    conn = Mock()
    monkeypatch.setattr(_monitoring._connection, "connect", lambda **kw: conn)
    opts = _monitoring._options("endpoint", [{"target": "private"}])
    cursor = conn.cursor.return_value
    cursor.fetchone.side_effect = [probe, (0,)]
    assert _monitoring._sample("endpoint", opts, {}) == {"instance": "unavailable"}
    cursor.execute.assert_called_once()


@pytest.mark.parametrize("unexpected", ["healthy", "secret"])
def test_only_confirmed_observation_can_recover(unexpected):
    opts = _monitoring._options("endpoint", [{"target": "private"}])
    states = {}

    def poll(sample):
        return _monitoring._events("endpoint", opts, states, {"instance": sample})

    assert poll((1,))[0]["status"] == "incident"
    events = poll(unexpected)
    assert unexpected not in str(events)
    assert [event["status"] for event in events] == ["unavailable"]
    assert poll((2,)) == []
    assert poll((0,))[0]["status"] == "recovery"
