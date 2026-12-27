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
    engine = dict(
        name="SQL Server (ERP)", type="SQL Server", owner="NODE-A", group="ERP role",
        state="Online", id="11111111-2222-3333-4444-555555555555",
    )
    network = dict(
        engine, name="Custom SQL VNN", type="Network Name", virtual="sql-erp",
        id="22222222-2222-3333-4444-555555555555",
    )
    disk = dict(
        engine, name="Data (1)", type="Physical Disk", id="33333333-2222-3333-4444-555555555555",
    )
    scope = dict(
        owner_group="ERP role", virtual="SQL-ERP", members=[engine, network, disk],
        expression="[Custom SQL VNN] and [Data (1)]",
    )
    row = dict(
        resource_id=engine["id"], group_id="44444444-2222-3333-4444-555555555555",
        scope=scope, instance="ERP", resource="SQL Server (ERP)", group="ERP role", state="Online",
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
    monkeypatch.setattr(fci._fci, "_snapshot", lambda _, **kwargs: snapshot("NODE-A", [resource()]))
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


@pytest.mark.parametrize("field,value", [
    ("resource_id", None), ("resource_id", "bad"),
    ("resource_id", "55555555-2222-3333-4444-555555555555"),
    ("group_id", "00000000-0000-0000-0000-000000000000"),
    ("owner_group", "Other role"), ("members", []),
])
def test_scope_must_bind_engine_to_group_before_scm(monkeypatch, field, value):
    row = resource()
    target = row if field in row else row["scope"]
    target[field] = value
    assert_scope_refused(monkeypatch, row)


def assert_scope_refused(monkeypatch, row):
    scm = Mock(return_value="running")
    monkeypatch.setattr(fci._fci, "_snapshot", Mock(return_value=snapshot("NODE-A", [row])))
    monkeypatch.setattr(_discovery, "_service", scm)
    observed = fci.service_preflight("ERP")
    assert observed["result"] is observed["changed"] is observed["control_supported"] is False
    assert observed["is_local_owner"] is observed["service_state"] is None
    assert observed["error"] == "Incomplete or conflicting FCI resource scope"
    scm.assert_not_called()


@pytest.mark.parametrize("expression", [
    "", None, "[Data (1)]", "[Custom SQL VNN] or [Data (1)]", "[Missing] and [Custom SQL VNN]",
    "[Custom SQL VNN] and [SQL Server (ERP)]", "[Custom SQL VNN] and [Custom SQL VNN]",
    "[Custom SQL VNN] and", "[Custom SQL VNN] trailing",
])
def test_scope_requires_complete_direct_dependencies(monkeypatch, expression):
    row = resource()
    row["scope"]["expression"] = expression
    assert_scope_refused(monkeypatch, row)


@pytest.mark.parametrize("index,field,value", [
    (0, "name", "different"), (0, "type", "SQL Server Agent"), (1, "virtual", "OTHER"),
    (1, "type", "Generic Service"), (1, "state", "Pending"), (1, "group", "other"),
    (2, "id", "22222222-2222-3333-4444-555555555555"), (2, "id", None),
    (2, "name", "Custom SQL VNN"), (2, "owner", "NODE-B"), (2, "state", "Offline"),
    (2, "type", "SQL Server"), (2, "type", ""),
])
def test_scope_rejects_conflicting_group_inventory(monkeypatch, index, field, value):
    row = resource()
    row["scope"]["members"][index][field] = value
    assert_scope_refused(monkeypatch, row)


@pytest.mark.parametrize("field", ["group_id", "resource_id", "dependency_id"])
def test_replacement_behind_same_names_is_not_stable(monkeypatch, field):
    after = resource()
    scope = after["scope"]
    replacement = "55555555-2222-3333-4444-555555555555"
    if field == "dependency_id":
        scope["members"][1]["id"] = replacement
    else:
        after[field] = replacement
        if field == "resource_id":
            scope["members"][0]["id"] = replacement
    probe = Mock(side_effect=[snapshot("NODE-A", [resource()]), snapshot("NODE-A", [after])])
    monkeypatch.setattr(fci._fci, "_snapshot", probe)
    monkeypatch.setattr(_discovery, "_service", Mock(return_value="running"))
    observed = fci.service_preflight("ERP")
    assert observed["result"] is False and observed["service_state"] is None
    assert observed["error"] == "FCI ownership evidence changed during preflight"


def test_service_only_collects_identity_and_dependencies_with_fixed_local_query(provider, monkeypatch):
    run = provider[-1]
    monkeypatch.setattr(_discovery, "_service", Mock(return_value="running"))
    assert fci.service_preflight("erp")["result"] is True
    assert run.call_count == 2
    for call in run.call_args_list:
        command, = call.args
        script = command[-1]
        assert call.kwargs["env"]["SALTEXT_FCI_INSTANCE"] == "erp"
        for query in ("Get-ClusterResourceDependency", "DependencyExpression", "VirtualServerName",
                      "$r.Id", "$groups[0].Id", "$groups[0] | Get-ClusterResource", "$member.Id"):
            assert query in script
        for forbidden in ("MSSQL16.ERP", "-Cluster ", "-ComputerName", "Invoke-", "Stop-", "Start-",
                          "Move-", "Restart-", "Set-", "Add-", "Remove-"):
            assert forbidden.lower() not in script.lower()
    assert fci.owner("erp")["result"] is True
    assert "Get-ClusterResourceDependency" not in run.call_args.args[0][-1]


@pytest.mark.parametrize("other", [
    resource(instance="OTHER", group="Other group", resource_id="55555555-2222-3333-4444-555555555555",
             group_id="66666666-2222-3333-4444-555555555555"),
    resource(instance="OTHER", resource="Other engine", resource_id="55555555-2222-3333-4444-555555555555",
             group_id="66666666-2222-3333-4444-555555555555"),
    resource(instance="OTHER", group="Other group", resource="Other engine"),
])
def test_scope_rejects_reused_cluster_identity(monkeypatch, other):
    scm = Mock(return_value="running")
    data = snapshot("NODE-A", [resource(), other])
    monkeypatch.setattr(fci._fci, "_snapshot", Mock(return_value=data))
    monkeypatch.setattr(_discovery, "_service", scm)
    observed = fci.service_preflight("ERP")
    assert observed["result"] is False and observed["is_local_owner"] is None
    scm.assert_not_called()


def test_inventory_order_is_not_identity(monkeypatch):
    before, after = resource(), resource()
    after["scope"]["members"].reverse()
    probe = Mock(side_effect=[snapshot("NODE-A", [item]) for item in (before, after)])
    monkeypatch.setattr(fci._fci, "_snapshot", probe)
    monkeypatch.setattr(_discovery, "_service", Mock(return_value="running"))
    assert fci.service_preflight("ERP")["result"] is True
    assert after["scope"]["members"][0]["name"] == "Data (1)"


@pytest.mark.parametrize("expression", ["[Custom SQL VNN]", "([Custom SQL VNN] AND [Data (1)])"])
def test_supported_network_dependency_shapes(monkeypatch, expression):
    row = resource()
    row["scope"]["expression"] = expression
    monkeypatch.setattr(fci._fci, "_snapshot", Mock(return_value=snapshot("NODE-A", [row])))
    monkeypatch.setattr(_discovery, "_service", Mock(return_value="running"))
    assert fci.service_preflight("ERP")["result"] is True


@pytest.mark.parametrize("problem", [None, "invalid", "collision", "braced", "missing"])
def test_only_distinct_well_formed_sql_resource_ids_are_accepted(monkeypatch, problem):
    row = resource()
    other = dict(
        instance="Other", resource="Second engine", group="Other group",
        resource_id="55555555-2222-3333-4444-555555555555",
        group_id="66666666-2222-3333-4444-555555555555",
    )
    if problem == "invalid":
        other["resource_id"] = "SECRET"
    elif problem == "collision":
        other["group_id"] = row["resource_id"]
    elif problem == "braced":
        other["resource_id"] = "{" + row["resource_id"] + "}"
    elif problem == "missing":
        del row["scope"]
    scm = Mock(return_value="running")
    data = snapshot("NODE-A", [other, row])
    monkeypatch.setattr(fci._fci, "_snapshot", Mock(return_value=data))
    monkeypatch.setattr(_discovery, "_service", scm)
    observed = fci.service_preflight("ERP")
    assert observed["result"] is (problem is None)
    assert "SECRET" not in str(observed)
    if problem:
        scm.assert_not_called()
