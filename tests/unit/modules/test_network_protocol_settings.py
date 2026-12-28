"""Standalone protocol reconciliation against an in-memory registry only."""

import copy
import sys
from contextlib import nullcontext

import pytest

from saltext.mssql.modules import win_mssql_network_mod as module
from saltext.mssql.states import win_mssql_network_mod as state
from saltext.mssql.utils import _discovery

from .test_win_mssql_network import BASE, NP, TCP, registry  # noqa: F401

IDENT = "MSSQL15.ERP"
PIPE = r"\\.\pipe\ERP\query"
SETTINGS = {"keep_alive_ms": 45000, "pipe_name": PIPE}


@pytest.fixture
def reg(registry):
    fake = sys.modules["winreg"]
    read = fake.OpenKey
    query = fake.QueryValueEx

    def read_value(path, field):
        if field not in registry[path]:
            raise FileNotFoundError("secret provider details")
        return query(path, field)

    fake.QueryValueEx = read_value
    registry[_discovery._REGISTRY_PATH] = {"ERP": IDENT}

    def open_key(hive, path, reserved, access):
        if access == 259:
            assert hive == "local" and path in (TCP, NP) and not reserved
            fake.handles.append(path)
            return nullcontext(path)
        return read(hive, path, reserved, access)

    def write(path, field, reserved, kind, value):
        assert path in fake.handles and not reserved
        assert field in registry[path] and kind == fake.QueryValueEx(path, field)[1]
        fake.writes.append((path, field, value))
        registry[path][field] = value

    fake.data = registry
    fake.handles = []
    fake.writes = []
    fake.KEY_SET_VALUE = 2
    fake.OpenKey = open_key
    fake.SetValueEx = write
    return fake


def reconcile(**kwargs):
    return module.set_protocol_settings(**{
        "settings": SETTINGS, "instance_name": "ERP", "instance_id": IDENT, **kwargs,
    })


def test_preview_and_consent(reg):
    before = copy.deepcopy((reg.data, SETTINGS))
    preview = reconcile(test=True)
    assert preview["result"] and preview["restart_required_if_applied"]
    assert preview["status"] == "planned" and not preview["restart_required"]
    assert preview["service_name"] == "MSSQL$ERP"
    assert preview["plan"] == module.plan(SETTINGS, "ERP")["plan"]
    assert preview["rollback"] == {
        "instance_name": "ERP", "instance_id": IDENT,
        "settings": {"keep_alive_ms": 30000, "pipe_name": reg.data[NP]["PipeName"]},
    }
    for options in ({}, {"confirm": 1}, {"test": "False", "confirm": True}):
        refused = reconcile(**options)
        assert not refused["result"] and "confirm" in refused["error"]["message"]
    assert before == (reg.data, SETTINGS)
    assert not reg.handles and not reg.writes


@pytest.mark.parametrize("settings", [
    {}, None, {"bindings": {}}, {"enabled": True}, {"listen_on_all_ips": False},
    {"keep_alive_ms": True}, {"keep_alive_ms": -1}, {"keep_alive_ms": 2**31},
    {"keep_alive_ms": "45000"}, {"keep_alive_ms": 1.5}, {"pipe_name": None},
    {"pipe_name": r"\\server\pipe\ERP"}, {"pipe_name": r"\\.\pipe\..\query"},
    {"pipe_name": PIPE + "\n"}, {"pipe_name": PIPE + "\x00"}, {"pipe_name": PIPE + "x" * 256},
    {"pipe_name": PIPE + "\\"}, {"pipe_name": PIPE + "/child"},
])
def test_invalid_settings(reg, settings):
    refused = reconcile(settings=settings, confirm=True)
    assert not refused["result"] and not reg.handles and not reg.writes


@pytest.mark.parametrize("options", [
    {"instance_name": r"host\ERP"}, {"instance_name": "OTHER"},
    {"instance_id": "MSSQL15.OTHER"}, {"instance_id": "mssql15.erp"},
    {"instance_id": None}, {"instance_id": IDENT + "\n"},
])
def test_exact_instance(reg, options):
    assert not reconcile(**options, confirm=True)["result"]
    assert not reg.handles and not reg.writes


@pytest.mark.parametrize("key, field, value, reason", [
    (TCP, "KeepAlive", "30000", "type"), (NP, "PipeName", 1, "type"),
    (TCP, "KeepAlive", 2**31, "keep_alive_ms"), (NP, "PipeName", None, "missing"),
    (_discovery._REGISTRY_PATH, "ERP", "MSSQL15.OTHER", "registration"),
    (_discovery._REGISTRY_PATH, "ERP", 1, "type"),
    (BASE + r"\Setup", "PatchLevel", "16.0.2000.5", "version"),
])
def test_unsupported_layout(reg, key, field, value, reason):
    if value is None:
        del reg.data[key][field]
    else:
        reg.data[key][field] = value
    refused = reconcile(confirm=True)
    assert not refused["result"] and reason in refused["error"]["message"]
    assert not reg.handles and not reg.writes


