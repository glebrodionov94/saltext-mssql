"""Access the local SQL Server WMI provider through Windows PowerShell."""

import json
import os
import subprocess

from saltext.mssql.utils._platform import require_windows

# Command text is constant. The SQL instance never becomes PowerShell or WQL code.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$root = 'root\Microsoft\SqlServer'
$namespaces = @(Get-WmiObject -Namespace $root -Class __NAMESPACE |
    Where-Object { $_.Name -match '^ComputerManagement[0-9]+$' } |
    Sort-Object { [int]($_.Name -replace '^ComputerManagement','') } -Descending)
function SameInstance($row) {
    return $row.InstanceName -is [string] -and [string]::Equals(
        $row.InstanceName, $env:SALTEXT_LOCAL_SQL_INSTANCE, [StringComparison]::OrdinalIgnoreCase)
}
function Configured($row) {
    $value = $row.HADRServiceEnabled
    if ($value -is [bool]) { return $value }
    if (($value -is [uint32] -or $value -is [int]) -and $value -in 0,1) {
        return [bool]$value
    }
    throw 'Unknown HADRServiceEnabled value'
}
function RefreshSetting($row) {
    [void]$row.Get()
    if (!(SameInstance $row)) { throw 'HADR instance changed' }
    return Configured $row
}
$item = $null
foreach ($ns in $namespaces) {
    $path = $root + '\' + $ns.Name
    try {
        $matchesForInstance = @(Get-WmiObject -Namespace $path -Class HADRServiceSettings |
            Where-Object { SameInstance $_ })
    } catch { continue }
    if ($matchesForInstance.Count -gt 1) { throw 'Ambiguous HADR instance' }
    if ($matchesForInstance.Count -eq 1) {
        $item = $matchesForInstance[0]
        break
    }
}
if ($null -eq $item) { throw 'Local HADRServiceSettings provider or instance unavailable' }
$configured = Configured $item
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$admin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
function ClusterReady {
    $services = @(Get-Service -Name ClusSvc -ErrorAction SilentlyContinue)
    if ($services.Count -ne 1) { return $false }
    $service = $services[0]
    if (![string]::Equals($service.Name, 'ClusSvc', [StringComparison]::OrdinalIgnoreCase)) {
        return $false
    }
    return $service.Status -eq 'Running' -and [string]$service.StartType -in 'Automatic','Manual'
}
$changing = $env:SALTEXT_HADR_CHANGE -ne 'read'
if ($changing) {
    if (!$admin) { throw 'Local Administrator rights required' }
    $desired = $env:SALTEXT_HADR_CHANGE -eq '1'
    # The caller only writes a transition from the opposite setting.
    if ($configured -eq $desired) { throw 'HADR setting changed since preflight' }
    if ((RefreshSetting $item) -ne $configured) { throw 'Stale HADR setting' }
    if ($desired -and !(ClusterReady)) { throw 'WSFC service is not ready' }
    $result = $item.ChangeHADRService([uint32]$env:SALTEXT_HADR_CHANGE)
    $code = $result.ReturnValue
    if (($code -isnot [uint32] -and $code -isnot [int]) -or $code -ne 0) {
        throw 'ChangeHADRService failed'
    }
    $configured = RefreshSetting $item
    if ($configured -ne $desired) { throw 'HADR setting did not converge' }
}
$cluster = ClusterReady
if ($changing -and $desired -and !$cluster) { throw 'WSFC unavailable after enable' }
@{configured=$configured; admin=$admin; cluster=$cluster} |
    ConvertTo-Json -Compress
"""


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate HADR provider field")
    return fields


def setting(instance_name, enabled=None):
    """Read or change one local instance, without stopping a service."""
    require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    env = dict(os.environ)
    env["SALTEXT_LOCAL_SQL_INSTANCE"] = instance_name
    env["SALTEXT_HADR_CHANGE"] = "read" if enabled is None else str(int(enabled))
    try:
        status = _request(executable, env)
    except (OSError, ValueError, subprocess.SubprocessError):
        status = None
    if status is None or (enabled is True and not status["cluster"]):
        message = "SQL Server WMI request failed. Check HADRServiceSettings and local rights."
        if enabled is not None:
            message += " Inspect the local Always On setting before retrying."
        raise RuntimeError(message)
    return status


def _request(executable, env):
    result = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
        env=env, capture_output=True, timeout=60, check=False,
    )
    if result.returncode:
        return None
    status = json.loads(result.stdout.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
    if (
        not isinstance(status, dict)
        or status.keys() != {"configured", "admin", "cluster"}
        or any(type(value) is not bool for value in status.values())
    ):
        return None
    return status
