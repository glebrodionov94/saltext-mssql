"""Local SQL network inventory and read-only plans; no real providers."""

import copy
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from saltext.mssql.modules import win_mssql_network_mod as module
from saltext.mssql.utils import _discovery
from saltext.mssql.utils import _platform

BASE = r"SOFTWARE\Microsoft\Microsoft SQL Server\MSSQL15.ERP"
NET = BASE + r"\MSSQLServer\SuperSocketNetLib"
TCP = NET + r"\Tcp"
NP = NET + r"\Np"


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(_platform, "is_windows", lambda: True)
    monkeypatch.setattr(_discovery, "discover_instances", lambda: [
        {"name": "ERP", "instance_id": "MSSQL15.ERP"},
        {"name": "OTHER", "instance_id": "MSSQL15.OTHER"},
    ])
    data = {
        _discovery._REGISTRY_PATH: {"ERP": "MSSQL15.ERP"},
        BASE + r"\Setup": {"Edition": "Standard Edition", "PatchLevel": "15.0.2000.5"},
        NP: {"Enabled": 0, "PipeName": r"\\.\pipe\MSSQL$ERP\sql\query"},
        NET + r"\Sm": {"Enabled": 1},
        TCP: {"Enabled": 1, "ListenOnAllIPs": 0, "KeepAlive": 30000},
        TCP + r"\IPAll": {"TcpPort": "1433", "TcpDynamicPorts": ""},
        TCP + r"\IP2": {"Enabled": 0, "Active": 1, "IpAddress": "::1",
                       "TcpPort": "", "TcpDynamicPorts": "52001"},
        TCP + r"\IP1": {"Enabled": 1, "Active": 1, "IpAddress": "192.0.2.1",
                       "TcpPort": "1433,1500", "TcpDynamicPorts": ""},
    }
    opens = []

    def open_key(hive, path, reserved, access):
        opens.append((hive, access))
        if path not in data:
            raise FileNotFoundError("secret provider details")
        return nullcontext(path)

    def query(path, field):
        value = data[path][field]
        return value, 4 if isinstance(value, int) else 1

    groups = ["IP2", "IPAll", "IP1"]
    mock = SimpleNamespace(
        HKEY_LOCAL_MACHINE="local", KEY_READ=1, KEY_WOW64_64KEY=256, REG_DWORD=4, REG_SZ=1,
        OpenKey=open_key, QueryValueEx=query, QueryInfoKey=lambda key: (len(groups), 0, 0),
        EnumKey=lambda key, i: groups[i],
    )
    monkeypatch.setitem(sys.modules, "winreg", mock)
    yield data
    assert all(item == ("local", 257) for item in opens)


def test_local_protocol_inventory(registry):
    assert module.__virtual__() == "win_mssql_network"
    info = module.info(instance_name="erp")
    assert info["result"] is True
    assert info["item"]["scope"]["instance_name"] == "ERP"
    assert info["item"]["metadata"]["edition"] == "Standard Edition" and info["item"]["metadata"]["version"] == "15.0.2000.5"
    protocols = info["item"]["state"]["protocols"]
    assert protocols["named_pipes"]["enabled"] is False
    assert protocols["named_pipes"]["pipe_name"] == registry[NP]["PipeName"]
    assert protocols["shared_memory"]["enabled"] is True
    tcp = protocols["tcp"]
    assert tcp["enabled"] is True and tcp["listen_on_all_ips"] is False
    assert tcp["keep_alive_ms"] == 30000
    groups = tcp["bindings"]
    assert groups["IPAll"] == {"tcp_port": "1433", "dynamic_ports": ""}
    assert groups["IP1"] == {"ip_address": "192.0.2.1", "address_family": "IPv4",
                             "active": True, "enabled": True, "tcp_port": "1433,1500",
                             "dynamic_ports": ""}
    assert groups["IP2"]["address_family"] == "IPv6"
    assert groups["IP2"]["dynamic_ports"] == "52001"


def test_protocol_name_map(registry):
    protocols = module.info("ERP")["item"]["state"]["protocols"]
    for key, name, display, short in (("tcp", "TcpIp", "TCP/IP", "Tcp"),
                                      ("named_pipes", "NamedPipes", "Named Pipes", "Np"),
                                      ("shared_memory", "SharedMemory", "Shared Memory", "Sm")):
        row = protocols[key]
        assert (row["name"], row["display_name"], row["short_name"]) == (name, display, short)


