"""Per-IP apply contract with an isolated, in-memory Windows registry."""

import copy
import sys
from contextlib import nullcontext

import pytest

from saltext.mssql.modules import win_mssql_network_mod as module
from saltext.mssql.utils import _discovery

from .test_win_mssql_network import BASE, TCP, registry  # noqa: F401

IDENT = "MSSQL15.ERP"
ONE = TCP + r"\IP1"
TWO = TCP + r"\IP2"
BINDINGS = {"IP2": {"ip_address": "::1", "enabled": True, "tcp_port": 51433}}


@pytest.fixture
def reg(registry):
    fake = sys.modules["winreg"]
    read = fake.OpenKey

    def open_key(hive, path, reserved, access):
        if access == 259:
            assert hive == "local" and path in (ONE, TWO) and path in registry
            return nullcontext(path)
        return read(hive, path, reserved, access)

    def write(path, field, reserved, kind, value):
        assert kind == fake.QueryValueEx(path, field)[1] and reserved == 0
        fake.writes.append((path, field, value))
        registry[path][field] = value

    fake.data = registry
    fake.writes = []
    fake.KEY_SET_VALUE = 2
    fake.OpenKey = open_key
    fake.SetValueEx = write
    return fake


def reconcile(**kwargs):
    return module.set_tcp_bindings(**{"bindings": BINDINGS, "instance_name": "ERP",
                                      "instance_id": IDENT, **kwargs})


def test_preview_reverse_plan_and_consent(reg):
    saved = copy.deepcopy((reg.data, BINDINGS))
    preview = reconcile(test=True)
    assert preview["result"] and preview["status"] == "planned"
    assert preview["restart_required_if_applied"] and preview["service_name"] == "MSSQL$ERP"
    assert preview["rollback"]["bindings"]["IP2"] == {
        "ip_address": "::1", "enabled": False, "tcp_port": "", "dynamic_ports": "52001",
    }
    assert preview["rollback"]["instance_id"] == IDENT
    assert preview["plan"]["tcp"]["bindings"]["IP2"]["dynamic_ports"] == {"old": "52001", "new": ""}
    for options in ({}, {"confirm": 1}, {"confirm": True, "test": "False"}):
        assert not reconcile(**options)["result"]
    assert saved == (reg.data, BINDINGS) and not reg.writes


def test_apply_reads_back_and_repeat_is_quiet(reg):
    preview = reconcile(test=True, confirm=True)
    assert not reg.writes
    result = reconcile(confirm=True)
    assert result["result"] and result["status"] == "applied" and result["restart_required"]
    assert result["changes"] == preview["plan"] and result["rollback"] == preview["rollback"]
    assert reg.writes == [(TWO, "TcpPort", "51433"), (TWO, "TcpDynamicPorts", ""),
                          (TWO, "Enabled", 1)]
    repeat = reconcile()
    assert repeat["result"] and repeat["status"] == "noop" and not repeat["restart_required"]
    assert repeat["changes"] == {} and len(reg.writes) == 3


@pytest.mark.parametrize("failure", ["ignored", "exception", "other_address"])
def test_uncertain_write_stops_and_keeps_recovery_values(reg, failure):
    write = reg.SetValueEx

    def unreliable(*args):
        if failure == "ignored":
            reg.writes.append(args)
            return
        write(*args)
        if failure == "exception":
            raise PermissionError("secret")
        reg.data[TWO]["IpAddress"] = "::2"

    reg.SetValueEx = unreliable
    result = reconcile(confirm=True)
    assert not result["result"] and result["status"] == "uncertain" and len(reg.writes) == 1
    assert "secret" not in str(result) and result["restart_required"] is None
    assert result["rollback"]["bindings"]["IP2"]["dynamic_ports"] == "52001"


def test_state_preview_guard_apply_repeat(reg, monkeypatch):
    from saltext.mssql.states import win_mssql_network_mod as state

    monkeypatch.setattr(state, "__salt__", {}, raising=False)
    assert state.__virtual__()[0] is False
    state.__salt__["win_mssql_network.set_tcp_bindings"] = module.set_tcp_bindings
    assert state.__virtual__() == "win_mssql_network"
    monkeypatch.setattr(state, "__opts__", {"test": True}, raising=False)
    kwargs = dict(name="erp-tcp", bindings=BINDINGS, instance_name="ERP", instance_id=IDENT)
    preview = state.tcp_bindings(**kwargs)
    assert preview["result"] is None and preview["changes"] and not reg.writes
    assert "MSSQL$ERP" in preview["comment"] and preview["rollback"]["instance_id"] == IDENT
    state.__opts__["test"] = False
    assert state.tcp_bindings(**kwargs)["result"] is False and not reg.writes
    applied = state.tcp_bindings(**kwargs, confirm=True)
    assert applied["result"] and applied["changes"] == preview["changes"]
    repeat = state.tcp_bindings(**kwargs, confirm=True)
    assert repeat["result"] and repeat["changes"] == {} and len(reg.writes) == 3
    assert "win_mssql_network.tcp_bindings:" in state.tcp_bindings.__doc__
    assert "win_mssql_network.set_tcp_bindings " in module.set_tcp_bindings.__doc__


