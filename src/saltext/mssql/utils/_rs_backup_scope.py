"""Metadata-only backup scope; no key methods or access to media contents."""

import json
import re
from pathlib import PureWindowsPath

from saltext.mssql.utils import _rs_catalog_provider as provider
from saltext.mssql.utils import _rs_ops_provider
from saltext.mssql.utils import _rs_retirement

_REQUIRED = ("BackupEncryptionKey", "ListReportServersInDatabase", "RestoreEncryptionKey")
# Inspect the schema in the same process and namespace as the guarded membership read.
_SIGNATURE = r"""
$row.backup_signature = @(
    foreach ($method in $schema.CimClassMethods) {
        if ($method.Name -cne 'BackupEncryptionKey') { continue }
        foreach ($p in $method.Parameters) {
            $inFlag = $p.Qualifiers['In'].Value
            $outFlag = $p.Qualifiers['Out'].Value
            if (($null -ne $inFlag -and $inFlag -isnot [bool]) -or
                ($null -ne $outFlag -and $outFlag -isnot [bool])) { exit 1 }
            ,@($p.Name, $p.CimType.ToString(), [bool]$inFlag, [bool]$outFlag)
        }
    }
)
"""
_SCRIPT = _rs_retirement._SCRIPT.replace(
    "$row | ConvertTo-Json", _SIGNATURE + "$row | ConvertTo-Json"
)


def _backup_signature(parameters):
    expected = [
        ["Password", "String", True, False],
        ["KeyFile", "UInt8Array", False, True],
        ["Length", "SInt32", False, True],
        ["HRESULT", "SInt32", False, True],
        ["ExtendedErrors", "StringArray", False, True],
    ]
    if not isinstance(parameters, list) or len(parameters) != len(expected):
        return False
    return all(
        item in expected and type(item[2]) is bool and type(item[3]) is bool
        for item in parameters
    ) and all(item in parameters for item in expected)


def _path(raw):
    if not isinstance(raw, str) or len(raw) > 250 or not re.fullmatch(
        r"[A-Za-z]:\\(?:[A-Za-z0-9_][A-Za-z0-9_. -]*\\)+[A-Za-z0-9_][A-Za-z0-9_. -]*\.[sS][nN][kK]",
        raw,
    ):
        raise ValueError
    path = PureWindowsPath(raw)
    for part in path.parts[1:]:
        stem = part.partition(".")[0].rstrip().upper()
        if part.endswith((".", " ")) or re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9]", stem):
            raise ValueError
    return path


def _private_directory(directory):
    import win32security as security

    trusted = ("S-1-5-18", "S-1-5-32-544")  # Local System and built-in Administrators
    sd = security.GetNamedSecurityInfo(
        directory,
        security.SE_FILE_OBJECT,
        security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION,
    )
    control, _ = sd.GetSecurityDescriptorControl()
    if control & 0x1004 != 0x1004:  # SE_DACL_PRESENT and SE_DACL_PROTECTED
        raise ValueError
    if security.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()) not in trusted:
        raise ValueError
    acl = sd.GetSecurityDescriptorDacl()
    if acl is None:
        raise ValueError
    create = False
    for index in range(acl.GetAceCount()):
        (kind, flags), mask, sid = acl.GetAce(index)
        # Only explicit allow ACEs; no conditional, inherited or inherit-only entries.
        if kind != 0 or flags & ~3 or security.ConvertSidToStringSid(sid) not in trusted:
            raise ValueError
        if flags & 1 and mask & 2:  # OBJECT_INHERIT_ACE and FILE_ADD_FILE
            create = True
    if not create:
        raise ValueError


def _destination(path):
    import win32file

    directory = _rs_ops_provider.fixed_path(str(path.parent), path.parent.name)
    attributes = win32file.GetFileAttributes(directory)
    if attributes & 0x410 != 0x10:  # Directory and not a reparse point
        raise ValueError
    _private_directory(directory)
    try:
        win32file.GetFileAttributes(str(path))
    except Exception as exc:
        if getattr(exc, "winerror", None) != 2:  # ERROR_FILE_NOT_FOUND only
            raise
    else:
        raise ValueError


def _failure(reason):
    return dict(provider.failure(reason), read_only=True, proposed={}, destination_verified=False)


def assess(destination, installation_id, name, checks):
    """Return only fixed checks and counts, never paths, identifiers or raw diagnostics."""
    try:
        path = _path(destination)
    except ValueError:
        return _failure("Supply an exact local .snk destination below a dedicated directory")
    try:
        name = _rs_ops_provider.product(name)
        expected = _rs_retirement._guid(installation_id)
        payload = json.dumps({"name": name, "id": expected}).encode("ascii")
        row = provider._run(_SCRIPT, payload)
        state = provider._project(row, name)
        methods = [method.casefold() for method in row["methods"]]
        if (
            not state["initialized"]
            or state["logon_type"] != 2
            or _rs_retirement._guid(row["identity"]) != expected
            or len(set(methods)) != len(methods)
        ):
            raise ValueError
        count, _ = _rs_retirement._membership(row, expected, name)
    except Exception:
        return _failure("Cannot verify the local provider, installation and catalog membership")
    blockers = []
    if count != 1:
        blockers.append("Scale-out unsupported; require exactly one local registration")
    if not _backup_signature(row.get("backup_signature")):
        blockers.append("Missing or unsupported backup signature")
    report = {
        "changes": {},
        "member_count": count,
        "destination_verified": False,
        "advertised_methods": sorted(set(row["methods"]).intersection(_REQUIRED)),
    }
    provider.review(report, "backup", _REQUIRED, checks, blockers=blockers)
    if not report["result"]:
        return report
    try:
        _destination(path)
    except Exception:
        return _failure("Require a fixed local private directory and confirmed absent destination")
    report["destination_verified"] = True
    return report