def test_cluster_or_ambiguous_registration(reg, monkeypatch):
    reg.data[BASE + r"\Cluster"] = {}
    assert "Cluster" in reconcile(confirm=True)["error"]["message"]
    del reg.data[BASE + r"\Cluster"]
    monkeypatch.setattr(_discovery, "discover_instances", lambda: [
        {"name": name, "instance_id": IDENT} for name in ("ERP", "OTHER")
    ])
    assert "Ambiguous" in reconcile(confirm=True)["error"]["message"]
    assert not reg.handles and not reg.writes


def test_apply_verify_repeat_and_reverse(reg):
    saved = copy.deepcopy(reg.data)
    changed = reconcile(confirm=True)
    assert changed["result"] and changed["status"] == "applied" and changed["restart_required"]
    assert reg.writes == [(TCP, "KeepAlive", 45000), (NP, "PipeName", PIPE)]
    assert reg.data[NP]["Enabled"] == 0
    for options in ({"confirm": True}, {"test": True}, {"settings": {"pipe_name": PIPE.upper()}}):
        same = reconcile(**options)
        assert same["result"] and not same["changes"] and same["status"] == "noop"
        assert not same["restart_required"] and not same["rollback"]
    assert reg.handles == [TCP, NP] and len(reg.writes) == 2
    assert module.set_protocol_settings(**changed["rollback"], confirm=True)["result"]
    assert reg.data == saved and len(reg.writes) == 4


@pytest.mark.parametrize("value", [0, 2147483647])
def test_single_keep_alive(reg, value):
    reg.data[TCP]["ListenOnAllIPs"] = 1
    changed = reconcile(settings={"keep_alive_ms": value}, confirm=True)
    assert changed["result"] and reg.writes == [(TCP, "KeepAlive", value)]
    assert reg.handles == [TCP]
    assert changed["rollback"]["settings"] == {"keep_alive_ms": 30000}


def test_single_pipe_default_instance(reg, monkeypatch):
    monkeypatch.setattr(_discovery, "discover_instances", lambda: [
        {"name": "MSSQLSERVER", "instance_id": IDENT},
    ])
    reg.data[_discovery._REGISTRY_PATH] = {"MSSQLSERVER": IDENT}
    changed = module.set_protocol_settings({"pipe_name": PIPE}, IDENT, confirm=True)
    assert changed["result"] and changed["service_name"] == "MSSQLSERVER"
    assert reg.handles == [NP] and reg.writes == [(NP, "PipeName", PIPE)]


@pytest.mark.parametrize("fault", ["denied", "registration", "layout", "old"])
def test_preflight_both_handles_before_first_write(reg, fault):
    open_key = reg.OpenKey

    def intercept(hive, path, reserved, access):
        if access == 259 and path == NP:
            if fault == "denied":
                raise PermissionError("secret provider details")
            if fault == "registration":
                reg.data[_discovery._REGISTRY_PATH]["ERP"] = "MSSQL15.OTHER"
            elif fault == "layout":
                reg.data[NP]["PipeName"] = 5
            else:
                reg.data[TCP]["KeepAlive"] = 10000
        return open_key(hive, path, reserved, access)

    reg.OpenKey = intercept
    failed = reconcile(confirm=True)
    assert not failed["result"] and failed["status"] == "failed" and not reg.writes
    assert TCP in reg.handles and "secret" not in str(failed)


@pytest.mark.parametrize("fault", ["ignored", "exception", "registration", "final"])
def test_uncertain_write_stops_without_replay(reg, fault):
    write = reg.SetValueEx

    def intercept(path, field, reserved, kind, value):
        if fault == "ignored":
            reg.writes.append((path, field, value))
            return
        write(path, field, reserved, kind, value)
        if fault == "exception":
            raise PermissionError("secret provider details")
        if fault == "registration":
            reg.data[_discovery._REGISTRY_PATH]["ERP"] = "MSSQL15.OTHER"
        if fault == "final" and path == NP:
            reg.data[TCP]["KeepAlive"] = 10

    reg.SetValueEx = intercept
    failed = reconcile(confirm=True)
    assert not failed["result"] and failed["status"] == "uncertain"
    assert failed["restart_required"] is None and not failed["changes"]
    assert failed["planned_changes"] and failed["rollback"]
    assert "secret" not in str(failed) and "Unverified" in failed["error"]["message"]
    assert len(reg.writes) == (2 if fault == "final" else 1)


