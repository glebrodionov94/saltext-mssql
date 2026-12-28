"""Exercise the endpoint state through the HA executor without connecting to SQL."""

from unittest.mock import MagicMock

import pytest

from saltext.mssql.modules import win_mssql_ha_mod as api
from saltext.mssql.states import win_mssql_endpoint_mod as endpoint
from saltext.mssql.utils import _ha


def row(**overrides):
    return {
        "name": "HADR", "endpoint_id": 65536, "endpoint_type": "DATABASE_MIRRORING",
        "state": "STOPPED", "port": 5022, "ip_address": None, "mirroring_role": "ALL",
        "owner": "sa", "in_use": 0, "forwarding": None, "forwarding_size": None, **overrides,
    }


@pytest.fixture
def catalog(monkeypatch):
    conn = MagicMock()
    cursor = conn.cursor.return_value
    cursor.nextset.return_value = False
    monkeypatch.setattr(api, "connect", lambda *args: conn)
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(endpoint, "__salt__", {"win_mssql_ha.manage": api.manage}, raising=False)
    monkeypatch.setattr(endpoint, "__opts__", {"test": False}, raising=False)
    answers = []

    cursor.execute.reads = []

    def query(connection, sql, params):
        result = answer_query(connection, sql, params)
        result["columns"] = list(result["rows"][0] if result["rows"] else row())
        return result

    def answer_query(connection, sql, params):
        cursor.execute.reads.append(sql)
        assert connection is conn and sql.count("?") == len(params)
        if "SERVERPROPERTY" in sql:
            return {"rows": [dict(major=16, engine=3, metadata=1, server_state=1, is_admin=1)]}
        if "OR e.endpoint_id = ?" in sql:
            assert params == ("HADR", 65536)
            return {"rows": [row(name="Renamed")] if answers.pop(0) == "renamed" else []}
        answer = answers.pop(0)
        if answer == "renamed":
            return {"rows": []}
        return {"rows": [] if answer is None else [answer.copy()]}

    monkeypatch.setattr(_ha, "execute_query", query)
    return answers, cursor.execute


def test_null_type_cannot_default_to_mirroring_drop(catalog):
    answers, execute = catalog
    answers.extend([row(), None])
    result = endpoint.absent("HADR", endpoint_type=None, allow_drop=True)
    execute.assert_not_called()
    assert result["result"] is False and "endpoint_type" in result["comment"]


@pytest.mark.parametrize("drift", [{"name": "hadr"}, {"state": "UNKNOWN"},
                                   {"endpoint_id": None}, {"port": None}])
def test_invalid_target_cannot_be_dropped(catalog, drift):
    answers, execute = catalog
    answers.extend([row(**drift), None])
    result = endpoint.absent("HADR", allow_drop=True)
    execute.assert_not_called()
    assert result["result"] is False


@pytest.mark.parametrize("drift", [{"endpoint_id": 65537}, {"owner": "other"},
                                   {"port": 5023}, {"name": "Other"}])
def test_start_must_verify_the_original_endpoint(catalog, drift):
    answers, execute = catalog
    answers.extend([row(), row(state="STARTED", **drift)])
    result = endpoint.present("HADR", settings=dict(state="STARTED"))
    execute.assert_called_once()
    assert result["result"] is False and result["changes"] == {}
    assert result["progress"]["completed"] == [1]


@pytest.mark.parametrize("action", ["stop", "disable", "rebind", "drop"])
@pytest.mark.parametrize("in_use", [1, None])
def test_disruption_refused_with_dependencies_or_unknown_usage(catalog, action, in_use):
    answers, execute = catalog
    answers.append(row(state="STOPPED" if action == "drop" else "STARTED", in_use=in_use))
    if action == "drop":
        result = endpoint.absent("HADR", allow_drop=True)
    else:
        opts = {"stop": {"state": "STOPPED"}, "disable": {"state": "DISABLED"},
                "rebind": {"port": 5100}}[action]
        result = endpoint.present("HADR", allow_disruption=True, settings=opts)
    execute.assert_not_called()
    assert result["result"] is False and "dependencies" in result["comment"]


def test_stop_before_drop(catalog):
    answers, execute = catalog
    answers.extend([row(state="STARTED"), None])
    result = endpoint.absent("HADR", allow_drop=True)
    execute.assert_not_called()
    assert result["result"] is False and "stop" in result["comment"]


