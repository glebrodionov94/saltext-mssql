"""No live CIM calls, key operations or backup files."""

import inspect
import sys
from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_rs_keys_mod as api
from saltext.mssql.utils import _rs_catalog_provider as provider

LOCAL = "10101010-aaaa-bbbb-cccc-111111111111"
OTHER = "20202020-aaaa-bbbb-cccc-222222222222"
KEY = "remove_key"
DATA = "remove_encrypted_information"


@pytest.fixture
def probe():
    row = {
        "name": "SSRS",
        "native": True,
        "provider": 15,
        "initialized": True,
        "installation": True,
        "identity": LOCAL.upper(),
        "database": "ReportServer",
        "machine": "PRIVATE",
        "server": "PRIVATE",
        "logon_type": 2,
        "query_timeout": 30,
        "logon_timeout": 15,
        "methods": [
            "DeleteEncryptionKey",
            "ListReportServersInDatabase",
            "DeleteEncryptedInformation",
            "PRIVATE",
        ],
        "members": {
            "Length": 1,
            "MachineNames": ["private"],
            "InstanceNames": ["ssrs"],
            "InstallationIDs": [LOCAL],
            "IsInitialized": [True],
        },
    }
    with patch.object(provider, "_run", return_value=row) as run:
        yield run


def test_last_registration_and_backups_block_retirement(probe):
    report = api.assess_retirement(KEY, installation_id=LOCAL, name="ssrs")
    assert report["action"] == KEY and report["scope"] == "local_registration"
    assert report["result"] is False and report["read_only"] is True
    assert report["changes"] == report["proposed"] == {}
    assert report["identity_verified"] is True and report["member_count"] == 1
    assert report["missing_methods"] == []
    reasons = str(report["blockers"]).lower()
    assert "last" in reasons and "key backup" in reasons and "catalog backup" in reasons
    assert "PRIVATE" not in str(report) and LOCAL not in str(report).lower()
    probe.assert_called_once()
    script, payload = probe.call_args.args
    assert script.count("Invoke-CimMethod") == 1
    assert "-MethodName ListReportServersInDatabase" in script
    assert "Delete" not in script and "EncryptionKey" not in script
    assert LOCAL not in script and b"SSRS" in payload


@pytest.mark.parametrize("peer_initialized", [True, False])
@pytest.mark.parametrize("action", [KEY, DATA])
def test_scale_out_is_not_proof_of_recoverability(probe, peer_initialized, action):
    row = probe.return_value
    row.update(name="PBIRS")
    row["members"].update(
        Length=2,
        InstallationIDs=[OTHER, LOCAL.upper()],
        MachineNames=["PEER", "PRIVATE"],
        InstanceNames=["PBIRS", "PBIRS"],
        IsInitialized=[peer_initialized, True],
    )
    report = api.assess_retirement(action, LOCAL, name="PBIRS")
    assert report["identity_verified"] is True and report["member_count"] == 2
    assert report["result"] is False and not report["changes"] and not report["proposed"]
    assert report["initialized_count"] == (2 if peer_initialized else 1)
    reasons = str(report["blockers"]).lower()
    assert "scale-out" in reasons and "backup" in reasons
    assert all(value not in str(report).lower() for value in ("peer", "private", LOCAL, OTHER))
    if action == KEY:
        assert ("last" in reasons) == (not peer_initialized)
        assert "remaining" in str(report["manual_checks"])
        assert "DeleteEncryptedInformation" not in str(report)
    else:
        assert report["scope"] == "entire_catalog" and "subscription" in reasons
        assert "reinitialize" in str(report["manual_checks"]).lower()
        assert "DeleteEncryptionKey" not in str(report)


def test_catalog_wide_loss_is_not_registration_removal(probe):
    probe.return_value["methods"].remove("DeleteEncryptedInformation")
    report = api.assess_retirement(DATA, LOCAL)
    assert report["action"] == DATA and report["result"] is False
    assert report["missing_methods"] == ["DeleteEncryptedInformation"]
    assert "data loss" in str(report["blockers"]).lower()
    assert "DeleteEncryptionKey" not in str(report)
    assert api.assess_retirement(DATA, LOCAL) == report and probe.call_count == 2


@pytest.mark.parametrize(
    "change",
    [
        {"Length": True},
        {"Length": 2},
        {"InstallationIDs": [OTHER]},
        {"MachineNames": ["OTHER"]},
        {"InstanceNames": ["PBIRS"]},
        {"IsInitialized": [False]},
        {"IsInitialized": [1]},
        {"MachineNames": "X"},
        {"InstallationIDs": []},
        {"InstanceNames": None},
    ],
)
def test_no_partial_or_inconsistent_inventory(probe, change):
    probe.return_value["members"].update(change)
    report = api.assess_retirement(KEY, LOCAL)
    assert report["identity_verified"] is False and report["result"] is False
    assert "member_count" not in report


@pytest.mark.parametrize(
    "change",
    [
        {"InstallationIDs": [LOCAL, LOCAL.upper()]},
        {"InstallationIDs": [LOCAL, "PRIVATE"]},
        {"MachineNames": ["PRIVATE", "private"]},
        {"MachineNames": ["PRIVATE", " "]},
        {"InstanceNames": ["SSRS", None]},
        {"IsInitialized": [True, 1]},
    ],
)
def test_reject_ambiguous_or_malformed_other_node(probe, change):
    members = probe.return_value["members"]
    members.update(
        Length=2,
        InstallationIDs=[LOCAL, OTHER],
        MachineNames=["PRIVATE", "OTHER"],
        InstanceNames=["SSRS", "SSRS"],
        IsInitialized=[True, True],
    )
    members.update(change)
    assert api.assess_retirement(DATA, LOCAL)["identity_verified"] is False


