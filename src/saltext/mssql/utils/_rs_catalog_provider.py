"""Inspect local Report Server CIM metadata and guard individual timeout writes."""

import json
import os
import re
import subprocess

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _platform

TIMEOUTS = {"logon_timeout": "SetDatabaseLogonTimeout", "query_timeout": "SetDatabaseQueryTimeout"}

_HEADER = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
"""
_DISCOVER = r"""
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
if ($upgrade) { $fields += 'Version' }
$rows = @(Get-CimInstance -Namespace $ns -ClassName $class -Property $fields |
    Where-Object { $_.InstanceName -eq $name })
if ($rows.Count -ne 1) { exit 1 }
$c = $rows[0]
$setters = @{}
foreach ($method in $schema.CimClassMethods) {
    if ($method.Name -cnotin @('SetDatabaseLogonTimeout','SetDatabaseQueryTimeout')) { continue }
    $params = @($method.Parameters | Where-Object { $_.CimType -eq 'SInt32' })
    if ($method.Parameters.Count -ne 2 -or $params.Count -ne 2) { continue }
    $inParam = @($params | Where-Object { $_.Qualifiers['In'].Value -eq $true })
    $outParam = @($params | Where-Object { $_.Qualifiers['Out'].Value -eq $true })
    if ($inParam.Count -ne 1 -or $outParam.Count -ne 1 -or $outParam[0].Name -cne 'HRESULT') {
        continue
    }
    $arg = $inParam[0].Name
    if ($arg -ceq 'LogonTimeout' -or
        ($method.Name -ceq 'SetDatabaseQueryTimeout' -and $arg -ceq 'QueryTimeout')) {
        $setters[$method.Name] = $arg
    }
}
$row = @{
    version=$c.Version
    identity=$c.InstallationID; setters=$setters
    name=$c.InstanceName; provider=[int]$versions[0].Name.Substring(1)
    native=($c.IsSharePointIntegrated -is [bool] -and !$c.IsSharePointIntegrated)
    initialized=$c.IsInitialized; installation=(![string]::IsNullOrWhiteSpace($c.InstallationID))
    machine=[Environment]::MachineName; server=$c.DatabaseServerName; database=$c.DatabaseName
    logon_type=$c.DatabaseLogonType; logon_timeout=$c.DatabaseLogonTimeout
    query_timeout=$c.DatabaseQueryTimeout; methods=@($schema.CimClassMethods | ForEach-Object Name)
}
"""

_SCRIPT = _HEADER + '$name = [Console]::In.ReadToEnd()' + _DISCOVER + "\n$row | ConvertTo-Json -Compress"
_WRITE = _HEADER + r"""
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$before = $request.before
$name = $before.name
""" + _DISCOVER + r"""
if ($row.initialized -isnot [bool] -or !$row.initialized -or !$row.native) { exit 1 }
foreach ($field in 'logon_type','logon_timeout','query_timeout') {
    if ($row[$field] -isnot [int] -and $row[$field] -isnot [uint32] -and
        $row[$field] -isnot [uint16] -and $row[$field] -isnot [int16]) { exit 1 }
}
foreach ($key in 'name','identity','provider','native','initialized','machine','server',
        'database','logon_type','logon_timeout','query_timeout') {
    if ($null -eq $row[$key] -or $row[$key] -cne $before.$key) { exit 1 }
}
$method = $request.method
$arg = $setters[$method]
if (!$arg -or $arg -cne $before.setters.$method) { exit 1 }
$arguments = @{}
$arguments[$arg] = [int]$request.value
$result = Invoke-CimMethod -InputObject $c -MethodName $method -Arguments $arguments
if (@($result).Count -ne 1 -or $result.HRESULT -isnot [int] -or $result.HRESULT -ne 0) { exit 1 }
if ($null -ne $result.ReturnValue) {
    if ($result.ReturnValue -isnot [int] -and $result.ReturnValue -isnot [uint32]) { exit 1 }
    if ($result.ReturnValue -ne 0) { exit 1 }
}
$result.HRESULT | ConvertTo-Json -Compress
"""


def _read(name, upgrade=False):
    script = "$upgrade = $true\n" + _SCRIPT if upgrade else _SCRIPT
    return _run(script, name.encode("ascii"))


def _set_timeout(row, key, value):
    method = TIMEOUTS[key]
    payload = {"before": row, "method": method, "value": value}
    return _run(_WRITE, json.dumps(payload).encode("ascii"))


def _run(script, payload):
    _platform.require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    proc = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", script],
        input=payload,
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


def inspect(name, methods, upgrade=False, requested=None):
    if not isinstance(name, str) or not name.isascii() or name.upper() not in ("SSRS", "PBIRS"):
        return failure("Select SSRS or PBIRS")
    try:
        row = _read(name.upper(), upgrade=True) if upgrade else _read(name.upper())
    except Exception:
        return failure("Cannot read the local Report Server CIM provider; check setup and rights")
    try:
        report = {
            "result": True,
            "changes": {},
            "catalog": _project(row, name.upper()),
            "advertised_methods": sorted(set(row["methods"]).intersection(methods)),
        }
        if requested is not None:
            state = report["catalog"]
            diff = {key: value for key, value in requested.items() if state[key] != value}
            report["blockers"] = timeout_blockers(row, state, diff)
        if upgrade:
            version = row.get("version")
            report["script_inputs"] = {}
            if isinstance(version, str) and re.fullmatch(r"[1-9][0-9]{0,3}(?:\.[0-9]{1,6}){3}", version):
                report["script_inputs"] = {
                    "DatabaseName": report["catalog"]["database"], "ServerVersion": version
                }
        return report
    except (AttributeError, KeyError, TypeError, ValueError):
        return failure("Expected a native v14+ provider and complete, local catalog settings")


def review(report, action, required, checks, proposed=None, blockers=()):
    missing = sorted(set(required).difference(report["advertised_methods"]))
    report.update(
        kind="review",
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


def timeout_blockers(row, state, diff):
    blockers = []
    if not state["initialized"] or state["logon_type"] != 2:
        blockers.append("Require an initialized local service account binding")
    if (not isinstance(row.get("identity"), str) or not row["identity"].strip()
            or any(state[key] >= 2**31 for key in TIMEOUTS)):
        blockers.append("Invalid installation or timeout metadata")
    for key in diff:
        method = TIMEOUTS[key]
        allowed = ("LogonTimeout", "QueryTimeout") if key == "query_timeout" else ("LogonTimeout",)
        if method not in row["methods"] or row.get("setters", {}).get(method) not in allowed:
            blockers.append("Missing or unsupported catalog timeout method")
    return blockers


def reconcile(name, requested, confirm, test):
    if not isinstance(name, str) or not name.isascii() or name.upper() not in ("SSRS", "PBIRS"):
        return _operation.outcome("failed", "Select SSRS or PBIRS", code="invalid_name", stage="validation")
    name = name.upper()
    try:
        row = _read(name)
        state = _project(row, name)
        diff = {
            key: {"old": state[key], "new": value}
            for key, value in requested.items() if state[key] != value
        }
        blockers = timeout_blockers(row, state, diff)
        if blockers:
            return _operation.outcome("failed", blockers[0], code="blocked", stage="preflight")
    except Exception:
        return _operation.outcome("failed", "Cannot validate local Report Server catalog and rights",
                                  code="inspection_failed", stage="inspection")
    if not diff:
        return _operation.outcome("noop", "Catalog timeouts already match")
    if test:
        return _operation.outcome("planned", "Catalog timeouts would change", diff)
    if not confirm:
        return _operation.outcome("failed", "Changing catalog timeouts requires confirm=True",
                                  code="consent_required", stage="validation")
    changes = {}
    for key, delta in diff.items():
        stage = "write"
        try:
            status = _set_timeout(row, key, delta["new"])
            if type(status) is not int or status != 0:
                raise ValueError
            stage = "readback"
            after = _read(name)
            expected = {**state, key: delta["new"]}
            if _project(after, name) != expected or any(
                row[field] != after[field] for field in ("identity", "machine", "server", "setters")
            ):
                raise ValueError
        except Exception:
            return _operation.outcome(
                "partial" if changes else "uncertain",
                f"Cannot confirm {key}; inspect both timeouts before retrying. No rollback.",
                changes, stage=stage, code="timeout_unverified", readback="unknown",
            )
        row, state = after, expected
        changes[key] = delta
    return _operation.outcome("applied", "Catalog timeouts verified", changes)