@pytest.mark.parametrize("remove", [True, False])
def test_disruptive_batch_rechecks_dependency_and_identity(catalog, remove):
    answers, execute = catalog
    answers.extend([row(), None if remove else row(port=5100)])
    result = (endpoint.absent("HADR", allow_drop=True) if remove else
              endpoint.present("HADR", settings=dict(port=5100), allow_disruption=True))
    assert result["result"] is True, result
    execute.assert_called_once()
    sql = execute.call_args.args[0]
    for token in ("IF NOT EXISTS", "e.endpoint_id = 65536", "e.state_desc = N'STOPPED'",
                  "sys.availability_groups", "sys.database_mirroring", "THROW"):
        assert token in sql
    assert sql.index("THROW") < sql.index("DROP ENDPOINT" if remove else "ALTER ENDPOINT")


def test_create_checks_mirroring_role(catalog):
    answers, execute = catalog
    answers.extend([None, None, row(state="STARTED", mirroring_role="WITNESS")])
    result = endpoint.present("HADR")
    execute.assert_called_once()
    assert result["result"] is False and "role" in result["comment"]


def test_renamed_endpoint_does_not_verify_as_removed(catalog):
    answers, execute = catalog
    answers.extend([row(), "renamed"])
    result = endpoint.absent("HADR", allow_drop=True)
    execute.assert_called_once()
    assert result["result"] is False and "exact endpoint" in result["comment"]


def test_stopped_broker_forwarding_does_not_require_disruption(catalog):
    answers, execute = catalog
    broker = row(endpoint_type="SERVICE_BROKER", forwarding=False, forwarding_size=5)
    answers.extend([broker, broker, dict(broker, forwarding=True), dict(broker, forwarding=True)])
    opts = dict(endpoint_type="ServiceBroker", state="STOPPED", forwarding=True)
    endpoint.__opts__["test"] = True
    assert endpoint.present("HADR", settings=opts)["result"] is None
    execute.assert_not_called()
    endpoint.__opts__["test"] = False
    assert endpoint.present("HADR", settings=opts)["result"] is True
    repeat = endpoint.present("HADR", settings=opts)
    assert repeat["result"] is True and not repeat["changes"]
    execute.assert_called_once()


@pytest.mark.parametrize("func", [endpoint.present, endpoint.absent])
def test_null_endpoint_type_rejected_before_dispatch(monkeypatch, func):
    manage = MagicMock()
    monkeypatch.setattr(endpoint, "__salt__", {"win_mssql_ha.manage": manage}, raising=False)
    monkeypatch.setattr(endpoint, "__opts__", {}, raising=False)
    result = (func("HADR", settings={"endpoint_type": None}) if func is endpoint.present
              else func("HADR", endpoint_type=None))
    manage.assert_not_called()
    assert result["result"] is False and not result["changes"]


def test_guard_checks_owner_and_binding(catalog):
    answers, execute = catalog
    answers.extend([row(ip_address="::1"), row(ip_address="::1", state="STARTED")])
    result = endpoint.present("HADR", settings=dict(state="STARTED"))
    assert result["result"] is True
    sql = execute.call_args.args[0]
    assert "SUSER_NAME(e.principal_id)" in sql and "t.ip_address" in sql


def test_mirroring_does_not_require_broker_dmv(catalog):
    answers, execute = catalog
    answers.extend([row(), None])
    assert endpoint.absent("HADR", allow_drop=True)["result"] is True
    assert all("dm_broker_connections" not in sql for sql in execute.reads)
    assert "dm_broker_connections" not in execute.call_args.args[0]


def test_connected_broker_is_protected(catalog):
    answers, execute = catalog
    answers.append(row(endpoint_type="SERVICE_BROKER", in_use=1))
    result = endpoint.absent("HADR", endpoint_type="ServiceBroker", allow_drop=True)
    assert result["result"] is False and "dependencies" in result["comment"]
    assert "sys.dm_broker_connections" in execute.reads[-1]
    execute.assert_not_called()


def test_witness_dependencies_checked_in_snapshot_and_batch(catalog):
    answers, execute = catalog
    answers.extend([row(mirroring_role="WITNESS"), None])
    assert endpoint.absent("HADR", allow_drop=True)["result"] is True
    assert "sys.database_mirroring_witnesses" in execute.reads[1]
    assert "sys.database_mirroring_witnesses" in execute.call_args.args[0]
