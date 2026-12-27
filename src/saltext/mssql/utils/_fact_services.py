"""Enumerate SQL WMI service identities and join to local SCM status."""

import json
import os
import re
import subprocess

from saltext.mssql.utils._platform import require_windows

# Never interpolate filters into PowerShell, WQL or provider namespaces.
_QUERY = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$root = 'root\Microsoft\SqlServer'
$namespaces = @(Get-CimInstance -Namespace $root -ClassName __NAMESPACE |
    Where-Object { $_.Name -match '^ComputerManagement[0-9]*$' })
if (!$namespaces.Count) { throw 'No SQL WMI provider' }
$managed = @(foreach ($ns in $namespaces) {
    Get-CimInstance -Namespace ($root + '\' + $ns.Name) -ClassName SqlService |
        Select-Object ServiceName, SQLServiceType
})
$scm = @(Get-CimInstance -ClassName Win32_Service -Property Name,State,StartMode,ProcessId |
    Select-Object Name, State, StartMode, ProcessId)
@{managed=$managed; scm=$scm} | ConvertTo-Json -Compress -Depth 4
"""

_TYPES = {
    1: "DatabaseEngine",
    2: "SQLServerAgent",
    3: "Search",
    4: "IntegrationServices",
    5: "AnalysisServices",
    6: "ReportingServices",
    7: "SQLServerBrowser",
    8: "NotificationServices",
    9: "FullTextLauncher",
    10: "PolyBaseEngine",
    11: "PolyBaseDataMovement",
    12: "Launchpad",
}
_EXTRA = {
    "sqlwriter": "SQLWriter",
    "sqltelemetry": "Telemetry",
    "sqlserverreportingservices": "ReportingServices",
    "powerbireportserver": "ReportingServices",
}
_DEFAULT = {
    "mssqlserver", "sqlserveragent", "msftesql", "mssqlserverolapservice", "reportserver",
    "mssqlfdlauncher", "sqlpbengine", "sqlpbdms", "mssqllaunchpad", "sqltelemetry",
}


def _filter(value):
    if value is None:
        return set()
    items = value if isinstance(value, list) else [value]
    if not items or not all(isinstance(item, str) and item for item in items):
        raise ValueError
    return {item.casefold() for item in items}


def filters(instance_name, service_type):
    names = _filter(instance_name)
    types = _filter(service_type)
    valid = {*_TYPES.values(), *_EXTRA.values(), "Unknown"}
    if types - {name.casefold() for name in valid}:
        raise ValueError
    if any(not re.fullmatch(r"[a-z0-9_$#]{1,16}", name) for name in names):
        raise ValueError
    return names, types


def _snapshot():
    require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    process = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", _QUERY],
        capture_output=True, check=True, timeout=60,
    )
    return json.loads(process.stdout.decode("utf-8-sig"))


def inventory(names, types):
    data = _snapshot()
    if not isinstance(data["managed"], list) or not isinstance(data["scm"], list):
        raise ValueError
    managed = {}
    for item in data["managed"]:
        key = item["ServiceName"].casefold()
        code = item["SQLServiceType"]
        if not key or type(code) is not int or code < 0 or managed.setdefault(key, code) != code:
            raise ValueError
    scm = {item["Name"].casefold(): item for item in data["scm"]}
    if not scm or len(scm) != len(data["scm"]) or managed.keys() - scm.keys():
        raise ValueError

    result = []
    for key in sorted(scm):
        code = managed.get(key)
        if code is None:
            kind = _EXTRA.get(key)
            if key.startswith("sqltelemetry$"):
                kind = "Telemetry"
            if not kind:
                continue
        else:
            kind = _TYPES.get(code, "Unknown")
        row = scm[key]
        name = row["Name"]
        instance = name.partition("$")[2] or ("MSSQLSERVER" if key in _DEFAULT else None)
        if names and (not instance or instance.casefold() not in names):
            continue
        if types and kind.casefold() not in types:
            continue
        if not row["State"] or not row["StartMode"] or type(row["ProcessId"]) is not int:
            raise ValueError
        result.append(dict(
            name=name, instance_name=instance, service_type=kind, sql_service_type=code,
            state=row["State"], start_mode=row["StartMode"], process_id=row["ProcessId"],
        ))
    return result
