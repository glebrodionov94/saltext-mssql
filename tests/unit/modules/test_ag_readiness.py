"""Local AG readiness: fake only the connection, SQL transport and clock."""

from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _ha

CAPS = {
    "major": 16, "engine": 3, "edition": "Enterprise", "server_name": "SQL02",
    "instance_name": "MSSQLSERVER", "metadata": 1, "server_state": 1, "hadr": 1,
    "performance_state": 1,
}
READY = {
    "group_id": "11111111-1111-1111-1111-111111111111",
    "replica_id": "22222222-2222-2222-2222-222222222222",
    "group_database_id": "33333333-3333-3333-3333-333333333333",
    "database_id": 7, "group_name": "SalesAG", "database_name": "Sales",
    "replica_server_name": "SQL02", "local_role": "SECONDARY", "cluster_type": 0,
    "is_contained": 0, "is_distributed": 0, "connected_state_desc": "CONNECTED",
    "synchronization_state_desc": "SYNCHRONIZED", "is_suspended": False,
    "synchronization_health_desc": "HEALTHY", "database_state_desc": "ONLINE",
}


@pytest.fixture
def lab(monkeypatch):
    assert find_spec("saltext.mssql.modules.win_mssql_readiness_mod"), "missing readiness API"
    from saltext.mssql.modules import win_mssql_readiness_mod as api

    conn = Mock()
    connect = Mock(return_value=conn)
    read = Mock(side_effect=[{"columns": list(CAPS), "rows": [CAPS]}, {"columns": list(READY), "rows": [READY]}])
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", connect)
    monkeypatch.setattr(_ha, "execute_query", read)
    return SimpleNamespace(check=api.ag_database, read=read, conn=conn, connect=connect)


def test_local_synchronized(lab):
    ret = lab.check("SalesAG", "Sales", "SECONDARY")
    assert ret == {"result": True, "ready": True, "status": "ready", "attempts": 1}
    lab.connect.assert_called_once_with("MSSQLSERVER", {}, 10, "master")
    lab.conn.close.assert_called_once_with()
    assert lab.conn.timeout == 10
    assert lab.read.call_count == 2
    for call in lab.read.call_args_list:
        assert call.args[1].strip().startswith("SELECT")
    _, sql, params = lab.read.call_args.args
    assert params == ("SalesAG", "Sales") and "Sales" not in sql
    assert sql.count("is_local = 1") == 2
    assert "d.group_database_id = a.group_database_id" in sql
    assert "r.replica_id = s.replica_id" in sql
    assert "VIEW SERVER PERFORMANCE STATE" in sql


@pytest.mark.parametrize("options", [
    {"group": ""}, {"database": " sales"}, {"database": "a\nb"}, {"database": None},
    {"group": "x" * 129}, {"expected_role": "RESOLVING"}, {"expected_role": True},
    {"instance_name": r"remote\SQL"}, {"timeout": True}, {"timeout": -1}, {"timeout": 601},
    {"timeout": "10"}, {"poll_interval": 0}, {"poll_interval": 61}, {"poll_interval": 1.5},
])
def test_invalid_before_connect(lab, options):
    args = dict(group="SalesAG", database="Sales", expected_role="SECONDARY")
    ret = lab.check(**{**args, **options})
    assert ret == {"result": False, "ready": False, "status": "invalid_input", "attempts": 0}
    lab.connect.assert_not_called()


@pytest.mark.parametrize("override, status", [
    ({"local_role": "PRIMARY"}, "wrong_role"), ({"local_role": None}, "wrong_role"),
    ({"group_name": "salesAG"}, "identity_mismatch"),
    ({"database_name": "OTHER"}, "identity_mismatch"),
    ({"replica_server_name": "OTHER"}, "identity_mismatch"),
    ({"group_id": None}, "identity_mismatch"), ({"database_id": True}, "identity_mismatch"),
    ({"connected_state_desc": "DISCONNECTED"}, "disconnected"),
    ({"is_suspended": True}, "unavailable"), ({"is_suspended": None}, "unavailable"),
    ({"database_state_desc": "OFFLINE"}, "unavailable"),
    ({"synchronization_health_desc": "NOT_HEALTHY"}, "unavailable"),
    ({"synchronization_state_desc": "SYNCHRONIZING"}, "synchronizing"),
    ({"synchronization_state_desc": "NOT SYNCHRONIZING"}, "unavailable"),
    ({"cluster_type": 1}, "unsupported"), ({"is_distributed": None}, "unsupported"),
])
def test_unready_local(lab, override, status):
    lab.read.side_effect = [{"columns": list(CAPS), "rows": [CAPS]}, {"columns": list(READY), "rows": [{**READY, **override}]}]
    ret = lab.check("SalesAG", "Sales", "SECONDARY")
    assert ret == {"result": False, "ready": False, "status": status, "attempts": 1}


