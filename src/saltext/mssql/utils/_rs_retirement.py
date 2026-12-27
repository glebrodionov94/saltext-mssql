"""Read-only retirement assessment for one independently identified local installation."""

import json
import re

from saltext.mssql.utils import _rs_catalog_provider as provider

_LIST = "ListReportServersInDatabase"
_SCRIPT = (
    provider._HEADER
    + r"""
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$name = $request.name
"""
    + provider._DISCOVER
    + r"""
if (!$row.native -or $row.provider -lt 14 -or $row.initialized -isnot [bool] -or
    !$row.initialized -or $row.logon_type -ne 2 -or $row.identity -ine $request.id -or
    $row.server -notmatch ('^' + [regex]::Escape($row.machine) + '(\\[A-Za-z_][A-Za-z0-9_$]{0,15})?\z') -or
    $row.database -notmatch '^[A-Za-z_][A-Za-z0-9_]{0,99}\z' -or
    $row.database -in @('master','msdb','model','tempdb','resource','distribution') -or
    'ListReportServersInDatabase' -cnotin $row.methods) { exit 1 }
$r = Invoke-CimMethod -InputObject $c -MethodName ListReportServersInDatabase
if (@($r).Count -ne 1 -or !$r.PSObject.Properties['ExtendedErrors'] -or
    $r.Length -isnot [int] -or $r.HRESULT -isnot [int] -or $r.HRESULT -ne 0 -or
    ($null -ne $r.ExtendedErrors -and $r.ExtendedErrors.Count -ne 0)) { exit 1 }
if ($null -ne $r.ReturnValue -and (($r.ReturnValue -isnot [int] -and
    $r.ReturnValue -isnot [uint32]) -or $r.ReturnValue -ne 0)) { exit 1 }
$row.members = @{
    Length=$r.Length; MachineNames=$r.MachineNames; InstanceNames=$r.InstanceNames
    InstallationIDs=$r.InstallationIDs; IsInitialized=$r.IsInitialized
}
$row | ConvertTo-Json -Depth 4 -Compress
"""
)


def _guid(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value)
        or not value.strip("0-")
    ):
        raise ValueError
    return value.lower()


def _membership(row, expected, name):
    members = row["members"]
    count = members["Length"]
    if type(count) is not int or count < 1:
        raise ValueError
    for field in ("InstallationIDs", "MachineNames", "InstanceNames", "IsInitialized"):
        if not isinstance(members[field], list) or len(members[field]) != count:
            raise ValueError
    ids = [_guid(value) for value in members["InstallationIDs"]]
    nodes = []
    for machine, instance in zip(members["MachineNames"], members["InstanceNames"]):
        if not all(
            isinstance(value, str) and value and value.strip() == value and value.isprintable()
            for value in (machine, instance)
        ):
            raise ValueError
        nodes.append((machine.casefold(), instance.casefold()))
    if len(set(ids)) != count or len(set(nodes)) != count:
        raise ValueError
    index = ids.index(expected)
    if nodes[index] != (row["machine"].casefold(), name.casefold()):
        raise ValueError
    initialized = members["IsInitialized"]
    if not all(type(item) is bool for item in initialized) or not initialized[index]:
        raise ValueError
    return count, sum(initialized)


def _failure(reason):
    return dict(provider.failure(reason), read_only=True, identity_verified=False, proposed={})


def assess(action, installation_id, name):
    """Report fixed, non-authorizing blockers without returning provider values."""
    if action not in ("remove_key", "remove_encrypted_information"):
        return _failure("Select remove_key or remove_encrypted_information")
    if not isinstance(name, str) or not name.isascii() or name.upper() not in ("SSRS", "PBIRS"):
        return _failure("Select SSRS or PBIRS")
    name = name.upper()
    try:
        expected = _guid(installation_id)
    except ValueError:
        return _failure("Supply the independently verified local installation GUID")
    try:
        payload = json.dumps({"name": name, "id": expected}).encode("ascii")
        row = provider._run(_SCRIPT, payload)
        state = provider._project(row, name)
        if (
            not state["initialized"]
            or state["logon_type"] != 2
            or _guid(row["identity"]) != expected
            or _LIST not in row["methods"]
        ):
            raise ValueError
        count, initialized = _membership(row, expected, name)
    except Exception:
        return _failure("Cannot verify local installation and membership; check CIM and rights")

    blockers = ["No verified key backup or catalog backup and recovery rehearsal"]
    if count > 1:
        blockers.append("Scale-out membership and access require independent verification")
    if action == "remove_key":
        scope = "local_registration"
        required = [_LIST, "DeleteEncryptionKey"]
        checks = [
            "Require approval for this exact registration and a tested rollback",
            "Prove remaining installations retain access to protected data",
        ]
        if initialized == 1:
            blockers.append("Last initialized registration; no remaining access confirmed")
    else:
        scope = "entire_catalog"
        required = [_LIST, "DeleteEncryptedInformation"]
        blockers.append("Data loss: protected data source and subscription settings and all keys")
        checks = [
            "Require separate approval for catalog-wide loss; never use as a recovery fallback",
            "Reinitialize every node, re-enter protected settings and test subscriptions",
        ]
    report = {
        "scope": scope,
        "member_count": count,
        "initialized_count": initialized,
        "identity_verified": True,
        "changes": {},
        "advertised_methods": sorted(set(row["methods"]).intersection(required)),
    }
    return provider.review(report, action, required, checks, blockers=blockers)
