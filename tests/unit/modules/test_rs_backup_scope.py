"""Synthetic provider and filesystem metadata only; no backup media or credentials."""

import inspect
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_rs_keys_mod as api
from saltext.mssql.utils import _rs_catalog_provider as provider

LOCAL = "10101010-aaaa-bbbb-cccc-111111111111"
PATH = r"C:\PRIVATE\new.snk"
SYSTEM = "S-1-5-18"
ADMIN = "S-1-5-32-544"


@pytest.fixture
def probe(monkeypatch):
    row = {
        "name": "SSRS", "provider": 15, "native": True, "initialized": True,
        "installation": True, "identity": LOCAL, "machine": "PRIVATE", "server": "PRIVATE",
        "database": "ReportServer", "logon_type": 2, "logon_timeout": 15, "query_timeout": 30,
        "methods": ["ListReportServersInDatabase", "BackupEncryptionKey", "RestoreEncryptionKey"],
        "members": {
            "Length": 1, "InstallationIDs": [LOCAL], "MachineNames": ["private"],
            "InstanceNames": ["ssrs"], "IsInitialized": [True],
        },
        "backup_signature": [
            ["Password", "String", True, False], ["KeyFile", "UInt8Array", False, True],
            ["Length", "SInt32", False, True], ["HRESULT", "SInt32", False, True],
            ["ExtendedErrors", "StringArray", False, True],
        ],
    }
    run = Mock(return_value=row)
    monkeypatch.setattr(provider, "_run", run)
    files = Mock(DRIVE_FIXED=3)
    files.GetDriveType.return_value = 3
    files.QueryDosDevice.return_value = r"\Device\HarddiskVolume3"
    absent = OSError("PRIVATE")
    absent.winerror = 2
    files.GetFileAttributes.side_effect = lambda path: 16 if path != PATH else _raise(absent)
    security = Mock(SE_FILE_OBJECT=1, OWNER_SECURITY_INFORMATION=1, DACL_SECURITY_INFORMATION=4)
    security.ConvertSidToStringSid.side_effect = str
    sd = security.GetNamedSecurityInfo.return_value
    sd.GetSecurityDescriptorOwner.return_value = ADMIN
    sd.GetSecurityDescriptorControl.return_value = (0x1004, 1)
    acl = sd.GetSecurityDescriptorDacl.return_value
    acl.GetAceCount.return_value = 1
    acl.GetAce.return_value = ((0, 3), 0x1F01FF, SYSTEM)
    monkeypatch.setitem(sys.modules, "win32file", files)
    monkeypatch.setitem(sys.modules, "win32security", security)
    return SimpleNamespace(row=row, run=run, files=files, security=security, sd=sd, acl=acl)


def _raise(exc):
    raise exc


def test_exact_backup_scope(probe):
    assert list(inspect.signature(api.assess_backup).parameters) == [
        "destination", "installation_id", "name"
    ]
    report = api.assess_backup(PATH, LOCAL, name="ssrs")
    assert report["result"] is True and report["read_only"] is True
    assert report["changes"] == report["proposed"] == {}
    assert report["member_count"] == 1 and report["destination_verified"] is True
    assert "PRIVATE" not in str(report) and LOCAL not in str(report)
    script, payload = probe.run.call_args.args
    assert json.loads(payload) == {"id": LOCAL, "name": "SSRS"}
    assert script.count("Invoke-CimMethod") == 1
    assert "-MethodName ListReportServersInDatabase" in script
    assert "CimClassMethods" in script and "BackupEncryptionKey" in script
    assert probe.files.GetFileAttributes.call_args.args == (PATH,)
    assert probe.security.GetNamedSecurityInfo.call_args.args == (r"C:\PRIVATE", 1, 5)


@pytest.mark.parametrize("path", [
    None, 1, [], "", "new.snk", r"C:new.snk", r"C:\new.snk", "C:/PRIVATE/new.snk",
    r"\\host\share\new.snk", r"\\?\C:\PRIVATE\new.snk", r"C:\PRIVATE\..\new.snk",
    r"C:\PRIVATE\.\new.snk", r"C:\PRIVATE\\new.snk", r"C:\PRIVATE.\new.snk",
    r"C:\PRIVATE \new.snk", r"C:\PRIVATE:ads\new.snk", PATH + ":ads.snk",
    PATH + "::$DATA", PATH + " ", PATH + "\n", PATH + ".", PATH + "\\",
    r"C:\PRIVATE\CON.snk", r"C:\PRIVATE\NUL .snk", r"C:\PRIVATE\*.snk",
    r"C:\PRIVATE\LPT1.snk", r"C:\PRIVATE\.snk", r"C:\PRIVATE\a.bak",
    r"C:\PRIVATE\%VAR%.snk", PATH[:-7] + "x" * 245 + ".snk",
])
def test_invalid_destination_before_any_probe(probe, path):
    report = api.assess_backup(path, LOCAL)
    assert report["result"] is False and "destination" in report["error"]
    assert "PRIVATE" not in str(report)
    probe.run.assert_not_called()
    assert not probe.files.mock_calls