@pytest.mark.parametrize("path,field,bad", [
    (TCP, "KeepAlive", "30000"), (TCP, "Enabled", 2),
    (TCP + r"\IP1", "IpAddress", "secret"), (TCP + r"\IP2", "TcpDynamicPorts", "secret"),
    (TCP + r"\IPAll", "TcpPort", "65536"), (NP, "PipeName", r"\\secret\pipe\sql"),
    (BASE + r"\Setup", "PatchLevel", "secret"), (BASE + r"\Setup", "Edition", "secret"),
])
def test_corrupt_registry_fails_closed(registry, path, field, bad):
    registry[path][field] = bad
    result = module.info("ERP")
    assert result["result"] is False and "secret" not in str(result)
    assert "protocols" not in result


def test_missing_or_unreadable_is_not_disabled(registry, monkeypatch):
    del registry[NP]
    result = module.info("ERP")
    assert result["result"] is False and "secret" not in str(result)
    monkeypatch.setattr(_platform, "is_windows", lambda: False)
    assert module.__virtual__()[0] is False and module.info("ERP")["result"] is False


@pytest.mark.parametrize("name", [None, "", "other-host\\ERP", "missing", "ERP\n"])
def test_only_local_instance_names(registry, name):
    assert module.info(name)["result"] is False


def test_reject_ambiguous_or_malformed_instance(registry, monkeypatch):
    local = _discovery.discover_instances()[0]
    monkeypatch.setattr(_discovery, "discover_instances", lambda: [local, local])
    assert module.info("ERP")["result"] is False
    monkeypatch.setattr(_discovery, "discover_instances", lambda: [local])
    local["instance_id"] = r"MSSQL15.ERP\secret"
    assert "instance ID" in module.info("ERP")["error"]


def test_read_only_plan_repeats_until_configuration_matches(registry):
    settings = {"keep_alive_ms": 45000, "pipe_name": r"\\.\pipe\ERP\query"}
    before = copy.deepcopy(registry)
    plan = module.plan(settings, instance_name="ERP")
    assert plan["result"] is True and plan["status"] == "planned" and plan["changes"] == {}
    assert plan["instance_name"] == "ERP" and plan["restart_required_if_applied"] is True
    assert plan["plan"] == {
        "tcp": {
            "keep_alive_ms": {"old": 30000, "new": 45000},
        },
        "named_pipes": {
            "pipe_name": {"old": before[NP]["PipeName"], "new": settings["pipe_name"]},
        },
    }
    assert module.plan(settings, instance_name="ERP") == plan
    assert registry == before
    registry[NP]["PipeName"] = settings["pipe_name"].upper()
    registry[TCP]["KeepAlive"] = 45000
    repeat = module.plan(settings, instance_name="ERP")
    assert repeat["result"] is True and repeat["changes"] == {}
    assert repeat["restart_required_if_applied"] is False


@pytest.mark.parametrize("settings", [
    None, [], {}, {"confirm": True}, {"test": False}, {"server_name": "secret"},
    {"firewall": "SSRS"}, {"firewall": "SSIS"}, {"keep_alive_ms": True},
    {"keep_alive_ms": -1}, {"keep_alive_ms": 2**31}, {"keep_alive_ms": 1.5},
    {"keep_alive_ms": "30000"}, {"pipe_name": None}, {"pipe_name": "secret"},
    {"pipe_name": r"\\secret\pipe\query"}, {"pipe_name": r"\\.\pipe\..\query"},
    {"pipe_name": "\\\\.\\pipe\\"}, {"pipe_name": r"\\.\pipe\query" + "x" * 256},
])
def test_plan_rejects_unsupported_inputs(registry, settings):
    result = module.plan(settings, instance_name="ERP")
    assert result["result"] is False and result["changes"] == {}
    assert result["status"] == "failed" and "secret" not in str(result)


def test_plan_refuses_cluster_and_read_failure(registry):
    settings = {"keep_alive_ms": 60000}
    registry[BASE + r"\Cluster"] = {}
    assert "cluster" in module.plan(settings, "ERP")["error"]["message"].lower()
    del registry[BASE + r"\Cluster"], registry[TCP]
    result = module.plan(settings, "ERP")
    assert result["result"] is False and result["changes"] == {} and "secret" not in str(result)


