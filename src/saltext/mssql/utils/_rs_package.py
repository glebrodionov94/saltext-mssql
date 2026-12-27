"""Local report product resources and narrowly projected edition evidence."""

import json
import ntpath
import subprocess

from saltext.mssql.utils import _rs_ops_provider as local

_MEDIA = {
    "SSRS": ("SQLServerReportingServices.exe", "Microsoft SQL Server Reporting Services"),
    "PBIRS": ("PowerBIReportServer.exe", "Microsoft Power BI Report Server"),
}

# SqlServerDsc ConvertTo-SqlDscEditionName at e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21.
_EDITIONS = {
    2176971986: ("SSRS", "Developer", "SQL Server Developer"),
    2017617798: ("PBIRS", "Developer", "Power BI Report Server - Developer"),
    1369084056: ("PBIRS", "Evaluation", "Power BI Report Server - Evaluation"),
}
_CIM = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$ns = 'root\Microsoft\SqlServer\ReportServer\RS_' + $request.name + '\v' + $request.major
$rows = @(Get-CimInstance -Namespace $ns -ClassName MSReportServer_Instance `
    -Property InstanceID,EditionID,IsSharePointIntegrated -OperationTimeoutSec 10 |
    Select-Object -First 2)
if ($rows.Count -ne 1 -or $rows[0].InstanceID -ne $request.name -or
    $rows[0].IsSharePointIntegrated -ne $false -or $null -eq $rows[0].EditionID) { exit 1 }
[Console]::Write([uint32]$rows[0].EditionID)
"""


def edition_labels(name, code):
    """Return short and display names; reject evidence for another product."""
    owner, edition, label = _EDITIONS.get(code, (name, "Unknown", "Unknown"))
    if owner != name:
        raise ValueError
    return edition, label


def edition(name, version):
    import win32api

    exe = ntpath.join(win32api.GetSystemDirectory(), r"WindowsPowerShell\v1.0\powershell.exe")
    request = {"name": name, "major": int(version.split(".")[0])}
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", _CIM],
        input=json.dumps(request).encode("ascii"),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=20,
        check=True,
    )
    code = json.loads(result.stdout)
    if type(code) is not int or not 0 <= code <= 0xFFFFFFFF:
        raise ValueError
    return {"edition_id": code, "edition": edition_labels(name, code)[0]}


def _version(info, key):
    high, low = info[key + "MS"], info[key + "LS"]
    if not all(type(v) is int and 0 <= v <= 0xFFFFFFFF for v in (high, low)) or high < 65536:
        raise ValueError
    return f"{high >> 16}.{high & 65535}.{low >> 16}.{low & 65535}"


def media(name, path):
    """Inspect fixed version resources, never execute media or initiate trust lookups."""
    import win32api

    leaf, product = _MEDIA[name]
    path = local.fixed_path(path, leaf)
    info = win32api.GetFileVersionInfo(path, "\\")
    translations = win32api.GetFileVersionInfo(path, r"\VarFileInfo\Translation")
    if not 1 <= len(translations) <= 8:
        raise ValueError
    for lang, page in translations:
        field = rf"\StringFileInfo\{lang:04x}{page:04x}\ProductName"
        if win32api.GetFileVersionInfo(path, field) != product:
            raise ValueError
    return {
        "product": product,
        "product_version": _version(info, "ProductVersion"),
        "file_version": _version(info, "FileVersion"),
        "signature_checked": False,
    }
