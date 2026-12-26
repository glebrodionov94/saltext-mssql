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
$item = $null
foreach ($ns in $namespaces) {
    $path = $root + '\' + $ns.Name
    try {
        $matchesForInstance = @(Get-WmiObject -Namespace $path -Class HADRServiceSettings |
            Where-Object { $_.InstanceName -eq $env:SALTEXT_LOCAL_SQL_INSTANCE })
    } catch { continue }
    if ($matchesForInstance.Count -eq 1) {
        $item = $matchesForInstance[0]
        break
    }
}
if ($null -eq $item) { throw 'Local HADRServiceSettings provider or instance unavailable' }
if ($null -eq $item.HADRServiceEnabled) { throw 'Unknown HADRServiceEnabled value' }
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$admin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$cluster = (Get-Service -Name ClusSvc -ErrorAction SilentlyContinue).Status -eq 'Running'
if ($env:SALTEXT_HADR_CHANGE -ne 'read') {
    if (!$admin) { throw 'Local Administrator rights required' }
    if ($env:SALTEXT_HADR_CHANGE -eq '1' -and !$cluster) { throw 'WSFC service is not running' }
    $result = $item.ChangeHADRService([uint32]$env:SALTEXT_HADR_CHANGE)
    if ($result.ReturnValue -ne 0) { throw 'ChangeHADRService failed' }
    [void]$item.Get()
    if ($null -eq $item.HADRServiceEnabled) { throw 'Unknown HADRServiceEnabled after change' }
}
@{configured=[bool]$item.HADRServiceEnabled; admin=$admin; cluster=$cluster} |
    ConvertTo-Json -Compress
"""


def setting(instance_name, enabled=None):
    """Read or change one local instance, without stopping a service."""
    require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    env = dict(os.environ)
    env["SALTEXT_LOCAL_SQL_INSTANCE"] = instance_name
    env["SALTEXT_HADR_CHANGE"] = "read" if enabled is None else str(int(enabled))
    result = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
        env=env, capture_output=True, timeout=60, check=False,
    )
    if result.returncode:
        raise RuntimeError("SQL Server WMI request failed. Check HADRServiceSettings and local rights")
    return json.loads(result.stdout.decode("utf-8-sig"))
