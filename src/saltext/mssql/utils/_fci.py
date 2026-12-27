"""Local SQL Server FCI evidence; never route to the owner."""

import json
import os
import re
import subprocess

from saltext.mssql.utils import _discovery

_INSTANCE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,15}")
_NODE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,13}[A-Za-z0-9])?")


class _Refusal(Exception):
    """Only fixed diagnostics, never provider text."""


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
    @{
        instance = [string]$parameter[0].Value
        resource = [string]$r.Name
        owner = [string]$r.OwnerNode
        state = [string]$r.State
        group = [string]$groups[0].Name
        group_owner = [string]$groups[0].OwnerNode
        group_state = [string]$groups[0].State
    }
})
$up = @(foreach ($n in Get-ClusterNode) {
    if ([string]$n.State -eq 'Up') { [string]$n.Name }
})
@{node=[Environment]::MachineName; resources=$rows; up_nodes=$up} |
    ConvertTo-Json -Depth 4 -Compress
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


def _snapshot(instance_name):
    _check_local(instance_name)
    exe = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    proc = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", _QUERY],
        capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
    )
    if proc.returncode or proc.stderr:
        raise _Refusal("Local cluster query failed; check WSFC tools and access")
    return json.loads(proc.stdout.decode("utf-8-sig"))


def _observe(instance_name):
    if not isinstance(instance_name, str) or not _INSTANCE.fullmatch(instance_name):
        raise _Refusal("Invalid local instance name")
    data = _snapshot(instance_name)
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
    return data["node"], row


def inspect_owner(instance_name, *, service=False):
    report = dict(result=False, changed=False, is_local_owner=None)
    if service:
        report.update(control_supported=False, service_state=None)
    try:
        node, row = _observe(instance_name)
        local = row["owner"].lower() == node.lower()
        if service:
            if not local:
                report.update(is_local_owner=False, error="The local node is not the FCI owner")
                return report
            name = instance_name.upper()
            state = _discovery._service(name if name == "MSSQLSERVER" else "MSSQL$" + name)
            if (node, row) != _observe(instance_name):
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
