"""Only trustworthy samples can reset beacon suppression."""
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from saltext.mssql.beacons import win_mssql_backup_mod as backup
from saltext.mssql.beacons import win_mssql_s3_mod as s3
from saltext.mssql.utils import _health, _monitoring


def bind(monkeypatch, beacon, key, result):
    query = Mock(return_value=(True, result))
    monkeypatch.setattr(beacon, "__context__", {}, raising=False)
    monkeypatch.setattr(beacon, "__salt__", {}, raising=False)
    monkeypatch.setattr(_monitoring, "read_sample", query)
    return query


def inventory(monkeypatch):
    row = dict(database_name="db", state="ONLINE", recovery_model="FULL",
               full_age=86401, log_age=1800, full_finish="2026-01-01", log_finish="2026-01-02")
    result = dict(result=True, databases=[row])
    bind(monkeypatch, backup, "backup_freshness", result)
    return result, row


def signals(**opts):
    return [(e["backup_type"], e["status"]) for e in backup.beacon([opts])]


@pytest.mark.parametrize("bad", [-1, False, float("nan"), "0", None])
def test_invalid_age_cannot_clear_stale_or_create_missing(monkeypatch, bad):
    _, row = inventory(monkeypatch)
    assert signals() == [("Full", "stale")]
    row["full_age"] = bad
    assert signals() == [("History", "unavailable")]
    assert not signals()
    row["full_age"] = 86401
    assert signals() == [("History", "healthy")]
    row["full_age"] = 86400
    assert signals() == [("Full", "healthy")]
    assert not signals()


@pytest.mark.parametrize("finish", [None, "2025-02-29", "invalid", 0, "2026-01-01X00:00:00"])
def test_invalid_finish_cannot_clear_stale(monkeypatch, finish):
    _, row = inventory(monkeypatch)
    assert signals() == [("Full", "stale")]
    row.update(full_age=0, full_finish=finish)
    assert signals() == [("History", "unavailable")]
    row.update(full_age=86401, full_finish="2026-01-01T04:05:06.123")
    assert signals() == [("History", "healthy")]


def test_invalid_batch_cannot_commit_partial_recovery(monkeypatch):
    result, row = inventory(monkeypatch)
    assert signals() == [("Full", "stale")]
    row["full_age"] = 1
    result["databases"].append({})
    assert signals() == [("History", "unavailable")]
    result["databases"][1] = dict(row, full_age=86401)
    assert not signals()
    result["databases"].pop()
    assert signals() == [("History", "healthy"), ("Full", "healthy")]


def test_named_backup_thresholds_do_not_cross_recover(monkeypatch):
    inventory(monkeypatch)
    assert signals(_beacon_name="daily") == [("Full", "stale")]
    assert not signals(_beacon_name="weekly", full_max_age=604800)
    assert not signals(_beacon_name="daily")


@pytest.mark.parametrize("invalid", [dict(emit_recovery="false"), dict(log_max_age=True),
                                     dict(full_max_age=1.5), dict(full_max_age=float("inf"))])
def test_invalid_backup_policy(monkeypatch, invalid):
    inventory(monkeypatch)
    assert not backup.validate([invalid])[0]
    assert not signals(**invalid)


@pytest.mark.parametrize("module", [backup, s3])
def test_history_policy_contract(module):
    cfg = [{"interval": 30}, {"beacon_module": module.__virtualname__}, {"_beacon_name": "fast"}]
    assert module.validate(cfg)[0]
    for bad in [{"interval": 10}, {"instance_name": []}, {"beacon_module": "wrong"}]:
        assert not module.validate(cfg + [bad])[0]
    assert not module.validate([{"interval": False}])[0]


def test_filtered_database_recovery_uses_same_scope_as_absence(monkeypatch):
    result, row = inventory(monkeypatch)
    result["databases"] = []
    assert signals(database_name="DB") == [("Database", "unavailable")]
    result["databases"] = [row]
    assert signals(database_name="DB") == [("Database", "healthy"), ("Full", "stale")]
    assert signals(database_name="DB") == []