def test_per_ip_plan_and_unchanged_dynamic_assignment(registry):
    settings = {"bindings": {
        "IP1": {"ip_address": "192.0.2.1", "use_dynamic_port": True},
        "IP2": {"ip_address": "0:0:0:0:0:0:0:1", "enabled": True, "use_dynamic_port": True},
    }}
    saved = copy.deepcopy((registry, settings))
    result = module.plan(settings, "ERP")
    assert result["result"] is True
    assert result["plan"] == {
        "tcp": {
            "bindings": {
                "IP1": {
                    "tcp_port": {"old": "1433,1500", "new": ""},
                    "dynamic_ports": {"old": "", "new": "0"},
                },
                "IP2": {
                    "enabled": {"old": False, "new": True},
                },
            },
        },
    }
    assert saved == (registry, settings)
    registry[TCP + r"\IP1"].update(TcpPort="", TcpDynamicPorts="0")
    registry[TCP + r"\IP2"]["Enabled"] = 1
    repeat = module.plan(settings, "ERP")
    assert repeat["result"] is True and repeat["status"] == "noop" and not repeat["changes"]


def test_switch_to_per_ip_and_static_ports(registry):
    registry[TCP]["ListenOnAllIPs"] = 1
    result = module.plan({"listen_on_all_ips": False, "bindings": {
        "IP1": {"ip_address": "192.0.2.1", "enabled": False},
        "IP2": {"ip_address": "::1", "enabled": True, "tcp_port": "1433,51433"},
    }}, "ERP")
    assert result["plan"] == {
        "tcp": {
            "listen_on_all_ips": {"old": True, "new": False},
            "bindings": {
                "IP1": {
                    "enabled": {"old": True, "new": False},
                },
                "IP2": {
                    "enabled": {"old": False, "new": True},
                    "tcp_port": {"old": "", "new": "1433,51433"},
                    "dynamic_ports": {"old": "52001", "new": ""},
                },
            },
        },
    }


def test_switch_to_ipall(registry):
    result = module.plan({"listen_on_all_ips": True, "bindings": {"IPAll": {"tcp_port": 65535}}},
                         "ERP")
    assert result["plan"] == {
        "tcp": {
            "listen_on_all_ips": {"old": False, "new": True},
            "bindings": {
                "IPAll": {
                    "tcp_port": {"old": "1433", "new": "65535"},
                },
            },
        },
    }


@pytest.mark.parametrize("settings", [
    {"listen_on_all_ips": 1}, {"bindings": {}}, {"bindings": []},
    {"bindings": {"IPAll": {"tcp_port": 1433}}},
    {"bindings": {"IP3": {"ip_address": "::1", "enabled": True}}},
    {"bindings": {"IP1": {"enabled": True}}},
    {"bindings": {"IP1": {"ip_address": "secret", "enabled": True}}},
    {"bindings": {"IP1": {"ip_address": "192.0.2.2", "enabled": True}}},
    {"bindings": {"IP1": {"ip_address": "192.0.2.1", "enabled": False}}},
    {"bindings": {"IP1": {"ip_address": "192.0.2.1", "enabled": "true"}}},
    {"listen_on_all_ips": True, "bindings": {"IPAll": {"enabled": True}}},
    {"listen_on_all_ips": True, "bindings": {"IPAll": {"ip_address": "::1", "tcp_port": 1}}},
    {"listen_on_all_ips": True, "bindings": {"IP1": {"ip_address": "192.0.2.1", "tcp_port": 1}}},
])
def test_no_partial_diff_for_unsafe_binding(registry, settings):
    result = module.plan({"keep_alive_ms": 45000, **settings}, "ERP")
    assert result["result"] is False and not result["changes"] and "secret" not in str(result)


@pytest.mark.parametrize("options", [
    {"tcp_port": 0}, {"tcp_port": 65536}, {"tcp_port": True}, {"tcp_port": None},
    {"tcp_port": "1433,1433"}, {"tcp_port": "1,"}, {"tcp_port": ""}, {"tcp_port": "1\n"},
    {"tcp_port": 1433, "use_dynamic_port": True}, {"use_dynamic_port": False},
    {"use_dynamic_port": 1}, {"dynamic_ports": "0"}, {"active": True},
])
def test_invalid_port_or_read_only_properties(registry, options):
    result = module.plan({"bindings": {"IP1": {"ip_address": "192.0.2.1", **options}}}, "ERP")
    assert result["result"] is False and result["changes"] == {}


def test_inactive_address_is_not_a_usable_target(registry):
    registry[TCP + r"\IP2"]["Active"] = 0
    result = module.plan({"bindings": {"IP2": {"ip_address": "::1", "enabled": True}}}, "ERP")
    assert result["result"] is False and "inactive" in result["error"]["message"].lower()


