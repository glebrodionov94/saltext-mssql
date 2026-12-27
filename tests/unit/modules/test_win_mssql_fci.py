"""Read-only FCI diagnostics; no live Windows or cluster dependencies."""

import contextlib
import inspect
import json
import subprocess
import sys
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_fci_mod as fci
from saltext.mssql.utils import _discovery


def test_loader_is_local_and_read_only(monkeypatch):
    monkeypatch.setattr(fci, "_is_windows", lambda: False)
    assert fci.__virtual__()[0] is False
    monkeypatch.setattr(fci, "_is_windows", lambda: True)
    assert fci.__virtual__() == "win_mssql_fci"
    assert str(inspect.signature(fci.owner)) == "(instance_name='MSSQLSERVER')"
    assert "win_mssql_fci.owner instance_name=" in fci.owner.__doc__


def snapshot(node, resources):
    return dict(node=node, up_nodes=["NODE-A", "NODE-B"], resources=resources)


def resource(**changes):
    row = dict(
        instance="ERP", resource="SQL Server (ERP)", group="ERP role", state="Online",
        group_state="Online", owner="NODE-A", group_owner="node-a",
    )
    return {**row, **changes}


@pytest.mark.parametrize("local", [True, False])
def test_owner_matches_instance_not_first_resource(monkeypatch, local):
    probe = Mock(return_value=snapshot(
        node="node-a" if local else "NODE-B",
        resources=[resource(instance="Other"), resource()],
    ))
    monkeypatch.setattr(fci._fci, "_snapshot", probe)
    observed = fci.owner("erp")
    assert observed == dict(result=True, changed=False, is_local_owner=local)
    probe.assert_called_once_with("erp")


@pytest.mark.parametrize("name", [None, 42, "", "ERP\n", ".", r"node\ERP", "tcp:node", "a" * 17])
def test_invalid_target_never_discovered(monkeypatch, name):
    probe = Mock()
    monkeypatch.setattr(fci._fci, "_snapshot", probe)
    observed = fci.owner(name)
    assert observed["result"] is False and observed["error"] == "Invalid local instance name"
    probe.assert_not_called()


@pytest.mark.parametrize("rows", [
    [], [resource(instance="Other")], [resource(), resource(instance="erp")],
    [resource(state="Offline")], [resource(group_state="Pending")],
    [resource(group_owner="node-b")], [resource(group="")], [resource(resource=None)],
    [resource(owner="", group_owner="")], [resource(owner="node-a.lab", group_owner="node-a.lab")],
    [resource(instance=None), resource()],
])
def test_missing_ambiguous_or_unstable_evidence_is_not_passive(monkeypatch, rows):
    monkeypatch.setattr(fci._fci, "_snapshot", lambda _: snapshot(node="NODE-A", resources=rows))
    observed = fci.owner("ERP")
    assert observed["result"] is False and observed["changed"] is False
    assert observed["is_local_owner"] is None
    assert observed["error"] == "Incomplete or conflicting online FCI ownership evidence"


def test_provider_error_is_not_an_owner_or_a_disclosure(monkeypatch, caplog):
    monkeypatch.setattr(fci._fci, "_snapshot", Mock(side_effect=PermissionError("SECRET")))
    observed = fci.owner()
    assert observed["result"] is False and observed["is_local_owner"] is None
    assert "SECRET" not in str(observed) + caplog.text


@pytest.fixture
def provider(monkeypatch):
    scan = Mock(return_value=[dict(name="ERP", instance_id="MSSQL16.ERP")])
    setup = {"Edition": "Enterprise Edition (64-bit)", "Version": "16.0.1000.6"}
    registry = Mock(KEY_READ=1, KEY_WOW64_64KEY=256)
    registry.OpenKey.return_value = contextlib.nullcontext()
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(_discovery, "discover_instances", scan)
    monkeypatch.setattr(_discovery, "_value", lambda path, key: setup[key])
    monkeypatch.setenv("SystemRoot", "C:/Windows")
    payload = json.dumps(snapshot(node="NODE-A", resources=[resource()])).encode()
    run = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=payload))
    monkeypatch.setattr(subprocess, "run", run)
    return scan, setup, registry, run


def test_local_registry_then_fixed_read_only_cluster_query(provider):
    scan, _, registry, run = provider
    assert fci.owner("erp")["is_local_owner"] is True
    scan.assert_called_once_with()
    args = registry.OpenKey.call_args.args
    assert args[1].endswith(r"\MSSQL16.ERP\Cluster") and args[3] == 257
    command, = run.call_args.args
    assert command[1:4] == ["-NoProfile", "-NonInteractive", "-Command"]
    assert run.call_args.kwargs["timeout"] == 30
    script = command[-1]
    for query in ("Get-ClusterResource", "Get-ClusterGroup", "Get-ClusterParameter",
                  "InstanceName", "Get-ClusterNode"):
        assert query in script
    for forbidden in ("MSSQL16.ERP", "-Cluster ", "-ComputerName", "Invoke-",
                      "Stop-", "Start-", "Move-", "Restart-", "Set-"):
        assert forbidden.lower() not in script.lower()