@pytest.mark.parametrize("kind", ["storage", "transaction_log"])
@pytest.mark.parametrize("bad", [-1, float("nan"), float("inf"), False, "0", "duplicate"])
def test_invalid_disk_read_is_not_recovery(monkeypatch, kind, bad):
    conn = Mock()
    cursor = conn.cursor.return_value
    monkeypatch.setattr(_monitoring._connection, "connect", lambda **kw: conn)
    opts = _monitoring._options(kind, [{"databases": ["db", "other"]}, {"threshold": 8}])
    state = {}

    def poll(value):
        rows = [("db", value), ("other", 1)]
        if value == "duplicate":
            rows = [("db", 8), ("db", 1), ("other", 1)]
        cursor.fetchmany.return_value = rows
        return _monitoring._events(kind, opts, state, _monitoring._sample(kind, opts, {}))

    assert poll(8)[0]["status"] == "incident"
    event, = poll(bad)
    assert event["status"] == "unavailable" and event["value"] is None
    assert not poll(bad)
    assert not poll(8)
    assert poll(7.5)[0]["status"] == "recovery"
    assert not poll(0)


@pytest.mark.parametrize("bad", [(False,), (0.0,), (2,), ("1",)])
def test_security_requires_integer_bit(bad):
    opts = _monitoring._options("security", [{"target": "xp_cmdshell"}])
    state = {}
    assert _health.events("security", opts, state, (1,))[0]["condition"] == "drift"
    assert _health.events("security", opts, state, bad)[0]["status"] == "unavailable"
    assert not _health.events("security", opts, state, (1,))
    assert _health.events("security", opts, state, (0,))[0]["status"] == "recovery"


@pytest.mark.parametrize("bad", [(False, 1, 2), (float("nan"), 1, 2), (0, False, 2),
                                 (0, "1", 2), (0, 1, 2.0), (0, 1, 5.0), 1])
def test_replication_rejects_malformed_samples(bad):
    opts = _monitoring._options("replication", [{"target": 1}])
    state = {}
    assert _health.events("replication", opts, state, (30000, 1, 2))[0]["condition"] == "lag"
    assert _health.events("replication", opts, state, bad)[0]["status"] == "unavailable"
    assert not _health.events("replication", opts, state, (30000, 1, 2))
    assert _health.events("replication", opts, state, (0, 1, 2))[0]["status"] == "recovery"


def test_s3_unknown_history_neither_clears_nor_rearms_stale(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 27, 0, 0, 10, 500000, tzinfo=timezone.utc)

    monkeypatch.setattr(s3, "datetime", Clock)
    row = dict(device_prefix="s3://", backup_finish_date="2026-12-27T00:00:00Z")
    result = dict(result=True, backups=[row])
    bind(monkeypatch, s3, "backup_history", result)

    def poll():
        return [e["status"] for e in s3.beacon([{"max_age": 10}])]

    assert poll() == ["stale"]
    for value in ["2026-12-27T00:00:11Z", None, "invalid"]:
        row["backup_finish_date"] = value
        assert not poll()
    row["backup_finish_date"] = "2026-12-27T00:00:00Z"
    assert not poll()
    row["backup_finish_date"] = "2026-12-27T00:00:00.500Z"
    assert poll() == ["healthy"]
    assert not poll()


def test_s3_truncated_read_is_not_proof_of_absence(monkeypatch):
    result = dict(result=True, backups=[dict(device_prefix="local")] * 1000)
    bind(monkeypatch, s3, "backup_history", result)
    assert not s3.beacon([])
    result.pop("backups")
    assert not s3.beacon([])
    result["backups"] = []
    assert s3.beacon([])[0]["status"] == "missing"
    assert not s3.beacon([])


def test_unrelated_database_cannot_recover_filtered_incident(monkeypatch):
    _, row = inventory(monkeypatch)
    assert signals(database_name="db") == [("Full", "stale")]
    row.update(database_name="other", full_age=0)
    assert signals(database_name="db") == [("History", "unavailable")]
    row.update(database_name="db", full_age=86401)
    assert signals(database_name="db") == [("History", "healthy")]


