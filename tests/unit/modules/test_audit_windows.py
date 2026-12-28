"""Offline diagnostics and registry projection contracts."""

import pytest
from saltext.mssql.modules import win_mssql_mod as api
from saltext.mssql.modules import win_mssql_instance_mod as instance
from saltext.mssql.states import win_mssql_network_mod as state
from saltext.mssql.utils import _instance_state, _windows_settings


@pytest.mark.parametrize("limit", [None, "10", True, 1.5, 0, 5001])
def test_history_limit(monkeypatch, limit):
    monkeypatch.setattr(api, "_query", lambda *a, **k: pytest.fail("SQL attempted"))
    assert api.backup_history(limit=limit)["result"] is False


def test_history_stripes(monkeypatch):
    def query(sql, *args, **kwargs):
        assert "TOP (2)" in sql and "backupmediafamily" in sql
        return {"rows": [{"physical_device_name": path} for path in
                         ("https://secret@host/share?secret", r"C:\secret.bak")]}
    monkeypatch.setattr(api, "_query", query)
    result = api.backup_history(limit=2)
    assert len(result["backups"]) == 2 and "secret" not in repr(result)


def test_freshness_identity(monkeypatch):
    calls = []
    def query(sql, *args, **kwargs):
        calls.append(sql)
        return {"rows": []}
    monkeypatch.setattr(api, "_query", query)
    assert api.backup_freshness()["result"] is True
    assert "b.is_snapshot = 0" in calls[0] and "b.database_name = d.name" not in calls[0]


@pytest.mark.parametrize("value", ["DBMSSOCN,HOST,1433", r"DBMSSOCN,HOST\ERP",
                                   r"DBNMPNTW,\\HOST\PIPE\MSSQL$ERP\sql\query"])
def test_alias_roundtrip(monkeypatch, value):
    monkeypatch.setattr(instance._registry, "read", lambda key: value)
    settings = instance.alias_info("ERP")["item"]["settings"]
    assert instance.manage_alias("ERP", test=True, settings=settings)["status"] == "noop"


def test_ambiguity(monkeypatch):
    monkeypatch.setattr(instance._registry, "alias_keys", lambda name: {"32": 1, "64": 2})
    monkeypatch.setattr(instance._registry, "read", lambda key: f"DBMSSOCN,HOST,{key}")
    result = instance.alias_info("ERP", include_settings=True)
    assert not result["item"]["settings"] and result["item"]["state"]["conflict"] is True


def test_metadata(monkeypatch):
    data = {"planned_changes": {"x": {"old": 1, "new": 2}}, "status": "uncertain",
            "restart_required": None, "service_name": "MSSQLSERVER"}
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(state, "__salt__", {state._SET: lambda **kw: dict(
        data, result=False, changes={}, comment="Unverified write",
        error={"code": "unverified_write", "stage": "write_or_readback"},
    )}, raising=False)
    result = state.tcp_bindings("label", {}, "id")
    assert not result["changes"] and all(result[k] == v for k, v in data.items())
    response = _instance_state.apply("label", lambda **kw: dict(result=True, restart_pending=None), {})
    assert response["restart_pending"] is None and not response["changes"]


def test_windows_rejects_non_discoverable_name():
    with pytest.raises(_windows_settings.Refusal):
        _windows_settings.instance("ERP-X")



def test_ping_diagnostics_private(monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise OSError("private-marker")
    monkeypatch.setattr(api, "_query", fail)
    assert "private-marker" not in repr(api.ping()) + caplog.text


def test_discovery_canonical_fields(monkeypatch):
    from saltext.mssql.utils import _discovery

    monkeypatch.setattr(_discovery, "_service", lambda name: "starting")
    monkeypatch.setattr(_discovery, "_value", lambda path, key: {"TcpPort": "1433", "TcpDynamicPorts": ""}.get(key))
    item = _discovery._details({"service_name": "MSSQLSERVER"})
    assert item["ip_all"] == {"tcp_port": "1433", "dynamic_ports": ""}
    assert item["state"] == "start_pending" and item["service_state"] == "starting"
