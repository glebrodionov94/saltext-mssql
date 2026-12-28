"""Local instance registration contracts with no real Windows or SQL probes."""

import sys
from unittest.mock import MagicMock
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_mod as api
from saltext.mssql.utils import _discovery as discovery
from saltext.mssql.utils import _instance_registry as registry


@pytest.fixture
def reg(monkeypatch):
    winreg = MagicMock(KEY_READ=1, KEY_WOW64_64KEY=64, REG_SZ=1)
    monkeypatch.setitem(sys.modules, "winreg", winreg)
    monkeypatch.setattr(discovery, "require_windows", lambda: None)
    monkeypatch.setattr(api, "installed_odbc_drivers", lambda: [])
    monkeypatch.setattr(discovery, "_service", Mock(return_value="running"))
    monkeypatch.setattr(discovery, "_value", Mock(return_value=None))
    return winreg


def register(reg, *rows):
    end = OSError()
    end.winerror = 259
    reg.EnumValue.side_effect = [*rows, end]


@pytest.mark.parametrize("other", [("erp", "MSSQL15.Test", 1), ("Test", "mssql16.erp", 1)])
def test_ambiguous_registration_stops_before_probes(reg, other, monkeypatch):
    register(reg, ("ERP", "MSSQL16.ERP", 1), other)
    probe = Mock(return_value={})
    monkeypatch.setattr(api, "_server_info", probe)
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    result = api.inventory(max_workers=1)
    assert result["result"] is False and result["status"] == "unavailable"
    assert result["instances"] == [] and result["installed"] is None
    discovery._service.assert_not_called()
    discovery._value.assert_not_called()
    probe.assert_not_called()


def test_distinct_side_by_side_with_custom_ids(reg):
    register(reg, ("ERP02", "MSSQL16.Custom", 1), ("ERP01", "MSSQL15.Custom", 1),
             ("mssqlserver", "MSSQL16.Main", 1))
    items = discovery.discover_instances()
    assert [(r["name"], r["instance_id"], r["server"], r["service_name"]) for r in items] == [
        ("mssqlserver", "MSSQL16.Main", "localhost", "MSSQLSERVER"),
        ("ERP01", "MSSQL15.Custom", r"localhost\ERP01", "MSSQL$ERP01"),
        ("ERP02", "MSSQL16.Custom", r"localhost\ERP02", "MSSQL$ERP02"),
    ]


@pytest.mark.parametrize("name", ["", "ERP,1444", "ERP\n", r"host\ERP", "M" * 17, "MſSQLSERVER"])
def test_only_local_connection_names(reg, name):
    register(reg, (name, "MSSQL16.Custom", 1))
    with pytest.raises(ValueError, match="instance name"):
        discovery.discover_instances()


@pytest.mark.parametrize("ident", ["MSSQL16.ERP\n", "MSSQL16.ERP ", "MſSQL16.ERP", "MSSQL16..", 12])
def test_invalid_ids_never_form_registry_paths(reg, ident):
    register(reg, ("ERP", ident, 1))
    with pytest.raises(ValueError, match="instance ID"):
        discovery.discover_instances()
    with pytest.raises(ValueError, match="instance ID"):
        registry.location_key({"instance_id": ident}, "Log")


def test_wrong_registration_type_is_not_a_string(reg):
    register(reg, ("ERP", "MSSQL16.ERP", 2))
    with pytest.raises(ValueError, match="type"):
        discovery.discover_instances()


def test_missing_registration_key_means_absent(reg):
    reg.OpenKey.side_effect = FileNotFoundError()
    assert api.discover()["status"] == "absent"


def test_lost_registration_during_scan_is_not_absent(reg):
    reg.EnumValue.side_effect = [("ERP", "MSSQL16.Main", 1), FileNotFoundError()]
    result = api.discover()
    assert result["status"] == "unavailable" and result["installed"] is None
    assert not result["instances"]
    discovery._service.assert_not_called()


def test_discovery_port_projection(reg):
    register(reg, ("1#DEV", "MSSQL16.Main", 1))
    discovery._value.side_effect = lambda path, key: {
        "TcpPort": "01433,1500", "TcpDynamicPorts": ""}.get(key)
    endpoints = api.discover()["instances"][0]["endpoints"]
    assert endpoints["tcp_port"] == "01433,1500" and endpoints["tcp_dynamic_ports"] == ""
    assert not {"TcpPort", "TcpDynamicPorts"}.intersection(endpoints)


@pytest.mark.parametrize("value", [1, "false", None, []])
def test_grain_refresh_is_strict(monkeypatch, value):
    from saltext.mssql.grains import win_mssql_mod as grain

    snapshot = Mock()
    monkeypatch.setattr(grain, "_cached_snapshot", snapshot)
    with pytest.raises(ValueError):
        grain.win_mssql(refresh=value)
    snapshot.assert_not_called()