def test_completed_incident_cannot_hide_a_dropped_disk_poll(monkeypatch):
    context = {}
    complete = Mock()
    complete.done.return_value = True
    complete.result.side_effect = [{"db": 8}, {"db": 8}, {"db": 0}]
    submit = Mock(side_effect=[complete, None, complete, complete, complete])
    monkeypatch.setattr(_monitoring, "_submit", submit)

    def poll():
        cfg = [{"databases": ["db"]}, {"threshold": 8}]
        return [e["status"] for e in _monitoring.poll("storage", cfg, context, {})]

    assert not poll()
    assert poll() == ["incident"]
    assert poll() == ["unavailable"]
    assert not poll()
    assert poll() == ["recovery"]


def test_s3_opt_in_unavailable_preserves_stale(monkeypatch):
    result = dict(result=True, backups=[dict(device_prefix="s3://",
                                            backup_finish_date="2001-01-01T10:00:00Z")])
    bind(monkeypatch, s3, "backup_history", result)
    cfg = [dict(emit_unavailable=True)]
    assert s3.validate(cfg)[0]
    assert s3.beacon(cfg)[0]["status"] == "stale"
    result.update(result=False)
    assert s3.beacon(cfg)[0]["status"] == "unavailable"
    assert not s3.beacon(cfg)
    result.update(result=True)
    assert not s3.beacon(cfg)
    result["backups"][0]["backup_finish_date"] = datetime.now(timezone.utc).isoformat()
    event, = s3.beacon(cfg)
    assert event["status"] == "healthy" and event["previous_status"] == "stale"


@pytest.mark.parametrize("name", ["1DEV", "#DEV", "TEST$", "_test"])
def test_local_selector_shared_across_policies(name):
    cfg = [{"instance_name": name}]
    assert backup.validate(cfg)[0] and s3.validate(cfg)[0]
    assert _monitoring.validate("instance", cfg)[0]


@pytest.mark.parametrize("kind", ["connection", "backup", "s3"])
def test_history_worker_sets_both_timeouts(monkeypatch, kind):
    conn = Mock()
    connect = Mock(return_value=conn)
    monkeypatch.setattr(_monitoring._connection, "connect", connect)
    cursor = conn.cursor.return_value
    cursor.description = [("connected",)]
    cursor.rowcount = 1
    cursor.__iter__ = Mock(return_value=iter([(1,)]))
    opts = dict(timeout=7, instance_name="1#LAB", database_name="ERP")
    result = _monitoring._sample(kind, opts, {})
    assert connect.call_args.kwargs["timeout"] == conn.timeout == 7
    sql, params = cursor.execute.call_args.args
    assert "ERP" not in sql
    if kind == "connection":
        assert result["connected"] is True
    else:
        assert "msdb.dbo.backupset" in sql and params == ("ERP",)
        if kind == "backup":
            assert "database_guid" in sql and "is_copy_only = 0" in sql and "is_damaged = 0" in sql
        else:
            assert "TOP (1000)" in sql
    conn.close.assert_called_once()


def test_pending_history_never_blocks_or_crosses_filters(monkeypatch):
    from concurrent.futures import Future

    old, new = Future(), Future()
    submit = Mock(side_effect=[old, new, None])
    monkeypatch.setattr(_monitoring, "_submit", submit)
    monkeypatch.setattr(backup, "__context__", {}, raising=False)
    monkeypatch.setattr(backup, "__salt__", {}, raising=False)
    assert not signals(database_name="one")
    assert not signals(database_name="one")
    assert submit.call_count == 1
    assert not signals(database_name="two")
    old.set_result(dict(result=True, databases=[]))
    assert not signals(database_name="two")
    new.set_result(dict(result=True, databases=[]))
    assert signals(database_name="two") == [("Database", "unavailable")]
