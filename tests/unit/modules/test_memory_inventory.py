"""Offline memory inventory contract."""

import json
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_memory_mod as memory


SAMPLE = {
    "min_server_memory_configured_mb": 128,
    "min_server_memory_active_mb": 16,
    "max_server_memory_configured_mb": 4096,
    "max_server_memory_active_mb": 8192,
    "total_physical_memory_kb": 16777216,
    "available_physical_memory_kb": 9500000,
    "physical_memory_in_use_kb": 5000000,
    "locked_page_allocations_kb": 1024,
    "large_page_allocations_kb": 0,
    "total_server_memory_kb": 4500000,
    "target_server_memory_kb": 4800000,
    "system_high_memory_signal_state": 0,
    "system_low_memory_signal_state": 1,
    "process_physical_memory_low": True,
    "process_virtual_memory_low": False,
}


@pytest.fixture
def provider(monkeypatch):
    connect = Mock()
    query = Mock(return_value={"rows": [SAMPLE.copy()]})
    monkeypatch.setattr(memory, "__pillar__", {}, raising=False)
    monkeypatch.setattr(memory, "connect", connect)
    monkeypatch.setattr(memory, "execute_query", query)
    return connect, query


def test_single_read(provider):
    connect, query = provider
    result = memory.info(instance_name="LAB01")
    connect.assert_called_once_with("LAB01", {}, 5, "master")
    connect.return_value.close.assert_called_once_with()
    query.assert_called_once()
    conn, sql = query.call_args.args
    assert conn is connect.return_value
    sql = " ".join(sql.lower().split())
    assert sql.startswith("select ") and ";" not in sql and "lab01" not in sql
    for view in ("configurations", "dm_os_sys_memory", "dm_os_process_memory", "dm_os_sys_info"):
        assert "sys." + view in sql
    assert "committed_kb as total_server_memory_kb" in sql
    assert "committed_target_kb as target_server_memory_kb" in sql
    assert json.loads(json.dumps(result)) == {
        "result": True, "exists": True, "item": {"id": {}, "scope": {"instance_name": "LAB01"},
        "settings": {}, "state": SAMPLE}}
    assert result["item"]["state"]["system_low_memory_signal_state"] is True
    assert result["item"]["state"]["system_high_memory_signal_state"] is False


@pytest.mark.parametrize("stage", ["connect", "query", "close"])
def test_safe_failure(provider, stage):
    connect, query = provider
    close = connect.return_value.close
    target = {"connect": connect, "query": query, "close": close}[stage]
    target.side_effect = PermissionError("driver secret")
    result = memory.info()
    connect.assert_called_once_with("MSSQLSERVER", {}, 5, "master")
    if stage == "connect":
        query.assert_not_called()
    else:
        close.assert_called_once_with()
    assert result["result"] is False and set(result) == {"result", "error"}
    assert "secret" not in result["error"]
    assert "VIEW SERVER" in result["error"]


@pytest.mark.parametrize("rows", [
    [], [SAMPLE, SAMPLE], [{}], [dict(SAMPLE, locked_page_allocations_kb=None)],
    [dict(SAMPLE, process_virtual_memory_low=2)], [dict(SAMPLE, unexpected="secret")],
])
def test_invalid_snapshot(provider, rows):
    connect, query = provider
    query.return_value = {"rows": rows}
    result = memory.info()
    connect.return_value.close.assert_called_once_with()
    assert result["result"] is False and set(result) == {"result", "error"}
    assert "secret" not in result["error"]


def test_unlimited_settings(provider):
    row = provider[1].return_value["rows"][0]
    row.update(max_server_memory_configured_mb=0, max_server_memory_active_mb=2147483647,
               min_server_memory_active_mb=128)
    result = memory.info()
    assert result["item"]["settings"] == {"max_memory_mb": 2147483647, "min_memory_mb": 128}
    assert result["item"]["state"]["max_server_memory_configured_mb"] == 0
    row["max_server_memory_active_mb"] = 8192
    assert memory.info()["item"]["settings"] == {}
