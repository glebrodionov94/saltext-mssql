"""Operational checks: polling and transition contracts."""
from concurrent.futures import Future
from importlib import import_module
from unittest.mock import Mock

import pytest

CHECKS = "instance database storage performance blocking transaction_log".split()


def module(kind):
    return import_module(f"saltext.mssql.beacons.win_mssql_{kind}_mod")


@pytest.mark.parametrize("kind", CHECKS)
def test_contract(kind):
    beacon = module(kind)
    config = [{"interval": 30}, {"instance_name": "SQL01"}]
    if kind in ("database", "storage", "transaction_log"):
        config.append({"databases": ["master"]})
    assert beacon.validate(config)[0]
    for invalid in ({"timeout": True}, {"tag": "../x"}, {"threshold": -1},
                    {"databases": []}, {"databases": ["x"] * 33}, {"emit_recovery": 1},
                    {"server": "remote"}):
        assert not beacon.validate(config + [invalid])[0]
    assert not beacon.validate([{"interval": 0}])[0]
    assert not beacon.validate([{"instance_name": "x;y"}])[0]


def test_async_transitions(monkeypatch):
    from saltext.mssql.utils import _monitoring as monitor

    beacon = module("database")
    monkeypatch.setattr(beacon, "__context__", {}, raising=False)
    monkeypatch.setattr(beacon, "__salt__", {"pillar.get": lambda *args: {}}, raising=False)
    pending = []

    def submit(*args):
        pending.append(Future())
        return pending[-1]

    monkeypatch.setattr(monitor, "_submit", submit)

    def poll(instance="A", databases=("db",), recovery=True):
        return beacon.beacon([{"instance_name": instance}, {"databases": list(databases)},
                              {"emit_recovery": recovery}])

    assert poll() == poll() == []
    assert len(pending) == 1
    pending[-1].set_result({"db": 1})
    assert poll()[0]["tag"] == "database/A/incident"
    pending[-1].set_result({"db": 1})
    assert poll() == []
    pending[-1].set_exception(PermissionError("secret"))
    event = poll()[0]
    assert event["status"] == "unavailable" and "secret" not in str(event)
    pending[-1].set_result({})
    assert poll() == []
    pending[-1].set_result({"db": 1})
    assert poll() == []  # unresolved incident, not another alert
    pending[-1].set_result({"db": 0})
    assert poll("B", recovery=False) == []
    pending[-1].set_result({"db": 1})
    assert poll("B", recovery=False)[0]["instance_name"] == "B"
    pending[-1].set_result({"db": 0})
    assert not poll("B", recovery=False)
    assert poll()[0]["status"] == "recovery"
    pending[-1].set_result({"db": 1})
    assert not poll(databases=("other",))
    pending[-1].set_exception(TimeoutError())
    assert poll(databases=("other",))[0]["status"] == "unavailable"


@pytest.mark.parametrize("kind", CHECKS)
def test_bounded_sample(kind, monkeypatch):
    from saltext.mssql.utils import _monitoring as monitor

    conn = Mock()
    cursor = Mock()
    db = "db'new"
    per_db = kind in ("database", "storage", "transaction_log")
    cursor.fetchmany.return_value = [(db if per_db else "instance", 1)]

    def open_cursor():
        assert conn.timeout == 3
        return cursor

    conn.cursor.side_effect = open_cursor
    monkeypatch.setattr(monitor._connection, "connect", lambda **kw: conn)
    opts = monitor._options(kind, [{"timeout": 3}] + ([{"databases": [db]}] if per_db else []))
    assert list(monitor._sample(kind, opts, {}).values()) == [1]
    sql = cursor.execute.call_args.args[0]
    assert db not in sql and "sql_text" not in sql.lower()
    conn.close.assert_called_once()
    cursor.close.assert_called_once()


def test_permission_guards(monkeypatch):
    from saltext.mssql.utils import _monitoring as monitor

    conn = Mock()
    cursor = conn.cursor.return_value
    cursor.fetchmany.return_value = []
    monkeypatch.setattr(monitor._connection, "connect", lambda **kw: conn)
    monitor._sample("blocking", monitor._options("blocking", []), {})
    assert "VIEW SERVER PERFORMANCE STATE" in cursor.execute.call_args.args[0]
    monitor._sample("storage", monitor._options("storage", [{"databases": ["master"]}]), {})
    assert "VIEW ANY DEFINITION" in cursor.execute.call_args.args[0]


def test_examples():
    from pathlib import Path
    import yaml

    doc = Path(__file__).resolve().parents[3] / "docs/topics/monitoring.md"
    config = yaml.safe_load(doc.read_text(encoding="utf8").split("```yaml")[1].split("```")[0])
    for kind in CHECKS:
        assert module(kind).validate(config["beacons"]["win_mssql_" + kind])[0]
