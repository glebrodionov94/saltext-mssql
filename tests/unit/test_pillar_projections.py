"""Pillar snapshots must not turn failed compilation into Windows authentication."""

import sys
from unittest.mock import MagicMock, Mock

import pytest

from saltext.mssql.modules import win_mssql_mod as api
from saltext.mssql.utils import _connection

MARKER = "SyntheticPillarFailure44"
DRIVER = "ODBC Driver 18 for SQL Server"


@pytest.fixture
def driver(monkeypatch):
    provider = MagicMock()
    provider.drivers.return_value = [DRIVER]
    monkeypatch.setitem(sys.modules, "pyodbc", provider)
    monkeypatch.setattr(_connection, "require_windows", lambda: None)
    return provider


def inventory(monkeypatch, pillar, workers):
    data = {"result": True, "instances": [{"name": "ERP"}, {"name": "BI"}],
            "odbc_drivers": [DRIVER]}
    monkeypatch.setattr(api, "discover", lambda: data)
    monkeypatch.setattr(api, "__pillar__", pillar, raising=False)
    return api.inventory(max_workers=workers)


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("pillar", [
    {"_errors": [MARKER]},
    {"_errors": [MARKER], "win_mssql": {"instances": {"ERP": {"encrypt": True}}}},
    {"win_mssql": None}, {"win_mssql": {"instances": []}}, [], None,
])
def test_inventory_keeps_offline_facts_only(monkeypatch, driver, caplog, workers, pillar):
    probe = Mock(wraps=api._server_info)
    monkeypatch.setattr(api, "_server_info", probe)
    result = inventory(monkeypatch, pillar, workers)
    driver.connect.assert_not_called()
    assert [row["name"] for row in result["instances"]] == ["ERP", "BI"]
    for row in result["instances"]:
        assert row["probe_status"] == "unavailable" and row["error"] and not row["server_info"]
    assert MARKER not in repr((result, probe.call_args_list, caplog.text))


def test_inventory_projects_only_selected_valid_credentials(monkeypatch, driver, caplog):
    cfg = {"authentication": "sql", "username": "fixture", "password": "valid44"}
    profiles = {"Erp": cfg, "BI": {"authentication": "sql"}, "other": {"password": MARKER}}
    pillar = {"win_mssql": {"instances": profiles, "security": {"unrelated": MARKER}}}
    probe = Mock(wraps=api._server_info)
    monkeypatch.setattr(api, "_server_info", probe)
    cursor = driver.connect.return_value.cursor.return_value
    cursor.description = [("edition",)]
    cursor.__iter__.return_value = [("Standard",)]
    result = inventory(monkeypatch, pillar, 2)
    driver.connect.assert_called_once()
    assert "UID={fixture}" in driver.connect.call_args.args[0]
    assert [row["probe_status"] for row in result["instances"]] == ["available", "unavailable"]
    probe.assert_called_once()
    assert MARKER not in repr((probe.call_args_list, result, caplog.text))


@pytest.mark.parametrize("pillar", [
    {"_errors": [MARKER]}, {"win_mssql": []}, {"win_mssql": {"instances": None}},
    {"win_mssql": {"instances": {"erp": {}, "ERP": {}}}},
    {"win_mssql": {"instances": {"erp": []}}},
    {"win_mssql": {"instances": {"erp": {"authentication": "sql", "password": MARKER}}}},
    {"win_mssql": {"instances": {"ERP": {"encrypt": False}}}},
])
def test_invalid_beacon_never_queues_credentials(monkeypatch, driver, caplog, pillar):
    from saltext.mssql.utils import _monitoring

    submit = Mock(side_effect=RuntimeError("unexpected submission"))
    monkeypatch.setattr(_monitoring._POOL, "submit", submit)
    context = {}
    salt = {"pillar.get": pillar.get}
    for kind, options in [("instance", []), ("ag", [{"target": "lab"}])]:
        config = [{"instance_name": "ERP"}, *options]
        events = _monitoring.poll(kind, config, context, salt)
        assert [event["status"] for event in events] == ["unavailable"]
        assert not _monitoring.poll(kind, config, context, salt)
        assert MARKER not in repr((context, events, caplog.text))
    submit.assert_not_called()
    driver.connect.assert_not_called()