@pytest.mark.parametrize(
    "problem", ["missing", "duplicate", "path", "edition", "version", "key", "acl"]
)
def test_unsupported_local_instance_never_calls_cluster(provider, problem):
    scan, setup, registry, run = provider
    if problem == "missing":
        scan.return_value = []
    elif problem == "duplicate":
        scan.return_value *= 2
    elif problem == "path":
        scan.return_value[0]["instance_id"] = r"..\other"
    elif problem == "edition":
        setup["Edition"] = "Express Edition"
    elif problem == "version":
        setup["Version"] = "13.0.1000.1"
    else:
        registry.OpenKey.side_effect = FileNotFoundError if problem == "key" else PermissionError
    observed = fci.owner("ERP")
    assert observed["result"] is False and observed["is_local_owner"] is None
    if problem == "key":
        assert observed["error"] == "No local FCI registry key for this instance"
    if problem == "acl":
        assert observed["error"] == "Local FCI evidence unavailable"
    if problem in ("edition", "version"):
        assert observed["error"] == "Unsupported or unreadable local SQL Server version or edition"
    run.assert_not_called()


@pytest.mark.parametrize("code,body", [(1, b"SECRET"), (0, b"SECRET"), (0, b"[]")])
def test_native_provider_failures_are_sanitized(provider, code, body):
    run = provider[-1]
    run.return_value = subprocess.CompletedProcess([], code, stdout=body, stderr=b"")
    observed = fci.owner("ERP")
    assert observed["result"] is False and "SECRET" not in str(observed)
    run.assert_called_once()


@pytest.mark.parametrize("instance,service", [("MSSQLSERVER", "MSSQLSERVER"), ("ERP", "MSSQL$ERP")])
def test_preflight_observes_twice_without_authorizing_control(monkeypatch, instance, service):
    probe = Mock(return_value=snapshot(node="NODE-A", resources=[resource(instance=instance)]))
    scm = Mock(return_value="running")
    monkeypatch.setattr(fci._fci, "_snapshot", probe)
    monkeypatch.setattr(_discovery, "_service", scm)
    assert fci.service_preflight(instance) == dict(
        result=True, changed=False, is_local_owner=True, control_supported=False,
        service_state="running",
    )
    assert probe.call_count == 2
    scm.assert_called_once_with(service)
    assert "win_mssql_fci.service_preflight instance_name=" in fci.service_preflight.__doc__
    public = {k for k, v in vars(fci).items() if not k.startswith("_") and callable(v)}
    assert public == {"owner", "service_preflight"}
    assert str(inspect.signature(fci.service_preflight)) == "(instance_name='MSSQLSERVER')"


@pytest.mark.parametrize("node,owner", [("NODE-B", False), (None, None)])
def test_no_service_probe_for_passive_or_unknown(monkeypatch, node, owner):
    probe = Mock(return_value=snapshot(node=node, resources=[resource()]))
    scm = Mock()
    monkeypatch.setattr(fci._fci, "_snapshot", probe)
    monkeypatch.setattr(_discovery, "_service", scm)
    observed = fci.service_preflight("ERP")
    assert observed["result"] is observed["control_supported"] is observed["changed"] is False
    assert observed["is_local_owner"] is owner and observed["error"]
    scm.assert_not_called()


@pytest.mark.parametrize(
    "state", ["stopped", "starting", "paused", "SECRET", PermissionError("SECRET")]
)
def test_service_must_be_confirmed_running(monkeypatch, state):
    monkeypatch.setattr(fci._fci, "_snapshot", lambda _: snapshot("NODE-A", [resource()]))
    monkeypatch.setattr(_discovery, "_service", Mock(side_effect=[state]))
    observed = fci.service_preflight("ERP")
    assert observed["result"] is observed["changed"] is observed["control_supported"] is False
    assert "SECRET" not in str(observed) and observed["error"]


@pytest.mark.parametrize("after", [
    snapshot(node="NODE-A", resources=[resource(group="new")]),
    snapshot(node="NODE-A", resources=[resource(owner="NODE-B", group_owner="NODE-B")]),
    TimeoutError("SECRET"),
])
def test_changed_or_lost_evidence_during_service_probe_fails_closed(monkeypatch, after):
    probe = Mock(side_effect=[snapshot(node="NODE-A", resources=[resource()]), after])
    monkeypatch.setattr(fci._fci, "_snapshot", probe)
    monkeypatch.setattr(_discovery, "_service", Mock(return_value="running"))
    observed = fci.service_preflight("ERP")
    assert observed["result"] is observed["changed"] is observed["control_supported"] is False
    assert observed["is_local_owner"] is None and "SECRET" not in str(observed)


@pytest.mark.parametrize(
    "members", [None, [], ["NODE-A"], ["NODE-B"], ["NODE-A", "node-a", "NODE-B"]]
)
def test_local_and_owner_nodes_must_be_unambiguous_up_members(monkeypatch, members):
    data = dict(node="NODE-B", up_nodes=members, resources=[resource()])
    monkeypatch.setattr(fci._fci, "_snapshot", lambda _: data)
    observed = fci.owner("ERP")
    assert observed["result"] is False and observed["is_local_owner"] is None
