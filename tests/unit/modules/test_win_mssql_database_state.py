"""Exercise the local database state API against a recording ODBC boundary."""

from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_database_state_mod as api
from saltext.mssql.utils import _database_state as db


@pytest.fixture
def catalog(monkeypatch):
    monkeypatch.setenv("COMPUTERNAME", "LAB")
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    connect = Mock()
    monkeypatch.setattr(api, "connect", connect)
    cursor = connect.return_value.cursor.return_value
    cursor.nextset.return_value = False
    current = dict(name="Sales]01", database_id=7, created="2025-01-02 01:02:03.123",
                   state_desc="ONLINE", eligible=1, busy=0, accessible=1, host="LAB",
                   instance="MSSQLSERVER", major=15, engine=2, is_admin=1)
    query = Mock(return_value={"rows": [current]})
    monkeypatch.setattr(db, "execute_query", query)
    return current, connect, query, cursor


def test_preview_and_noop(catalog):
    current, connect, query, cursor = catalog
    plan = api.manage(current["name"], "OFFLINE", test=True, allow_offline=True)
    assert plan["result"] is True and not plan["changes"] and plan["status"] == "planned"
    assert plan["plan"] == {"state": {"old": "ONLINE", "new": "OFFLINE"}}
    connect.assert_called_once_with("MSSQLSERVER", {}, 10, "master")
    assert query.call_args.args[2] == (current["name"],)
    sql = query.call_args.args[1]
    assert "ALTER DATABASE" not in sql
    for guard in ("d.replica_id IS NULL", "d.group_database_id IS NULL", "IsHadrEnabled",
                  "IsClustered", "sys.database_mirroring", "sys.database_mirroring_endpoints",
                  "log_shipping_primary_databases", "log_shipping_secondary_databases",
                  "is_published = 0", "is_merge_published = 0", "is_distributor = 0",
                  "sys.sysdatabases", "category = 0", "is_cdc_enabled = 0",
                  "source_database_id IS NULL", "source_database_id = d.database_id",
                  "is_read_only = 0", "is_in_standby = 0", "user_access = 0",
                  "is_auto_close_on = 0", "sys.dm_exec_sessions", "sys.dm_exec_requests",
                  "sys.dm_tran_locks", "HAS_DBACCESS", "IS_SRVROLEMEMBER('sysadmin')"):
        assert guard in sql
    for options in ({"test": True}, {"confirm": True}):
        ret = api.manage(current["name"], "ONLINE", **options)
        assert ret["result"] is True and ret["changes"] == {}
    cursor.execute.assert_not_called()


@pytest.mark.parametrize("inputs", [
    {}, {"confirm": 1}, {"confirm": "True"}, {"test": 0}, {"test": None},
    {"test": "False"}, {"test": 1}, {"allow_offline": "true"}, {"allow_offline": 1},
    {"allow_offline": False}, {"allow_offline": None}, {"desired": "EMERGENCY"},
    {"desired": "ONLINE; DROP DATABASE Sales"}, {"desired": None},
    {"instance_name": "other\\node"}, {"name": "TEMPdb"}, {"name": "msdb"},
    {"name": "model"}, {"name": "master"}, {"name": "mssqlsystemresource"},
    {"name": ""}, {"name": "abc "}, {"name": "x\n"}, {"name": "a\x00b"},
    {"name": "a" * 129}, {"name": "\U00010000" * 65}, {"name": None},
])
def test_invalid_before_connection(catalog, inputs):
    current, connect, _, _ = catalog
    options = dict(name=current["name"], desired="OFFLINE", confirm=True, allow_offline=True)
    if not inputs:
        options.pop("confirm")
    ret = api.manage(**{**options, **inputs})
    assert ret["result"] is False and ret["changes"] == {}
    connect.assert_not_called()


def test_preview_requires_offline_consent(catalog):
    current, connect, _, _ = catalog
    assert api.manage(current["name"], "OFFLINE", test=True)["result"] is False
    connect.assert_not_called()


@pytest.mark.parametrize("drift", [
    {"name": "SALES]01"}, {"database_id": 4}, {"database_id": 32767}, {"created": None},
    {"eligible": 0}, {"eligible": None}, {"busy": 1}, {"busy": None}, {"accessible": None},
    {"state_desc": "SUSPECT"}, {"state_desc": "RECOVERING"}, {"state_desc": "RESTORING"},
    {"state_desc": "RECOVERY_PENDING"}, {"state_desc": "EMERGENCY"}, {"state_desc": None},
    {"host": "other"}, {"instance": "other"}, {"major": 13}, {"major": 18},
    {"engine": 5}, {"engine": None}, {"is_admin": 0}, {"is_admin": None},
])
def test_unsafe_inventory_never_transitions(catalog, drift):
    current, _, _, cursor = catalog
    current.update(drift)
    for test in (False, True):
        ret = api.manage("Sales]01", "OFFLINE", test=test, confirm=True, allow_offline=True)
        assert ret["result"] is False and ret["changes"] == {}
    cursor.execute.assert_not_called()


