"""Projected, read-only local report server CIM access for inventory and previews."""

import json
import os
import subprocess

from saltext.mssql.utils import _operation
from saltext.mssql.utils._platform import require_windows

_HEADER = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$root = 'root\Microsoft\SQLServer\ReportServer\RS_' + $request.product
$versions = @(Get-CimInstance -Namespace $root -ClassName __NAMESPACE |
    Where-Object { $_.Name -match '^v[0-9]+$' })
if ($versions.Count -ne 1 -or [int]$versions[0].Name.Substring(1) -lt 14) { exit 1 }
$ns = $root + '\' + $versions[0].Name + '\Admin'
$fields = @('InstanceName','IsSharePointIntegrated') + $request.properties
$items = @(Get-CimInstance -Namespace $ns -ClassName MSReportServer_ConfigurationSetting -Property $fields)
if ($items.Count -ne 1) { exit 1 }
$c = $items[0]
if ($c.InstanceName -ne $request.product -or $c.IsSharePointIntegrated -isnot [bool] -or
    $c.IsSharePointIntegrated) { exit 1 }
"""


class Refusal(ValueError):
    """Fixed, operator-safe validation message."""


def product(name):
    if not isinstance(name, str) or not name.isascii() or name.upper() not in ("PBIRS", "SSRS"):
        raise Refusal("Select the local SSRS or PBIRS instance")
    return name.upper()


def read(name, properties, script):
    """Only static internal projections and scripts; no caller-supplied commands."""
    request = {"product": product(name), "properties": properties}
    require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    proc = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", _HEADER + script],
        input=json.dumps(request).encode("ascii"),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=45,
    )
    return json.loads(proc.stdout.decode("utf-8-sig"))


def namespace_version(name):
    """Project only the namespace selected by the native instance guard."""
    return read(name, [], "ConvertTo-Json -InputObject $versions[0].Name -Compress")


def failure(exc):
    error = "Local report server read failed; check native WMI v14+, access and provider data"
    if isinstance(exc, Refusal):
        return _operation.outcome("failed", str(exc), stage="validation", code="refused")
    return _operation.outcome("failed", error, stage="inspection", code="inspection_failed")
