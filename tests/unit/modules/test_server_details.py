"""Offline server inventory contracts."""

from datetime import datetime
import json
from unittest.mock import MagicMock

import pytest

from saltext.mssql.modules import win_mssql_mod as api


@pytest.fixture
def connect(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(api, "connect", mock)
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    return mock


def cursor(*rows):
    result = MagicMock()
    result.description = [(key,) for key in rows[0]]
    result.__iter__.return_value = [tuple(row.values()) for row in rows]
    result.rowcount = -1
    return result


def test_legacy(connect):
    row = {"instance_name": None, "edition": "Developer"}
    connect.return_value.cursor.return_value = cursor(row)
    expected = {"result": True, "instance_name": "MSSQLSERVER", "server": row}
    assert api.server_info() == expected
    assert api.server_info("MSSQLSERVER", False) == expected
    assert connect.return_value.cursor.call_count == 2


SERVER = dict(machine_name="host", server_name="host\\SQL", instance_name="SQL",
              edition="Developer", engine_edition=3, product_version="15.0.4322.2",
              product_level="RTM", collation="Latin1_General_CI_AS", is_hadr_enabled=0,
              version_string="SQL Server", product_update_level="CU22",
              product_update_reference="KB123", product_major_version="15",
              physical_machine_name="node", process_id=123, authentication_mode="Mixed",
              is_clustered=0, is_full_text_installed=1, is_integrated_security_only=0,
              default_data_path="D:/data", default_log_path="D:/log", default_backup_path=None,
              error_log_path="D:/log/ERRORLOG", sqlserver_start_time=datetime(2025, 1, 1),
              uptime_seconds=1234)


@pytest.mark.parametrize("count", [1, 5])
def test_details(connect, count):
    services = [dict(service_name=f"Service {i}", process_id=123+i, status="Running")
                for i in range(count)]
    first, second = cursor(SERVER), cursor(*services)
    connect.return_value.cursor.side_effect = [first, second]
    report = api.server_info("SQL", detailed=True)
    assert report == {"result": True, "instance_name": "SQL", "services": services,
                      "server": dict(SERVER, sqlserver_start_time="2025-01-01T00:00:00")}
    json.dumps(report)
    connect.assert_called_once_with("SQL", {}, 5, "master")
    connect.return_value.close.assert_called_once_with()
    assert connect.return_value.cursor.call_count == 2
    for cur, fields, source in [(first, SERVER, "sys.dm_os_sys_info"),
                                (second, services[0], "sys.dm_server_services")]:
        cur.execute.assert_called_once()
        sql, params = cur.execute.call_args.args
        assert not params and sql.strip().upper().startswith("SELECT ")
        assert source in sql and all(key in sql for key in fields)
        assert "service_account" not in sql and "sys.databases" not in sql


@pytest.mark.parametrize("flag", [1, 0, "False", None])
def test_invalid_switch(connect, flag):
    assert api.server_info(detailed=flag)["result"] is False
    connect.assert_not_called()


@pytest.mark.parametrize("stage", ["login", "server", "services", "empty", "duplicate", "missing_pid"])
def test_unavailable(connect, stage, caplog):
    denied = PermissionError("driver secret")
    if stage == "login":
        connect.side_effect = denied
    else:
        first = cursor(SERVER, SERVER) if stage == "duplicate" else cursor(SERVER)
        second = cursor({"service_name": "engine", "status": "Running"})
        if stage == "empty":
            second.__iter__.return_value = []
        connect.return_value.cursor.side_effect = [
            denied if stage == "server" else first,
            denied if stage == "services" else second,
        ]
    report = api.server_info(detailed=True)
    assert report["result"] is False and report["error"]
    assert "server" not in report and "services" not in report
    assert "driver secret" not in json.dumps(report) + caplog.text
    if stage != "login":
        connect.return_value.close.assert_called_once_with()