@pytest.mark.parametrize(
    "change",
    [
        {"server": "REMOTE"},
        {"identity": OTHER},
        {"identity": "PRIVATE"},
        {"initialized": False},
        {"logon_type": 0},
        {"native": False},
        {"provider": 13},
        {"methods": ["DeleteEncryptionKey"]},
        {"identity": None},
        {"installation": False},
    ],
)
def test_refuse_unverified_local_binding(probe, change):
    probe.return_value.update(change)
    report = api.assess_retirement(KEY, LOCAL)
    assert report["identity_verified"] is False and report["changes"] == {}
    assert "PRIVATE" not in str(report)


def test_sanitized_errors(probe, caplog):
    probe.side_effect = PermissionError("PRIVATE")
    report = api.assess_retirement(DATA, LOCAL)
    assert report["result"] is False and report["read_only"] is True
    assert "PRIVATE" not in str(report) + caplog.text


@pytest.mark.parametrize(
    "action,identity,name",
    [
        ("backup", LOCAL, "SSRS"),
        ([], LOCAL, "SSRS"),
        ("PRIVATE", LOCAL, "SSRS"),
        (DATA, LOCAL, "REMOTE"),
        (KEY, LOCAL, None),
        (KEY, LOCAL + "\n", "SSRS"),
        (KEY, None, "SSRS"),
        (KEY, "PRIVATE", "SSRS"),
        (KEY, True, "SSRS"),
        (DATA, "00000000-0000-0000-0000-000000000000", "SSRS"),
    ],
)
def test_no_probe_for_invalid_requests(probe, action, identity, name):
    report = api.assess_retirement(action, identity, name)
    assert report["result"] is False and "PRIVATE" not in str(report)
    probe.assert_not_called()


def test_no_apply_or_secret_parameters():
    assert list(inspect.signature(api.assess_retirement).parameters) == [
        "action",
        "installation_id",
        "name",
    ]
    assert "win_mssql_rs_keys.assess_retirement" in api.assess_retirement.__doc__


# Shadow every CIM command; never touch a real instance, including on an SSRS host.
_DOUBLES = r"""
function Get-CimClass($Namespace, $ClassName) {
    if ($Namespace -ne 'root\Microsoft\SQLServer\ReportServer\RS_SSRS\v15\Admin') { exit 2 }
    [pscustomobject]@{CimClassMethods=@(
        [pscustomobject]@{Name='ListReportServersInDatabase'},
        [pscustomobject]@{Name='DeleteEncryptionKey'}
    )}
}
function Get-CimInstance($Namespace, $ClassName, $Property) {
    if ($ClassName -eq '__NAMESPACE') { return [pscustomobject]@{Name='v15'} }
    if ($ClassName -ne 'MSReportServer_ConfigurationSetting' -or $Property.Count -ne 9) { exit 3 }
    [pscustomobject]@{
        InstanceName='SSRS'; InstallationID=$request.id; IsSharePointIntegrated=$false
        IsInitialized=$true; DatabaseServerName=[Environment]::MachineName + '\LAB'
        DatabaseName='ReportServer'; DatabaseLogonType=2
        DatabaseLogonTimeout=15; DatabaseQueryTimeout=120
    }
}
function Invoke-CimMethod($InputObject, $MethodName) {
    if ($MethodName -cne 'ListReportServersInDatabase' -or $InputObject.InstanceName -ne 'SSRS') {
        exit 4
    }
    [pscustomobject]@{
        HRESULT=0; ReturnValue=[uint32]0; ExtendedErrors=@(); Length=1
        MachineNames=@([Environment]::MachineName); InstanceNames=@('SSRS')
        InstallationIDs=@($request.id); IsInitialized=@($true); Other='PRIVATE'
    }
}
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell CIM doubles")
@pytest.mark.parametrize(
    "before,after,verified",
    [
        ("", "", True),
        ("HRESULT=0", "HRESULT=-1", False),
        ("HRESULT=0", "HRESULT=$false", False),
        ("ReturnValue=[uint32]0", "ReturnValue=1", False),
        ("ExtendedErrors=@()", "ExtendedErrors=@('PRIVATE')", False),
        ("Length=1", "Length=2", False),
        ("Length=1", "", False),
        ("ExtendedErrors=@()", "", False),
    ],
)
def test_only_documented_read_method_and_clean_status(monkeypatch, before, after, verified):
    from saltext.mssql.utils import _rs_retirement

    doubles = _DOUBLES.replace(before, after)
    monkeypatch.setattr(_rs_retirement, "_SCRIPT", doubles + _rs_retirement._SCRIPT)
    report = api.assess_retirement(KEY, LOCAL)
    assert report["identity_verified"] is verified
    assert report["result"] is False and "PRIVATE" not in str(report)
    if verified:
        assert report["missing_methods"] == []


@pytest.mark.parametrize(
    "action,installation_id,name,hint",
    [
        ("PRIVATE", LOCAL, "SSRS", "remove_key"),
        (KEY, "PRIVATE", "SSRS", "GUID"),
        (DATA, LOCAL, "PRIVATE", "PBIRS"),
    ],
)
def test_corrective_hint_without_echoing_input(probe, action, installation_id, name, hint):
    report = api.assess_retirement(action, installation_id, name)
    assert hint in report["error"] and "PRIVATE" not in str(report)
    probe.assert_not_called()