def test_state_preview_consent_apply_repeat(reg, monkeypatch):
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_network.set_protocol_settings": module.set_protocol_settings,
        "win_mssql_network.set_tcp_bindings": module.set_tcp_bindings,
    }, raising=False)
    assert state.__virtual__() == "win_mssql_network"
    monkeypatch.setattr(state, "__opts__", {"test": True}, raising=False)
    args = dict(name="erp-network", settings=SETTINGS, instance_name="ERP", instance_id=IDENT)
    preview = state.protocol_settings(**args, confirm=True)
    assert preview["result"] is None and preview["changes"] and not reg.handles
    assert "MSSQL$ERP" in preview["comment"] and preview["rollback"]["instance_id"] == IDENT
    state.__opts__["test"] = False
    assert state.protocol_settings(**args)["result"] is False and not reg.handles
    applied = state.protocol_settings(**args, confirm=True)
    assert applied["result"] and applied["changes"] == preview["changes"]
    assert "restart MSSQL$ERP separately" in applied["comment"]
    for test_mode in (True, False):
        state.__opts__["test"] = test_mode
        same = state.protocol_settings(**args, confirm=True)
        assert same["result"] is True and not same["changes"] and len(reg.writes) == 2
    assert "win_mssql_network.protocol_settings:" in state.protocol_settings.__doc__
    assert "win_mssql_network.set_protocol_settings " in module.set_protocol_settings.__doc__


def test_state_preserves_uncertain_write_warning(reg, monkeypatch):
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_network.set_protocol_settings": module.set_protocol_settings,
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    reg.SetValueEx = lambda *args: None
    failed = state.protocol_settings("erp", SETTINGS, IDENT, "ERP", confirm=True)
    assert failed["result"] is False and not failed["changes"]
    assert "Unverified" in failed["comment"] and failed["rollback"]["instance_id"] == IDENT


@pytest.mark.parametrize("bad", [1, None, b"secret"])
def test_malformed_registration_has_specific_failure(reg, monkeypatch, bad):
    monkeypatch.setattr(_discovery, "discover_instances", lambda: [
        {"name": "ERP", "instance_id": bad},
    ])
    failed = reconcile(confirm=True)
    assert not failed["result"] and "instance ID" in failed["error"]["message"]
    assert not reg.handles and not reg.writes and "secret" not in str(failed)


def test_state_example_binds_without_dispatch():
    import inspect

    import salt.utils.yaml

    example = inspect.getdoc(state.protocol_settings).split(".. code-block:: yaml")[1]
    high = salt.utils.yaml.safe_load(example)
    args = high["erp-network"]["win_mssql_network.protocol_settings"]
    kwargs = {key: value for entry in args for key, value in entry.items()}
    bound = inspect.signature(state.protocol_settings).bind("erp-network", **kwargs)
    assert bound.arguments["confirm"] is False and bound.arguments["settings"] == SETTINGS


def test_read_settings_and_previews(reg):
    info = module.info("ERP", include_settings=True)
    assert info["result"] and info["exists"]
    item = info["item"]
    assert item["scope"] == {"instance_name": "ERP"} and item["id"] == {"instance_id": IDENT}
    settings = item["settings"]
    assert module.plan(settings, **item["scope"])["status"] == "noop"
    props = {key: settings[key] for key in ("keep_alive_ms", "pipe_name")}
    assert reconcile(settings=props, test=True)["status"] == "noop"
    preview = reconcile(test=True)
    assert preview["status"] == "planned" and preview["changes"] == {}
    assert preview["plan"] == module.plan(SETTINGS, "ERP")["plan"]
    assert not reg.handles and not reg.writes


def test_second_write_failure_keeps_verified_prefix(reg):
    write = reg.SetValueEx
    attempts = []

    def fail_second(*args):
        attempts.append(args[1])
        if len(attempts) == 2:
            raise PermissionError("private-marker")
        write(*args)

    reg.SetValueEx = fail_second
    reply = reconcile(confirm=True)
    assert reply["status"] == "uncertain" and reply["result"] is False
    assert reply["changes"] == {"tcp": {"keep_alive_ms": {"old": 30000, "new": 45000}}}
    assert attempts == ["KeepAlive", "PipeName"] and "private-marker" not in repr(reply)


def test_invalid_input_never_reads_registry(reg, monkeypatch):
    monkeypatch.setattr(_discovery, "discover_instances", lambda: pytest.fail("registry read"))
    assert reconcile(settings={"keep_alive_ms": False}, test=True)["status"] == "failed"
    bad = {"IP1": {"ip_address": "192.0.2.1", "enabled": None}}
    assert module.set_tcp_bindings(bad, IDENT, "ERP", confirm=True)["status"] == "failed"
    assert module.plan({"bindings": bad}, "ERP")["status"] == "failed"
