"""Manage only documented -T entries in the local SQL WMI startup string."""

import json
import os
import re
import subprocess

from saltext.mssql.utils._platform import require_windows

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$root = 'root\Microsoft\SqlServer'
$namespaces = @(Get-WmiObject -Namespace $root -Class __NAMESPACE |
    Where-Object { $_.Name -match '^ComputerManagement[0-9]+$' } |
    Sort-Object { [int]($_.Name -replace '^ComputerManagement','') } -Descending)
$item = $null
foreach ($ns in $namespaces) {
    $path = $root + '\' + $ns.Name
    try {
        $items = @(Get-WmiObject -Namespace $path -Class SqlServiceAdvancedProperty |
            Where-Object { $_.ServiceName -eq $env:SALTEXT_SQL_SERVICE -and
                $_.SqlServiceType -eq 1 -and $_.PropertyName -eq 'STARTUPPARAMETERS' })
    } catch { continue }
    if ($items.Count -eq 1) { $item = $items[0]; break }
}
if ($null -eq $item) { throw 'Startup property unavailable' }
if ($env:SALTEXT_SQL_WRITE -eq '1') {
    if ($item.PropertyStrValue -cne $env:SALTEXT_SQL_EXPECTED) { throw 'Concurrent change' }
    $result = $item.SetStringValue($env:SALTEXT_SQL_NEW)
    if ($result.ReturnValue -ne 0) { throw 'SetStringValue failed' }
    [void]$item.Get()
}
@{parameters=$item.PropertyStrValue; readonly=[bool]$item.IsReadOnly} | ConvertTo-Json -Compress
"""


def parameters(service, old=None, new=None):
    require_windows()
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    env = dict(os.environ, SALTEXT_SQL_SERVICE=service, SALTEXT_SQL_WRITE="0")
    if new is not None:
        env.update(SALTEXT_SQL_WRITE="1", SALTEXT_SQL_EXPECTED=old, SALTEXT_SQL_NEW=new)
    result = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
        env=env, capture_output=True, check=False, timeout=60,
    )
    if result.returncode:
        raise RuntimeError("Check local SQL WMI permissions, provider and current startup parameters")
    data = json.loads(result.stdout.decode("utf-8-sig"))
    if not data["parameters"] or data["readonly"]:
        raise RuntimeError("SQL service startup parameters are empty or read-only")
    return data["parameters"]


class Refusal(ValueError):
    """Safe trace-flag request diagnostic."""


def _flag(item):
    value = item.strip()
    if re.fullmatch(r"-T[1-9][0-9]{0,9}", value) and int(value[2:]) <= 2147483647:
        return int(value[2:])
    if value.startswith(("-T", "/T")):
        raise Refusal("Unsupported trace flag syntax in startup parameters")
    return None


def flags(raw):
    values = [n for item in raw.split(";") if (n := _flag(item)) is not None]
    return sorted(_numbers(values)) if values else []


def _numbers(values):
    if not isinstance(values, (tuple, list)) or not values:
        raise Refusal("Specify a nonempty list of trace flags")
    if any(type(n) is not int or not 1 <= n <= 2147483647 for n in values):
        raise Refusal("Trace flags must be positive integers")
    if len(set(values)) != len(values):
        raise Refusal("Duplicate startup flag")
    return set(values)


def validate(exact, include, exclude, clear_all, allow_remove):
    if type(allow_remove) is not bool:
        raise Refusal("allow_remove must be a boolean")
    if type(clear_all) is not bool:
        raise Refusal("clear_all must be a boolean")
    if sum((exact is not None, include is not None or exclude is not None, clear_all)) != 1:
        raise Refusal("Choose exactly one mode: flags, include/exclude, or clear_all")
    if exact is not None:
        _numbers(exact)
    elif not clear_all:
        add = _numbers(include) if include is not None else set()
        remove = _numbers(exclude) if exclude is not None else set()
        if add & remove:
            raise Refusal("A flag cannot be included and excluded together")


def plan(raw, exact, include, exclude, clear_all, allow_remove):
    validate(exact, include, exclude, clear_all, allow_remove)
    old = set(flags(raw))
    if clear_all:
        new = set()
    elif exact is not None:
        new = set(exact)
    else:
        new = (old | set(include or [])) - set(exclude or [])
    if old == new:
        return raw, {}
    if old - new and allow_remove is not True:
        raise Refusal("Removing startup flags requires allow_remove=True")
    items = raw.split(";")
    if not all(any(item.strip().startswith(key) for item in items) for key in ("-d", "-e", "-l")):
        raise Refusal("Cannot verify the master database, error log and master log arguments")
    if any(item.count('"') % 2 for item in items):
        raise Refusal("Ambiguous quoted startup parameter")
    kept = [item for item in items if _flag(item) not in old - new]
    index = len(kept)
    while index and not kept[index - 1].strip():
        index -= 1
    kept[index:index] = [f"-T{n}" for n in sorted(new - old)]
    return ";".join(kept), {"flags": {"old": sorted(old), "new": sorted(new)}}
