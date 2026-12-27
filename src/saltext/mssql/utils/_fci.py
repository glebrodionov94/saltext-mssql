"""Local SQL Server FCI evidence; never route to the owner."""

import json
import os
import re
import subprocess
import uuid

from saltext.mssql.utils import _discovery

_INSTANCE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,15}")
_NODE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,13}[A-Za-z0-9])?")


class _Refusal(Exception):
    """Only fixed diagnostics, never provider text."""


_SERVICE_SCOPE = r"""
    $row.resource_id = [string]$r.Id
    $row.group_id = [string]$groups[0].Id
    if ($row.instance -eq $env:SALTEXT_FCI_INSTANCE) {
        $virtual = @($r | Get-ClusterParameter -Name VirtualServerName)
        $dependency = @($r | Get-ClusterResourceDependency)
        if ($virtual.Count -ne 1 -or $dependency.Count -ne 1 -or
            [string]$dependency[0].Resource -ne $row.resource) { throw 'Ambiguous scope' }
        $members = @(foreach ($member in $groups[0] | Get-ClusterResource) {
            $item = @{
                id = [string]$member.Id
                name = [string]$member.Name
                type = [string]$member.ResourceType
                owner = [string]$member.OwnerNode
                group = [string]$member.OwnerGroup
                state = [string]$member.State
            }
            if ($item.type -eq 'Network Name') {
                $name = @($member | Get-ClusterParameter -Name Name)
                if ($name.Count -ne 1) { throw 'Ambiguous network name' }
                $item.virtual = [string]$name[0].Value
            }
            $item
        })
        $row.scope = @{
            owner_group = [string]$r.OwnerGroup
            virtual = [string]$virtual[0].Value
            expression = [string]$dependency[0].DependencyExpression
            members = $members
        }
    }
"""

# Fixed, local-only query. Match by instance parameter, never by display name.
_QUERY = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Import-Module "$PSHOME\Modules\FailoverClusters\FailoverClusters.psd1"
$rows = @(foreach ($r in Get-ClusterResource) {
    if ([string]$r.ResourceType -ne 'SQL Server') { continue }
    $parameter = @($r | Get-ClusterParameter -Name InstanceName)
    $groups = @(Get-ClusterGroup | Where-Object { $_.Name -eq [string]$r.OwnerGroup })
    if ($parameter.Count -ne 1 -or $groups.Count -ne 1) { throw 'Ambiguous metadata' }
    $row = @{
        instance = [string]$parameter[0].Value
        resource = [string]$r.Name
        owner = [string]$r.OwnerNode
        state = [string]$r.State
        group = [string]$groups[0].Name
        group_owner = [string]$groups[0].OwnerNode
        group_state = [string]$groups[0].State
    }
    # SERVICE_SCOPE
    $row
})
$up = @(foreach ($n in Get-ClusterNode) {
    if ([string]$n.State -eq 'Up') { [string]$n.Name }
})
@{node=[Environment]::MachineName; resources=$rows; up_nodes=$up} |
    ConvertTo-Json -Depth 7 -Compress