@pytest.mark.parametrize("response", [
    {"rows": []}, {"columns": list(READY), "rows": [READY, READY]}, RuntimeError("SECRET: provider"),
])
def test_no_visibility(lab, response, caplog):
    lab.read.side_effect = [{"columns": list(CAPS), "rows": [CAPS]}, response]
    ret = lab.check("SalesAG", "Sales", "SECONDARY")
    assert ret["status"] in ("not_visible", "read_failed") and ret["result"] is False
    assert "SECRET" not in str(ret) + caplog.text
    lab.conn.close.assert_called_once_with()


@pytest.fixture
def clock(monkeypatch):
    from saltext.mssql.modules import win_mssql_readiness_mod as api

    timer = Mock(now=0)
    timer.time_ns.return_value = 1_800_000_000_000_000_000
    timer.monotonic.side_effect = lambda: timer.now
    timer.sleep.side_effect = lambda delay: setattr(timer, "now", timer.now + delay)
    monkeypatch.setattr(api, "time", timer, raising=False)
    return timer


PENDING = dict(READY, synchronization_state_desc="SYNCHRONIZING",
               synchronization_health_desc="PARTIALLY_HEALTHY")


def _sequence(lab, *rows):
    lab.read.side_effect = [{"columns": list(CAPS), "rows": [CAPS]}] + [{"columns": list(READY), "rows": [r] if r else []} for r in rows]


def test_converges(lab, clock):
    _sequence(lab, PENDING, READY)
    ret = lab.check("SalesAG", "Sales", "secondary", timeout=6, poll_interval=2)
    assert ret == {"result": True, "ready": True, "status": "ready", "attempts": 2}
    lab.connect.assert_called_once_with("MSSQLSERVER", {}, 6, "master")
    clock.sleep.assert_called_once_with(2)
    assert lab.conn.timeout == 4
    assert lab.read.call_args_list[1] == lab.read.call_args_list[2]


@pytest.mark.parametrize("override, status", [
    ({k: "44444444-4444-4444-4444-444444444444"}, "identity_mismatch")
    for k in ("group_id", "replica_id", "group_database_id")
] + [({"database_id": 8}, "identity_mismatch"), ({"local_role": "PRIMARY"}, "wrong_role"),
     ({"connected_state_desc": None}, "disconnected"), (None, "not_visible")])
def test_interrupted_rejoin(lab, clock, override, status):
    _sequence(lab, PENDING, dict(READY, **override) if override else None, READY)
    ret = lab.check("SalesAG", "Sales", "SECONDARY", timeout=30)
    assert ret == {"result": False, "ready": False, "status": status, "attempts": 2}
    clock.sleep.assert_called_once_with(5)


def test_timeout_no_late_query(lab, clock):
    _sequence(lab, PENDING, PENDING, READY)
    ret = lab.check("SalesAG", "Sales", "SECONDARY", timeout=7)
    assert ret == {"result": False, "ready": False, "status": "timeout", "attempts": 2}
    assert clock.now == 7 and lab.read.call_count == 3


def test_discard_late_success(lab, clock):
    def slow(conn, sql, params):
        if params:
            clock.now = 4
            return {"columns": list(READY), "rows": [READY]}
        return {"columns": list(CAPS), "rows": [CAPS]}

    lab.read.side_effect = slow
    ret = lab.check("SalesAG", "Sales", "SECONDARY", timeout=3)
    assert ret["status"] == "timeout" and ret["result"] is False
    clock.sleep.assert_not_called()


def test_primary_older_version(lab):
    lab.read.side_effect = [
        {"columns": list(CAPS), "rows": [dict(CAPS, major=12, instance_name="DEV", server_name=r"SQL01\DEV")]},
        {"columns": list(READY), "rows": [dict(READY, local_role="PRIMARY", replica_server_name=r"SQL01\DEV")]},
    ]
    assert lab.check("SalesAG", "Sales", "PRIMARY", instance_name="DEV")["ready"] is True
    sql = lab.read.call_args.args[1]
    for key in ("g.is_contained", "g.cluster_type", "g.is_distributed", "PERFORMANCE STATE"):
        assert key not in sql


