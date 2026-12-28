"""Protocol state → execution → isolated registry snapshots."""

from copy import deepcopy

import pytest

from saltext.mssql.modules import win_mssql_windows_mod as api
from saltext.mssql.states import win_mssql_protocol_mod as protocol_state
from saltext.mssql.states import win_mssql_protocol_tcpip_mod as tcp_state
from saltext.mssql.utils import _network


@pytest.fixture
def target(monkeypatch):
    row = {"enabled": True, "listen_on_all_ips": True,
           "bindings": {"IPAll": {"tcp_port": "", "dynamic_ports": "0"}}}
    snapshot = {"instance_id": "MSSQL16.ERP", "protocols": {"tcp": row}}
    calls = []
    opts = {"test": True}

    def read(instance, *, standalone):
        assert instance == "ERP" and standalone is True
        return deepcopy(snapshot)

    def write(current, protocol, key, new):
        assert current == snapshot and protocol == "tcp"
        calls.append(key)
        (row if key == "enabled" else row["bindings"]["IPAll"])[key] = new

    monkeypatch.setattr(_network, "inventory", read)
    monkeypatch.setattr(api, "_write", write, raising=False)
    for mod in (protocol_state, tcp_state):
        monkeypatch.setattr(mod, "__salt__", {"win_mssql_windows.set_protocol": api.set_protocol,
                                             "win_mssql_windows.set_tcp_port": api.set_tcp_port}, raising=False)
        monkeypatch.setattr(mod, "__opts__", opts, raising=False)
    return row, calls, opts


def test_protocol_managed_is_idempotent(target):
    row, calls, opts = target
    opts["test"] = False
    result = protocol_state.managed("tcp", True, "ERP", name="label")
    assert result["name"] == "label" and result["result"] is True
    assert result["changes"] == {} and not calls
    assert protocol_state.managed("tcp", "false", "ERP")["result"] is False
    assert not calls


def test_tcpip_state_plans_port_change(target):
    row, calls, opts = target
    def manage():
        return tcp_state.managed(port=1433, instance_name="ERP", name="erp-tcp")
    plan = manage()
    assert plan["result"] is None and not calls and plan["name"] == "erp-tcp"
    assert plan["changes"] == {"tcp_port": {"old": "", "new": "1433"},
                               "dynamic_ports": {"old": "0", "new": ""}}
    opts["test"] = False
    assert manage()["changes"] == plan["changes"]
    assert manage()["changes"] == {} and calls == ["tcp_port", "dynamic_ports"]


@pytest.mark.parametrize("params", [{"port": True}, {"port": 65536}, {"dynamic_ports": "65536"},
                                    {"port": 1433, "dynamic_ports": "0"}, {"dynamic_ports": ""}])
def test_invalid_before_flag(target, params):
    row, calls, opts = target
    for opts["test"] in (True, False):
        assert tcp_state.managed(enabled=False, instance_name="ERP", **params)["result"] is False
    assert not calls


def test_ipall_guard_and_partial(target, monkeypatch):
    row, calls, opts = target
    opts["test"] = False
    row["listen_on_all_ips"] = False
    def apply():
        return tcp_state.managed(enabled=False, port=1433, instance_name="ERP")
    assert apply()["result"] is False and not calls
    row["listen_on_all_ips"] = True
    write = api._write
    def fail(*args):
        if calls:
            raise OSError("private-marker")
        write(*args)
    monkeypatch.setattr(api, "_write", fail)
    result = apply()
    assert result["result"] is False and "private-marker" not in str(result)
    assert result["changes"] == {"enabled": {"old": True, "new": False}}
    assert result["uncertain"] is True and calls == ["enabled"]