@pytest.mark.parametrize("kind", ["network", "subst", "reparse", "file_parent", "exists", "denied"])
def test_require_fixed_directory_and_positive_absence(probe, kind):
    if kind == "network":
        probe.files.GetDriveType.return_value = 4
    elif kind == "subst":
        probe.files.QueryDosDevice.return_value = r"\??\C:\PRIVATE"
    elif kind == "denied":
        probe.files.GetFileAttributes.side_effect = lambda p: 16 if p != PATH else _raise(
            PermissionError("PRIVATE")
        )
    else:
        attributes = probe.files.GetFileAttributes.side_effect
        if kind == "exists":
            probe.files.GetFileAttributes.side_effect = lambda p: 32 if p == PATH else attributes(p)
        else:
            attrs = 0x410 if kind == "reparse" else 32
            probe.files.GetFileAttributes.side_effect = (
                lambda p: attrs if p != PATH else attributes(p)
            )
    report = api.assess_backup(PATH, LOCAL)
    assert report["result"] is False and not report["destination_verified"]
    assert report["changes"] == {} and "PRIVATE" not in str(report)


@pytest.mark.parametrize("kind", [
    "missing", "empty", "unprotected", "owner", "everyone", "inherited", "deny", "object",
    "no_file_inheritance", "read_only", "inherit_only", "unreadable",
])
def test_private_owner_and_protected_dacl(probe, kind, caplog):
    if kind == "missing":
        probe.sd.GetSecurityDescriptorDacl.return_value = None
    elif kind == "empty":
        probe.acl.GetAceCount.return_value = 0
    elif kind == "unprotected":
        probe.sd.GetSecurityDescriptorControl.return_value = (4, 1)
    elif kind == "owner":
        probe.sd.GetSecurityDescriptorOwner.return_value = "S-1-1-0"
    elif kind == "unreadable":
        probe.security.GetNamedSecurityInfo.side_effect = PermissionError("PRIVATE")
    elif kind == "everyone":
        probe.acl.GetAceCount.return_value = 2
        probe.acl.GetAce.side_effect = [((0, 3), 0x1F01FF, SYSTEM), ((0, 1), 1, "S-1-1-0")]
    else:
        ace = {
            "inherited": ((0, 19), 2, SYSTEM), "deny": ((1, 3), 2, SYSTEM),
            "object": ((5, 3), 2, SYSTEM), "no_file_inheritance": ((0, 2), 2, ADMIN),
            "read_only": ((0, 3), 1, ADMIN), "inherit_only": ((0, 9), 2, ADMIN),
        }
        probe.acl.GetAce.return_value = ace[kind]
    report = api.assess_backup(PATH, LOCAL)
    assert report["result"] is False and "private" in report["error"]
    assert "PRIVATE" not in str(report) + caplog.text
    assert all(call.args != (PATH,) for call in probe.files.GetFileAttributes.call_args_list)


@pytest.mark.parametrize("peer", [False, True])
def test_any_other_registration_blocks_backup(probe, peer):
    probe.row["members"].update(
        Length=2, InstallationIDs=[LOCAL, "20202020-aaaa-bbbb-cccc-222222222222"],
        MachineNames=["private", "Peer"], InstanceNames=["SSRS", "SSRS"],
        IsInitialized=[True, peer],
    )
    report = api.assess_backup(PATH, LOCAL)
    assert report["result"] is False and "scale-out" in str(report["blockers"]).lower()
    assert report["member_count"] == 2 and "Peer" not in str(report)
    assert not probe.files.mock_calls


@pytest.mark.parametrize("field,value", [
    ("identity", "20202020-aaaa-bbbb-cccc-222222222222"), ("initialized", False),
    ("provider", 13), ("native", False), ("logon_type", 1), ("members", {}), ("server", "OTHER"),
])
def test_require_exact_installation_and_local_binding(probe, field, value):
    probe.row[field] = value
    report = api.assess_backup(PATH, LOCAL)
    assert report["result"] is False and not report["destination_verified"]
    assert "PRIVATE" not in str(report)
    assert not probe.files.mock_calls