"""


def _check_local(instance_name):
    import winreg

    matches = [
        item for item in _discovery.discover_instances()
        if item["name"].lower() == instance_name.lower()
    ]
    if len(matches) != 1:
        raise _Refusal("Expected exactly one registered local SQL Server instance")
    instance_id = matches[0]["instance_id"]
    if not re.fullmatch(
        r"MSSQL(?:14|15|16|17)\.[A-Za-z0-9_]{1,16}", instance_id, re.I | re.ASCII
    ):
        raise _Refusal("Unsupported SQL Server instance ID")
    root = rf"SOFTWARE\Microsoft\Microsoft SQL Server\{instance_id}"
    version = _discovery._value(root + r"\Setup", "Version")
    edition = _discovery._value(root + r"\Setup", "Edition")
    if not (
        isinstance(version, str)
        and re.fullmatch(r"1[4-7](?:\.[0-9]+){3}", version)
        and version[:2] == instance_id[5:7]
        and isinstance(edition, str)
        and re.fullmatch(
            r"(?:Standard|Enterprise|Developer|Evaluation) Edition(?: \(64-bit\))?",
            edition,
            re.I | re.ASCII,
        )
    ):
        raise _Refusal("Unsupported or unreadable local SQL Server version or edition")
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            root + r"\Cluster",
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ):
            pass
    except FileNotFoundError:
        raise _Refusal("No local FCI registry key for this instance") from None


def _snapshot(instance_name, *, service=False):
    _check_local(instance_name)
    exe = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    query = _QUERY.replace("# SERVICE_SCOPE", _SERVICE_SCOPE) if service else _QUERY
    proc = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", query],
        env=dict(os.environ, SALTEXT_FCI_INSTANCE=instance_name) if service else None,
        capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
    )
    if proc.returncode or proc.stderr:
        raise _Refusal("Local cluster query failed; check WSFC tools and access")
    return json.loads(proc.stdout.decode("utf-8-sig"))


def _identity(value):
    if not isinstance(value, str):
        raise ValueError
    guid = uuid.UUID(value)
    if not guid.int or str(guid) != value.lower():
        raise ValueError
    return guid


def _group_inventory(row, scope, reserved_ids):
    members = scope["members"]
    if not isinstance(members, list) or scope["owner_group"] != row["group"]:
        raise ValueError
    ids = set(reserved_ids)
    inventory = {}
    for member in members:
        guid = _identity(member["id"])
        name = member["name"]
        if not (
            isinstance(name, str) and name.strip() and name.lower() not in inventory
            and isinstance(member["type"], str) and member["type"].strip()
            and guid not in ids and member["group"] == row["group"]
            and member["owner"] == row["owner"]
        ):
            raise ValueError
        ids.add(guid)
        inventory[name.lower()] = member
    return inventory


def _check_dependencies(scope, inventory, engine):
    # Accept a flat conjunction only. Never infer health from part of an expression.
    expression = scope["expression"]
    if not isinstance(expression, str):
        raise ValueError
    if expression.startswith("(") and expression.endswith(")"):
        expression = expression[1:-1]
    reference = r"\[[^\[\]\r\n]+\]"
    if not re.fullmatch(rf"{reference}(?:[ \t]+and[ \t]+{reference})*", expression, re.I | re.ASCII):
        raise ValueError
    dependencies = {}
    for token in re.findall(reference, expression):
        name = token[1:-1].lower()
        member = inventory[name]
        if member is engine or name in dependencies or member["state"] != "Online":
            raise ValueError
        dependencies[name] = member
    (network,) = [item for item in dependencies.values() if item["type"] == "Network Name"]
    if not (
        _NODE.fullmatch(scope["virtual"]) and _NODE.fullmatch(network["virtual"])
        and network["virtual"].lower() == scope["virtual"].lower()
    ):
        raise ValueError


def _check_scope(row, rows):
    try:
        ids = {_identity(item[key]) for item in rows for key in ("resource_id", "group_id")}
        if len(ids) != 2 * len(rows):
            raise ValueError
        for field in ("group", "resource"):
            values = [item[field] for item in rows]
            if not all(isinstance(value, str) and value.strip() for value in values):
                raise ValueError
            if len({value.lower() for value in values}) != len(rows):
                raise ValueError
        scope = row["scope"]
        engine_id = _identity(row["resource_id"])
        inventory = _group_inventory(row, scope, ids - {engine_id})
        (engine,) = [item for item in inventory.values() if item["type"] == "SQL Server"]
        if not (
            engine_id == _identity(engine["id"])
            and engine["name"] == row["resource"] and engine["state"] == "Online"
        ):
            raise ValueError
        _check_dependencies(scope, inventory, engine)
        members = [inventory[key] for key in sorted(inventory)]
        return dict(row, scope=dict(scope, members=members))
    except (KeyError, TypeError, ValueError):
        raise _Refusal("Incomplete or conflicting FCI resource scope") from None


def _observe(instance_name, *, service=False):
    if not isinstance(instance_name, str) or not _INSTANCE.fullmatch(instance_name):
        raise _Refusal("Invalid local instance name")
    data = _snapshot(instance_name, service=True) if service else _snapshot(instance_name)
    try:
        rows = data["resources"]
        if not isinstance(rows, list) or not all(_INSTANCE.fullmatch(r["instance"]) for r in rows):
            raise ValueError
        (row,) = [r for r in rows if r["instance"].lower() == instance_name.lower()]
        members = data["up_nodes"]
        if not isinstance(members, list) or not all(_NODE.fullmatch(n) for n in members):
            raise ValueError
        up = [n.lower() for n in members]
        if not (
            all(isinstance(row[k], str) and row[k].strip() for k in ("group", "resource"))
            and row["state"] == row["group_state"] == "Online"
            and _NODE.fullmatch(data["node"])
            and _NODE.fullmatch(row["owner"])
            and _NODE.fullmatch(row["group_owner"])
            and row["owner"].lower() == row["group_owner"].lower()
            and up.count(data["node"].lower()) == up.count(row["owner"].lower()) == 1
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise _Refusal("Incomplete or conflicting online FCI ownership evidence") from None
    if service:
        row = _check_scope(row, rows)
    return data["node"], row


def inspect_owner(instance_name, *, service=False):
    report = dict(result=False, changed=False, is_local_owner=None)
    if service:
        report.update(control_supported=False, service_state=None)
    try:
        node, row = _observe(instance_name, service=service)
        local = row["owner"].lower() == node.lower()
        if service:
            if not local:
                report.update(is_local_owner=False, error="The local node is not the FCI owner")
                return report
            name = instance_name.upper()
            state = _discovery._service(name if name == "MSSQLSERVER" else "MSSQL$" + name)
            if (node, row) != _observe(instance_name, service=True):
                raise _Refusal("FCI ownership evidence changed during preflight")
            report["is_local_owner"] = True
            if state in ("running", "stopped", "starting", "stopping", "paused"):
                report["service_state"] = state
            if state != "running":
                raise _Refusal("Local Database Engine service not confirmed running")
        report.update(result=True, is_local_owner=local)
    except _Refusal as exc:
        report["error"] = str(exc)
    except Exception:
        report["error"] = "Local FCI evidence unavailable"
    return report