@pytest.mark.parametrize("options", [
    {"instance_id": "MSSQL15.OTHER"}, {"instance_id": None}, {"instance_name": "ERP\\DEV"},
    {"bindings": {"IP1": {"ip_address": "192.0.2.1", "enabled": False}}},
    {"bindings": {"IPAll": {"tcp_port": 1500}}},
    {"bindings": {"IP2": {"ip_address": "::2", "tcp_port": 1500}}},
    {"bindings": {"IP2": {"ip_address": "::1", "tcp_port": 65536}}},
    {"bindings": {"IP2": {"ip_address": "::1", "use_dynamic_port": 1}}},
    {"bindings": {"IP2": {"ip_address": "::1", "pipe_name": "secret"}}},
])
def test_invalid_target_or_settings(reg, options):
    result = reconcile(confirm=True, **options)
    assert not result["result"] and not result["changes"] and not reg.writes
    assert "secret" not in str(result)


@pytest.mark.parametrize("key,values", [
    (BASE + r"\Cluster", {}), (TCP, {"ListenOnAllIPs": 1}), (TCP, {"Enabled": 0}),
    (TWO, {"Active": 0}), (ONE, {"IpAddress": "::1"}),
    (BASE + r"\Setup", {"Edition": "secret"}),
])
def test_unsupported_configuration(reg, key, values):
    reg.data.setdefault(key, {}).update(values)
    result = reconcile(confirm=True)
    assert not result["result"] and not reg.writes and "secret" not in str(result)


@pytest.mark.parametrize("drift", ["denied", "mode", "address", "alias"])
def test_all_keys_checked_before_first_write(reg, monkeypatch, drift):
    opener = reg.OpenKey

    def change(hive, path, reserved, access):
        if access == 259 and path == ONE:
            if drift == "denied":
                raise PermissionError("secret")
            if drift == "mode":
                reg.data[TCP]["ListenOnAllIPs"] = 1
            if drift == "address":
                reg.data[TWO]["IpAddress"] = "::2"
            if drift == "alias":
                rows = _discovery.discover_instances()
                rows.append({"name": "alias", "instance_id": IDENT.lower()})
                monkeypatch.setattr(_discovery, "discover_instances", lambda: rows)
        return opener(hive, path, reserved, access)

    reg.OpenKey = change
    result = reconcile(confirm=True, bindings={
        **BINDINGS, "IP1": {"ip_address": "192.0.2.1", "enabled": False},
    })
    assert not result["result"] and result["status"] == "failed" and not reg.writes
    assert "secret" not in str(result)


def test_dynamic_assignment_preserved_after_activation(reg):
    bindings = {"IP1": {"ip_address": "192.0.2.1", "use_dynamic_port": True}}
    assert reconcile(bindings=bindings, confirm=True)["result"]
    assert reg.writes == [(ONE, "TcpDynamicPorts", "0"), (ONE, "TcpPort", "")]
    reg.data[ONE]["TcpDynamicPorts"] = "52422"
    repeat = reconcile(bindings=bindings, confirm=True)
    assert repeat["result"] and not repeat["changes"] and len(reg.writes) == 2


def test_unknown_ip_group_blocks_write(reg):
    enum = reg.EnumKey
    reg.EnumKey = lambda key, i: "ip01" if i == 2 else enum(key, i)
    result = reconcile(confirm=True)
    assert not result["result"] and not reg.writes


def test_last_readback_verifies_whole_snapshot(reg):
    write = reg.SetValueEx

    def collateral(*args):
        write(*args)
        if args[1] == "Enabled":
            reg.data[ONE]["TcpPort"] = "1500"

    reg.SetValueEx = collateral
    result = reconcile(confirm=True)
    assert result["result"] is False and result["status"] == "uncertain"
    assert result["changes"] == {} and result["planned_changes"] and result["rollback"]


def test_default_instance_and_multi_group_cutover(reg, monkeypatch):
    monkeypatch.setattr(_discovery, "discover_instances", lambda: [
        {"name": "MSSQLSERVER", "instance_id": IDENT},
    ])
    bindings = {"IP1": {"ip_address": "192.0.2.1", "enabled": False},
                "IP2": {"ip_address": "::1", "enabled": True, "use_dynamic_port": True}}
    result = module.set_tcp_bindings(bindings, IDENT, confirm=True)
    assert result["result"] and result["service_name"] == "MSSQLSERVER"
    assert reg.writes == [(TWO, "Enabled", 1), (ONE, "Enabled", 0)]
    for options in ({"test": True}, {"confirm": True}):
        repeat = module.set_tcp_bindings(bindings, IDENT, **options)
        assert repeat["result"] and repeat["status"] == "noop" and not repeat["changes"]
    assert reg.writes == [(TWO, "Enabled", 1), (ONE, "Enabled", 0)]


def test_state_example_binds_without_dispatch():
    import inspect

    import salt.utils.yaml

    from saltext.mssql.states import win_mssql_network_mod as state

    example = inspect.getdoc(state.tcp_bindings).split(".. code-block:: yaml")[1]
    high = salt.utils.yaml.safe_load(example)
    args = high["erp-tcp"]["win_mssql_network.tcp_bindings"]
    kwargs = {key: value for entry in args for key, value in entry.items()}
    bound = inspect.signature(state.tcp_bindings).bind("erp-tcp", **kwargs)
    assert bound.arguments["confirm"] is False
