"""Local-only inventory and shared capability guarantees."""

import json
from unittest.mock import Mock

import pytest

from saltext.mssql.grains import win_mssql_mod as grain
from saltext.mssql.modules import win_mssql_backup_mod as backup
from saltext.mssql.modules import win_mssql_mod as api
from saltext.mssql.utils import _discovery as facts


def denied(*args):
    raise PermissionError("private diagnostic")


def test_denied_is_not_absent(monkeypatch):
    monkeypatch.setattr(facts, "discover_instances", denied)
    monkeypatch.setattr(facts, "installed_odbc_drivers", lambda: [])
    result = grain.win_mssql(refresh=True)["win_mssql"]
    assert result["installed"] is None and result["status"] == "unavailable"
    assert "private diagnostic" not in json.dumps(result)


def test_cache(monkeypatch):
    clock = Mock(return_value=100)
    scan = Mock(return_value=[])
    monkeypatch.setattr(facts, "_clock", clock)
    monkeypatch.setattr(facts, "discover_instances", scan)
    monkeypatch.setattr(facts, "installed_odbc_drivers", lambda: [])
    first = grain.win_mssql(refresh=True)["win_mssql"]
    assert first["installed"] is False and first["status"] == "absent"
    first["instances"].append("corrupt")
    assert not grain.win_mssql()["win_mssql"]["instances"] and scan.call_count == 1
    clock.return_value += 60
    grain.win_mssql()
    grain.win_mssql(refresh=True)
    assert scan.call_count == 3


def test_partial_inventory(monkeypatch):
    entries = [dict(name=n, instance_id="MSSQL16." + n, service_name=n) for n in ("MSSQLSERVER", "ERP")]
    monkeypatch.setattr(facts, "discover_instances", lambda: entries)
    monkeypatch.setattr(facts, "installed_odbc_drivers", denied)
    monkeypatch.setattr(facts, "_service", lambda name: "stopped" if name == "ERP" else "running")
    monkeypatch.setattr(facts, "_value", lambda path, key: {"Edition": "Express", "Version": "16.0"}.get(key))
    result = grain.win_mssql(refresh=True)["win_mssql"]
    assert result["installed"] and result["driver_status"] == "unavailable"
    assert [i["name"] for i in result["instances"]] == ["MSSQLSERVER", "ERP"]
    assert result["instances"][1]["service_state"] == "stopped"
    assert result["instances"][0]["s3_status"] == "unsupported"
    assert "private diagnostic" not in json.dumps(result)


@pytest.mark.parametrize("version,edition,status", [
    ("16.0", "Standard", "supported"), ("15.0", "Standard", "unsupported"),
    ("16.0", "Express", "unsupported"), ("", "", "unknown"), ("16.0", "", "unknown"),
])
def test_provider_matches_facts(monkeypatch, version, edition, status):
    server = {"product_version": version, "edition": edition}
    monkeypatch.setattr(backup, "__salt__", {
        "win_mssql.server_info": lambda _: {"result": True, "server": server},
    }, raising=False)
    result = backup.capabilities()
    assert result["s3_status"] == facts.s3_capability(server)["s3_status"] == status
    assert result["s3_backup_supported"] is (status == "supported")


def test_missing_driver(monkeypatch):
    monkeypatch.setattr(api, "discover_instances", lambda: [{"name": "ERP"}])
    monkeypatch.setattr(api, "installed_odbc_drivers", lambda: [])
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", denied)
    result = api.inventory()
    assert result["driver_status"] == "absent"
    assert result["instances"][0]["probe_status"] == "unavailable"
    assert "private diagnostic" not in json.dumps(result)