def test_unreadable_identity_never_transitions(catalog):
    current, _, query, cursor = catalog
    for rows in ([], [current, current], [{}]):
        query.return_value = {"rows": rows}
        ret = api.manage("Sales]01", "OFFLINE", confirm=True, allow_offline=True)
        assert ret["result"] is False
    cursor.execute.assert_not_called()


def test_busy_online_noop(catalog):
    current, _, _, cursor = catalog
    current["busy"] = 1
    ret = api.manage(current["name"], "ONLINE", confirm=True)
    assert ret["result"] is True and not ret["changes"]
    cursor.execute.assert_not_called()


@pytest.mark.parametrize("old,new", [("ONLINE", "OFFLINE"), ("OFFLINE", "ONLINE")])
def test_guarded_transition_and_repeat(catalog, old, new):
    current, connect, query, cursor = catalog
    current.update(state_desc=old, accessible=int(old == "ONLINE"))
    updated = dict(current, state_desc=new, accessible=int(new == "ONLINE"))
    query.side_effect = [{"rows": [row]} for row in (current, current, updated, updated)]
    options = dict(name=current["name"], desired=new, allow_offline=new == "OFFLINE")
    plan = api.manage(**options, test=True)
    assert plan["result"] is True and not plan["changes"] and plan["status"] == "planned"
    cursor.execute.assert_not_called()
    result = api.manage(**options, confirm=True)
    assert result["result"] is True and result["changes"] == plan["plan"]
    assert result["phase"] == "complete" and not result["uncertain"]
    assert query.call_count == 3
    assert connect.return_value.timeout == 30
    repeat = api.manage(**options, confirm=True)
    assert repeat["result"] is True and not repeat["changes"]
    cursor.execute.assert_called_once()
    cursor.nextset.assert_called_once()
    sql, params = cursor.execute.call_args.args
    assert f"ALTER DATABASE [Sales]]01] SET {new} WITH NO_WAIT;" in sql
    assert not any(token in sql.upper() for token in ("ROLLBACK", "KILL", "SINGLE_USER"))
    assert "IF NOT EXISTS" in sql and "THROW" in sql
    assert "eligible = 1" in sql and "busy = 0" in sql and "sys.dm_exec_sessions" in sql
    assert params == (current["name"], current["database_id"], current["created"], old)


@pytest.mark.parametrize("drift", [
    {"state_desc": "OFFLINE"}, {"state_desc": "RECOVERING"}, {"accessible": 0},
    {"database_id": 9}, {"name": "SALES]01"}, {"created": "2026-03-04 01:02:03.123"},
    {"eligible": 0}, None,
])
def test_failure_on_unverified_recovery(catalog, drift):
    current, _, query, cursor = catalog
    before = dict(current, state_desc="OFFLINE", accessible=0)
    rows = [] if drift is None else [dict(current, **drift)]
    query.side_effect = [{"rows": [before]}, {"rows": rows}]
    result = api.manage(current["name"], "ONLINE", confirm=True)
    assert result["result"] is False and result["changes"] == {}
    assert result["phase"] == "verify" and result["uncertain"]
    assert "verify" in result["comment"].lower()
    cursor.execute.assert_called_once()
    assert query.call_count == 2


@pytest.mark.parametrize("failure", ["connect", "inspect", "execute", "nextset", "readback"])
def test_errors_are_sanitized_and_never_replayed(catalog, failure, caplog):
    current, connect, query, cursor = catalog
    error = RuntimeError("credential-sentinel")
    if failure == "connect":
        connect.side_effect = error
    elif failure == "inspect":
        query.side_effect = error
    elif failure == "readback":
        query.side_effect = [{"rows": [current]}, error]
    else:
        getattr(cursor, failure).side_effect = error
        query.side_effect = [{"rows": [current]}, {"rows": [dict(current, state_desc="OFFLINE")]}]
    ret = api.manage(current["name"], "OFFLINE", confirm=True, allow_offline=True)
    assert ret["result"] is False and not ret["changes"]
    assert "credential-sentinel" not in repr(ret) + caplog.text
    if failure in ("connect", "inspect"):
        cursor.execute.assert_not_called()
    else:
        cursor.execute.assert_called_once()
        assert "verify" in ret["comment"].lower()
