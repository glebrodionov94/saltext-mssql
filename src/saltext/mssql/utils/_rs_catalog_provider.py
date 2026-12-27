"""Read a narrow projection of local Report Server CIM metadata, never call methods."""

import json
import os
import re
import subprocess

from saltext.mssql.utils import _platform

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$name = [Console]::In.ReadToEnd()
if ($name -cnotin @('SSRS','PBIRS')) { exit 1 }
$root = 'root\Microsoft\SQLServer\ReportServer\RS_' + $name
$versions = @(Get-CimInstance -Namespace $root -ClassName __NAMESPACE |
    Where-Object { $_.Name -match '^v[0-9]+$' })
if ($versions.Count -ne 1) { exit 1 }
$ns = $root + '\' + $versions[0].Name + '\Admin'
$class = 'MSReportServer_ConfigurationSetting'
$schema = Get-CimClass -Namespace $ns -ClassName $class
$fields = @('InstanceName','InstallationID','IsSharePointIntegrated','IsInitialized',
    'DatabaseServerName','DatabaseName','DatabaseLogonType','DatabaseLogonTimeout',
    'DatabaseQueryTimeout')
$rows = @(Get-CimInstance -Namespace $ns -ClassName $class -Property $fields |
    Where-Object { $_.InstanceName -eq $name })
if ($rows.Count -ne 1) { exit 1 }
$c = $rows[0]
@{
    name=$c.InstanceName; provider=[int]$versions[0].Name.Substring(1)
    native=($c.IsSharePointIntegrated -is [bool] -and !$c.IsSharePointIntegrated)
    initialized=$c.IsInitialized; installation=(![string]::IsNullOrWhiteSpace($c.InstallationID))
    machine=[Environment]::MachineName; server=$c.DatabaseServerName; database=$c.DatabaseName
    logon_type=$c.DatabaseLogonType; logon_timeout=$c.DatabaseLogonTimeout
    query_timeout=$c.DatabaseQueryTimeout; methods=@($schema.CimClassMethods | ForEach-Object Name)
} | ConvertTo-Json -Compress
"""


def _read(name):
    _platform.require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    proc = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
        input=name.encode("ascii"),
        capture_output=True,
        timeout=30,
        check=True,
    )
    return json.loads(proc.stdout.decode("utf-8-sig"))


def failure(reason):
    return {"result": False, "changes": {}, "error": reason}


def valid_target(database, instance):
    return (
        isinstance(database, str)
        and database.lower()
        not in ("master", "msdb", "model", "tempdb", "resource", "distribution")
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", database) is not None
        and isinstance(instance, str)
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]{0,15}", instance) is not None
    )


def _project(row, name):
    if (
        row["name"].upper() != name
        or row["native"] is not True
        or type(row["provider"]) is not int
        or row["provider"] < 14
        or row["installation"] is not True
        or type(row["initialized"]) is not bool
        or not isinstance(row["methods"], list)
        or not row["methods"]
        or not all(isinstance(item, str) for item in row["methods"])
    ):
        raise ValueError
    state = {
        "name": name,
        "provider": row["provider"],
        "installation": True,
        "initialized": row["initialized"],
    }
    for key in ("logon_timeout", "query_timeout"):
        if type(row[key]) is not int or not 0 <= row[key] < 2**32:
            raise ValueError
        state[key] = row[key]
    database, server = row["database"], row["server"]
    if database in (None, "") and server in (None, "") and not state["initialized"]:
        state.update(database=None, instance_name=None, logon_type=None)
        return state
    machine, sep, instance = server.partition("\\")
    if not machine or machine.casefold() != row["machine"].casefold():
        raise ValueError
    if not sep:
        instance = "MSSQLSERVER"
    if not valid_target(database, instance):
        raise ValueError
    if type(row["logon_type"]) is not int or row["logon_type"] not in (0, 1, 2):
        raise ValueError
    state.update(database=database, instance_name=instance, logon_type=row["logon_type"])
    return state


def inspect(name, methods):
    if not isinstance(name, str) or not name.isascii() or name.upper() not in ("SSRS", "PBIRS"):
        return failure("Select SSRS or PBIRS")
    try:
        row = _read(name.upper())
    except Exception:
        return failure("Cannot read the local Report Server CIM provider; check setup and rights")
    try:
        return {
            "result": True,
            "changes": {},
            "catalog": _project(row, name.upper()),
            "advertised_methods": sorted(set(row["methods"]).intersection(methods)),
        }
    except (AttributeError, KeyError, TypeError, ValueError):
        return failure("Expected a native v14+ provider and complete, local catalog settings")


def review(report, action, required, checks, proposed=None, blockers=()):
    missing = sorted(set(required).difference(report["advertised_methods"]))
    report.update(
        action=action,
        read_only=True,
        result=not missing and not blockers,
        required_methods=sorted(required),
        missing_methods=missing,
        blockers=list(blockers),
        manual_checks=list(checks),
        proposed=proposed or {},
    )
    if not report["result"]:
        report["error"] = "Review local blockers and missing provider methods"
    return report