@pytest.mark.parametrize("override", [
    {"instance_name": "OTHER"}, {"metadata": None}, {"server_state": 0}, {"hadr": 0},
])
def test_preflight_stops_before_snapshot(lab, override):
    lab.read.side_effect = [{"columns": list(CAPS), "rows": [dict(CAPS, **override)]}, {"columns": list(READY), "rows": [READY]}]
    ret = lab.check("SalesAG", "Sales", "SECONDARY")
    assert ret["result"] is False and ret["attempts"] == 0
    assert lab.read.call_count == 1
    lab.conn.close.assert_called_once_with()


@pytest.mark.parametrize("override, status", [
    ({"hadr": 0}, "hadr_disabled"),
    ({"hadr": None}, "hadr_unknown"),
    ({"hadr": 2}, "hadr_unknown"),
    ({"metadata": None}, "permission_denied"),
    ({"server_state": 0}, "permission_denied"),
    ({"performance_state": 0}, "permission_denied"),
    ({"performance_state": None}, "permission_denied"),
    ({"engine": 4}, "unsupported"),
    ({"major": 12, "engine": 2}, "unsupported"),
    ({"edition": "Web Edition", "engine": 2}, "unsupported"),
    ({"major": 10}, "unsupported"),
])
def test_preflight_diagnostics(lab, clock, override, status):
    lab.read.side_effect = [{"columns": list(CAPS), "rows": [dict(CAPS, **override)]}]
    ret = lab.check("SalesAG", "Sales", "SECONDARY", timeout=30, include_evidence=True)
    assert ret == {"result": False, "ready": False, "status": status, "attempts": 0}
    assert lab.read.call_count == 1
    assert "VIEW SERVER PERFORMANCE STATE" in lab.read.call_args.args[1]
    clock.sleep.assert_not_called()
    lab.conn.close.assert_called_once_with()


def test_management_disabled_hadr_contract(lab):
    disabled = dict(CAPS, hadr=0)
    lab.read.side_effect = [{"columns": list(CAPS), "rows": [disabled]}] * 2
    assert _ha.capabilities(lab.conn, "always_on") == disabled
    with pytest.raises(RuntimeError, match="Always On is not active"):
        _ha.capabilities(lab.conn, "database")


@pytest.mark.parametrize("snapshot", [True, False])
@pytest.mark.parametrize("category, status", [
    ("permission_denied", "permission_denied"),
    ("replication_not_installed", "read_failed"),
    (None, "read_failed"),
])
def test_read_errors_are_allowlisted(lab, clock, caplog, snapshot, category, status):
    from saltext.mssql.utils._odbc import ODBCError

    error = ODBCError("SECRET Always On is not active. permission_denied")
    error.classification = category
    lab.read.side_effect = ([{"columns": list(CAPS), "rows": [CAPS]}] if snapshot else []) + [error]
    ret = lab.check("SalesAG", "Sales", "SECONDARY", timeout=60, include_evidence=True)
    assert ret == {"result": False, "ready": False, "status": status, "attempts": int(snapshot)}
    assert lab.read.call_count == 1 + int(snapshot)
    assert "SECRET" not in str(ret) + caplog.text
    clock.sleep.assert_not_called()
    lab.conn.close.assert_called_once_with()


def test_performance_permission_is_only_needed_for_active_2022_dmv_reads(lab):
    lab.read.side_effect = [
        {"columns": list(CAPS), "rows": [dict(CAPS, hadr=0, performance_state=0)]},
        {"columns": list(CAPS), "rows": [dict(CAPS, major=15, performance_state=None)]},
        {"columns": list(READY), "rows": [READY]},
    ]
    assert lab.check("SalesAG", "Sales", "SECONDARY")["status"] == "hadr_disabled"
    assert lab.check("SalesAG", "Sales", "SECONDARY")["ready"] is True
    assert lab.read.call_count == 3


@pytest.mark.parametrize("response", [
    {"rows": []}, {"columns": list(CAPS), "rows": [CAPS, CAPS]}, ValueError("SECRET: unsupported"),
    RuntimeError("Always On is not active"),
])
def test_unexpected_preflight_failure_does_not_infer_disabled(lab, response, caplog):
    lab.read.side_effect = [response]
    result = lab.check("SalesAG", "Sales", "SECONDARY")
    assert result == {"result": False, "ready": False, "status": "read_failed", "attempts": 0}
    assert "SECRET" not in caplog.text
    lab.conn.close.assert_called_once_with()