@pytest.mark.parametrize("kind, config, expected", [
    ("instance", [], 501), ("ag", [{"target": "lab"}], (1, 0)),
])
def test_beacon_worker_uses_detached_profile(monkeypatch, driver, caplog, kind, config, expected):
    from threading import BoundedSemaphore, get_ident

    from saltext.mssql.utils import _monitoring

    cfg = {"authentication": "sql", "username": "fixture", "password": "valid44"}
    profiles = {"erp": cfg, "other": {"password": MARKER}}
    pillar = {"_errors": [MARKER], "win_mssql": {"instances": profiles}}
    caller = get_ident()

    def get(key, default):
        assert get_ident() == caller
        return pillar.get(key, default)

    cursor = driver.connect.return_value.cursor.return_value
    cursor.fetchone.side_effect = [("ready",), (1, 0)]
    cursor.fetchmany.return_value = [("instance", 501)]
    opts = _monitoring._options(kind, [{"instance_name": "ERP"}, *config])
    monkeypatch.setattr(_monitoring, "_SLOTS", BoundedSemaphore(1))
    submit = Mock(wraps=_monitoring._POOL.submit)
    monkeypatch.setattr(_monitoring._POOL, "submit", submit)
    salt = {"pillar.get": get}
    assert _monitoring._submit(kind, opts, salt) is None
    submit.assert_not_called()
    pillar["_errors"].clear()
    future = _monitoring._submit(kind, opts, salt)
    cfg.clear()
    assert future.result(timeout=5) == {"instance": expected}
    submit.assert_called_once()
    snapshot = submit.call_args.args[-1]
    assert snapshot["win_mssql"]["instances"]["ERP"]["username"] == "fixture"
    assert MARKER not in repr((snapshot, caplog.text))
    driver.connect.assert_called_once()
    assert "UID={fixture}" in driver.connect.call_args.args[0]
    driver.connect.return_value.close.assert_called_once()


@pytest.mark.parametrize("kind", ["login", "service", "replication", "s3"])
@pytest.mark.parametrize("failure", ["compilation", "blank", "unresolved"])
def test_invalid_pillar_never_supplies_other_credentials(monkeypatch, driver, caplog, kind, failure):
    from saltext.mssql.modules import win_mssql_backup_mod as backup
    from saltext.mssql.modules import win_mssql_host_mod as host
    from saltext.mssql.modules import win_mssql_replication_mod as replication
    from saltext.mssql.modules import win_mssql_security_mod as security

    secret = {"password": "sdb://test/key", "account": "fixture"}
    target = {"endpoint": "store.invalid", "bucket": "lab", "access_key_id": "access",
              "secret_key_id": "valid44"}
    root = {"security": {"sql_logins": {"lab": {"password": "valid44"}},
                         "replication": {"lab": secret}, "service_accounts": {"lab": secret}},
            "s3": {"credentials": {"lab": target}}}
    read = {
        "service": lambda: host._credential("lab", "fixture"),
        "replication": lambda: replication._secret("lab"),
        "login": lambda: security._login_password("lab", None),
        "s3": lambda: backup._target("lab", "ERP", None),
    }
    pillar = {"win_mssql": root}
    value = "valid44"
    if failure == "compilation":
        pillar["_errors"] = [MARKER]
    else:
        value = "   " if failure == "blank" else " SDB://test/" + MARKER
        root["security"]["sql_logins"]["lab"]["password"] = value
        target["secret_key_id"] = value
    get = Mock(return_value=value)
    capabilities = Mock(return_value={"result": True, "s3_backup_supported": True})
    monkeypatch.setattr(backup, "capabilities", capabilities)
    for module in (backup, host, replication, security):
        monkeypatch.setattr(module, "__pillar__", pillar, raising=False)
        monkeypatch.setattr(module, "__salt__", {"sdb.get": get}, raising=False)
    with pytest.raises(ValueError) as error:
        read[kind]()
    if failure != "compilation" and kind in ("replication", "service"):
        get.assert_called_once_with("sdb://test/key")
    else:
        get.assert_not_called()
    capabilities.assert_not_called()
    driver.connect.assert_not_called()
    assert MARKER not in repr((error.value, caplog.text))


@pytest.mark.parametrize("kind, config, method", [
    ("instance", [], "fetchmany"), ("ag", [{"target": "lab"}], "fetchone"),
])
def test_beacon_fetch_failure_is_sanitized(monkeypatch, driver, caplog, kind, config, method):
    import salt.modules.pillar as pillar

    from saltext.mssql.utils import _monitoring, _odbc

    monkeypatch.setattr(pillar, "__pillar__", {}, raising=False)
    monkeypatch.setattr(pillar, "__opts__", {}, raising=False)
    cursor = driver.connect.return_value.cursor.return_value
    getattr(cursor, method).side_effect = RuntimeError(MARKER)
    opts = _monitoring._options(kind, config)
    future = _monitoring._submit(kind, opts, {"pillar.get": pillar.get})
    error = future.exception(timeout=5)
    assert isinstance(error, _odbc.ODBCError)
    assert "Trusted_Connection=yes" in driver.connect.call_args.args[0]
    assert MARKER not in repr((error, error.__context__, error.__cause__, caplog.text))
