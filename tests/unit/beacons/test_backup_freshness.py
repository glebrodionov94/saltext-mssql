"""Per-database backup transitions and history access failures."""

import pytest

from saltext.mssql.beacons import win_mssql_backup_mod as beacon
from saltext.mssql.modules import win_mssql_mod as api


def row(name, full=None, log=None, model="FULL"):
    return dict(database_name=name, recovery_model=model, state="ONLINE",
                full_age=full, log_age=log,
                full_finish=None if full is None else "2026-01-01T10:00:00",
                log_finish=None if log is None else "2026-01-01T10:00:00")


@pytest.fixture
def data(monkeypatch):
    result = {"result": True, "databases": []}
    monkeypatch.setattr(beacon, "__context__", {}, raising=False)
    monkeypatch.setattr(beacon, "__salt__", {}, raising=False)
    monkeypatch.setattr(beacon._monitoring, "read_sample", lambda *args: (True, result))
    return result


def tags(**opts):
    return [event["tag"] for event in beacon.beacon([opts])]


def test_per_database_and_boundary(data):
    data["databases"] = [row("busy", 86400, 1800), row("old", 86401, 1801, "BULK_LOGGED"),
                         row("simple", model="SIMPLE")]
    assert tags() == ["MSSQLSERVER/old/full/stale", "MSSQLSERVER/old/log/stale",
                      "MSSQLSERVER/simple/full/missing"]
    assert tags() == []
    data["databases"][1]["full_age"] = 0
    assert tags() == ["MSSQLSERVER/old/full/healthy"]
    assert not tags()
    assert len(tags(instance_name="OTHER")) == 2


def test_failed_query_does_not_close_incidents(data):
    data["databases"] = [row("db", 0)]
    assert tags() == ["MSSQLSERVER/db/log/missing"]
    data["result"] = False
    assert tags() == ["MSSQLSERVER/*/history/unavailable"]
    assert not tags()
    data["result"] = True
    assert tags() == ["MSSQLSERVER/*/history/healthy"]
    data["databases"][0].update(log_age=1, log_finish="2026-01-01T10:00:00")
    assert tags() == ["MSSQLSERVER/db/log/healthy"]
    assert not tags()


def test_offline_and_suppressed_recovery(data):
    data["databases"] = [dict(row("db"), state="OFFLINE")]
    assert tags() == ["MSSQLSERVER/db/database/unavailable"]
    data["databases"] = [row("db", 1, 1)]
    assert not tags(emit_recovery=False)
    assert not tags()


@pytest.mark.parametrize("database", [None, "renamed"])
def test_beacon_matches_execution_backup_history(monkeypatch, database):
    calls = []

    def query(sql, params, **kwargs):
        calls.append((sql, params))
        return {"rows": []}

    monkeypatch.setattr(api, "_query", query)
    monkeypatch.setattr(beacon._monitoring, "execute_query", lambda conn, *args: query(*args))
    assert api.backup_freshness(database_name=database)["result"]
    beacon._monitoring._read_probe(None, "backup", {"database_name": database}, 0)
    execution, probe = calls
    sql, params = probe
    assert "b.database_guid = r.database_guid" in sql
    assert "r.database_guid IS NULL" in sql and "THEN 'UNKNOWN'" in sql
    assert ("d.name = ?" in sql) == (database is not None)
    assert params == (() if database is None else (database,))
    assert "b.is_snapshot = 0" in sql
    assert "b.database_name" not in sql
    assert probe == execution


def test_large_history_not_downloaded(monkeypatch):
    history = [("busy", i) for i in range(501)] + [("quiet", 90000)]

    def query(sql, params, **kwargs):
        assert params == ("quiet",)
        assert "d.name = ?" in sql and "500" not in sql
        assert "is_copy_only = 0" in sql and "is_damaged = 0" in sql
        assert "database_guid" in sql and "OUTER APPLY" in sql
        return {"rows": [row(name, age) for name, age in history if name == params[0]]}

    monkeypatch.setattr(api, "_query", query)
    result = api.backup_freshness(database_name="quiet")
    assert result["databases"] == [row("quiet", 90000)]


def test_query_failure_is_sanitized(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("sensitive")

    monkeypatch.setattr(api, "_query", fail)
    result = api.backup_freshness()
    assert not result["result"] and "sensitive" not in str(result)