def test_refuse_mismatched_setup_and_non_numeric_scope(registry):
    setup = registry[BASE + r"\Setup"]
    setup["PatchLevel"] = "16.0.1000.6"
    assert module.plan({"keep_alive_ms": 60000}, "ERP")["result"] is False
    setup["PatchLevel"] = "15.0.2000.5"
    registry[TCP + r"\IP2"]["IpAddress"] = "fe80::1%secret"
    result = module.info("ERP")
    assert result["result"] is False and "secret" not in str(result)


def test_partial_inventory_never_reports_success(registry, monkeypatch):
    def denied(key, i):
        if i:
            raise PermissionError("secret")
        return "IPAll"

    monkeypatch.setattr(sys.modules["winreg"], "EnumKey", denied)
    result = module.info("ERP")
    assert result["result"] is False and "secret" not in str(result)
    monkeypatch.setattr(sys.modules["winreg"], "EnumKey", lambda key, i: "IPAll")
    assert module.info("ERP")["result"] is False


def test_examples_use_the_public_names():
    for fn in (module.info, module.plan):
        assert "CLI Example:" in fn.__doc__ and ".. code-block:: bash" in fn.__doc__
        assert f"win_mssql_network.{fn.__name__} " in fn.__doc__


def test_binding_projection(registry):
    info = module.info("ERP", include_settings=True)
    bindings = info["item"]["settings"]["bindings"]
    assert bindings["IP2"] == {"ip_address": "::1", "enabled": False, "use_dynamic_port": True}
    result = module.set_tcp_bindings(bindings, info["item"]["id"]["instance_id"], "ERP", test=True)
    assert result["result"] and result["status"] == "noop" and not result["changes"]
    assert module.plan({"bindings": bindings}, "ERP")["applicable"] is True
    assert module.plan({"listen_on_all_ips": True}, "ERP")["applicable"] is False
    registry[TCP]["ListenOnAllIPs"] = 1
    assert module.info("ERP", include_settings=True)["item"]["metadata"]["omitted"]["bindings"]


@pytest.mark.parametrize("ignored", [False, True])
def test_ipall_registry_readback(registry, monkeypatch, ignored):
    from saltext.mssql.modules import win_mssql_windows_mod as windows

    registry[TCP]["ListenOnAllIPs"] = 1
    writes = []
    provider = sys.modules["winreg"]
    provider.KEY_SET_VALUE = 2
    read = provider.OpenKey

    def open_key(hive, path, reserved, access):
        if access == 259:
            assert path == TCP + r"\IPAll"
            return nullcontext(path)
        return read(hive, path, reserved, access)

    def set_value(path, key, reserved, kind, value):
        assert kind == 1 and reserved == 0
        writes.append((key, value))
        if not ignored:
            registry[path][key] = value

    provider.OpenKey, provider.SetValueEx = open_key, set_value
    kwargs = dict(instance_name="ERP", settings={"dynamic_ports": "0"})
    plan = windows.set_tcp_port(test=True, **kwargs)
    assert plan["result"] is True and not writes
    result = windows.set_tcp_port(confirm=True, **kwargs)
    if ignored:
        assert result["result"] is False and result["status"] == "uncertain"
        assert result["restart_required"] is None and not result["changes"]
        assert writes == [("TcpDynamicPorts", "0")]
    else:
        assert result["result"] is True and result["changes"] == plan["plan"]
        registry[TCP + r"\IPAll"]["TcpDynamicPorts"] = "51000"
        repeat = windows.set_tcp_port(confirm=True, **kwargs)
        assert repeat["result"] and repeat["status"] == "noop" and repeat["changes"] == {}
        assert writes == [("TcpDynamicPorts", "0"), ("TcpPort", "")]


def test_protocol_projection_roundtrip(registry):
    from saltext.mssql.modules import win_mssql_windows_mod as windows

    registry[TCP]["ListenOnAllIPs"] = 1
    item = windows.protocol_info("ERP", include_settings=True)["item"]
    assert item["settings"]["tcp"] == {"enabled": True, "tcp_port": 1433}
    for protocol, settings in item["settings"].items():
        if protocol == "tcp":
            result = windows.set_tcp_port(settings, test=True, **item["scope"])
        else:
            result = windows.set_protocol(protocol, test=True, **settings, **item["scope"])
        assert result["result"] and result["status"] == "noop" and not result["changes"]