@pytest.mark.parametrize("method", [
    "BackupEncryptionKey", "ListReportServersInDatabase", "RestoreEncryptionKey",
])
def test_require_advertised_interfaces(probe, method):
    probe.row["methods"].remove(method)
    report = api.assess_backup(PATH, LOCAL)
    assert report["result"] is False and report["missing_methods"] == [method]
    assert not probe.files.mock_calls


@pytest.mark.parametrize("bad", [
    None, [], ["Length", "UInt32", False, True], ["Length", "SInt32", True, True],
    ["Length", "SInt32", 0, 1], ["KeyFile", "UInt8Array", False, True],
])
def test_reject_ambiguous_backup_contract(probe, bad):
    probe.row["backup_signature"][2] = bad
    report = api.assess_backup(PATH, LOCAL)
    assert report["result"] is False and "signature" in str(report["blockers"])
    assert not probe.files.mock_calls


def test_sanitize_provider_failure_and_reject_invalid_selectors(probe, caplog):
    for args in [(PATH, "PRIVATE"), (PATH, LOCAL, "REMOTE")]:
        assert api.assess_backup(*args)["result"] is False
    probe.run.assert_not_called()
    probe.run.side_effect = PermissionError("PRIVATE")
    report = api.assess_backup(PATH, LOCAL)
    assert report["result"] is False and "PRIVATE" not in str(report) + caplog.text
    assert not probe.files.mock_calls


@pytest.mark.parametrize(
    "variant", ["ok", "missing", "duplicate", "wrong_type", "wrong_direction", "non_bool"]
)
@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell CIM doubles")
def test_backup_schema_with_shadowed_cim(monkeypatch, variant):
    from saltext.mssql.utils import _rs_backup_scope as scope
    from tests.unit.modules.test_rs_retirement import _DOUBLES

    methods = r"""
        [pscustomobject]@{Name='RestoreEncryptionKey'},
        [pscustomobject]@{Name='BackupEncryptionKey';Parameters=@(
            [pscustomobject]@{Name='Password';CimType='String';Qualifiers=$inputFlags},
            [pscustomobject]@{Name='KeyFile';CimType='UInt8Array';Qualifiers=$outFlags},
            [pscustomobject]@{Name='Length';CimType='SInt32';Qualifiers=$outFlags},
            [pscustomobject]@{Name='HRESULT';CimType='SInt32';Qualifiers=$outFlags},
            [pscustomobject]@{Name='ExtendedErrors';CimType='StringArray';Qualifiers=$outFlags}
        )}
    """
    flags = "$inputFlags=@{In=@{Value=$true}}; $outFlags=@{Out=@{Value=$true}}\n"
    if variant == "non_bool":
        flags = flags.replace("Value=$true", "Value=1")
    if variant == "missing":
        methods = "[pscustomobject]@{Name='RestoreEncryptionKey'}"
    if variant == "duplicate":
        methods += ",[pscustomobject]@{Name='BackupEncryptionKey'}"
    if variant == "wrong_type":
        methods = methods.replace("UInt8Array", "String")
    if variant == "wrong_direction":
        methods = methods.replace("$inputFlags", "$outFlags")
    doubles = flags + _DOUBLES.replace("[pscustomobject]@{Name='DeleteEncryptionKey'}", methods)
    monkeypatch.setattr(scope, "_SCRIPT", doubles + scope._SCRIPT)
    destination = Mock()
    monkeypatch.setattr(scope, "_destination", destination)
    report = api.assess_backup(PATH, LOCAL)
    assert report["result"] is (variant == "ok"), report
    assert destination.call_count == int(variant == "ok")
    assert "PRIVATE" not in str(report)


def test_changed_parent_reparse_point_before_acl(probe):
    attributes = probe.files.GetFileAttributes.side_effect
    sequence = iter([16, 0x410])
    probe.files.GetFileAttributes.side_effect = (
        lambda p: attributes(p) if p == PATH else next(sequence)
    )
    report = api.assess_backup(PATH, LOCAL)
    assert report["result"] is False
    probe.security.GetNamedSecurityInfo.assert_not_called()


def test_pbirs_single_registration(probe):
    probe.row["name"] = "PBIRS"
    probe.row["members"]["InstanceNames"] = ["pbirs"]
    probe.row["backup_signature"].reverse()
    report = api.assess_backup(PATH, LOCAL, name="pbirs")
    assert report["result"] is True
    assert json.loads(probe.run.call_args.args[1])["name"] == "PBIRS"
