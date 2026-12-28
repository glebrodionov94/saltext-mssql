"""Exercise the local account guard with PowerShell doubles, never a real provider."""

import os
from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_rs_identity_mod as api
from saltext.mssql.utils import _rs_web_provider as local

_USER = r"LAB\Reader"
_FIXTURE = r"""
function Get-CimClass($Namespace, $ClassName) {
    if ($Namespace -notlike '*\RS_SSRS\v15\Admin' -or
        $ClassName -ne 'MSReportServer_ConfigurationSetting') {throw 'sentinel'}
    [pscustomobject]@{CimClassMethods=@([pscustomobject]@{Name='RemoveUnattendedExecutionAccount'})}
}
function Get-CimInstance($Namespace, $ClassName, $Property) {
    if ($ClassName -eq '__NAMESPACE') { return @{Name='v15'} }
    if (($Property -join ',') -ne
        'InstanceName,IsSharePointIntegrated,InstallationID,IsInitialized,UnattendedExecutionAccount') {
        throw 'sentinel'
    }
    [pscustomobject]@{
        InstanceName='SSRS'; IsSharePointIntegrated=$false; IsInitialized=$true
        InstallationID='a0e4866e-3157-4922-80a3-f16abf23aa97'
        UnattendedExecutionAccount=$(if (!(Test-Path $marker)) {'LAB\Reader'} else {''})
    }
}
function Invoke-CimMethod($InputObject, $MethodName) {
    if ($InputObject.InstanceName -ne 'SSRS' -or $MethodName -cne 'RemoveUnattendedExecutionAccount') {
        throw 'sentinel'
    }
    Add-Content -LiteralPath $marker -Value 'write'
    [pscustomobject]@{HRESULT=[int]0}
}
"""


@pytest.fixture
def provider(monkeypatch, tmp_path):
    if os.name != "nt":
        pytest.skip("Windows PowerShell fixture")
    marker = tmp_path / "attempts"
    path = str(marker).replace("'", "''")
    header = local._HEADER

    def install(script=_FIXTURE):
        monkeypatch.setattr(local, "_HEADER", f"$marker = '{path}'\n" + script + header)
        return marker

    return install


def test_guarded_lifecycle(provider):
    marker = provider()
    remove = api.remove_unattended_account
    with patch("subprocess.run") as command:
        for opts in ({}, {"allow_remove": 1}, {"confirm": "True"}, {"test": 0}):
            args = dict(allow_remove=True, confirm=True) if opts else dict(allow_remove=True)
            args.update(opts)
            assert remove("SSRS", _USER, **args)["result"] is False
        command.assert_not_called()
    args = dict(name="SSRS", expected_account=_USER.lower(), allow_remove=True)
    preview = remove(**args, test=True)
    assert preview["status"] == "planned" and not marker.exists()
    applied = remove(**args, confirm=True)
    assert applied["result"] is True and applied["changes"] == preview["plan"]
    assert applied["changes"] == {"unattended_account": {"old": _USER, "new": ""}}
    repeat = remove(**args, confirm=True)
    assert repeat["result"] is True and repeat["changes"] == {}
    assert marker.read_text().splitlines() == ["write"]


@pytest.mark.parametrize(
    "fault, replacement",
    [
        ("IsInitialized=$true", "IsInitialized=$false"),
        ("IsSharePointIntegrated=$false", "IsSharePointIntegrated=$true"),
        ("Name='RemoveUnattendedExecutionAccount'", "Name='Other'"),
        ("'LAB\\Reader'", "$null"),
        ("'LAB\\Reader'", "'LAB\\Other'"),
        ("'LAB\\Reader'", "$(if ($request.account) {'LAB\\Other'} else {'LAB\\Reader'})"),
        ("return @{Name='v15'}", "return @{Name='v15'},@{Name='v16'}"),
    ],
)
def test_refuses_unsafe_provider_before_write(provider, fault, replacement):
    marker = provider(_FIXTURE.replace(fault, replacement))
    outcome = api.remove_unattended_account("SSRS", _USER, allow_remove=True, confirm=True)
    assert outcome["result"] is False and not outcome["changes"]
    assert not marker.exists() and "sentinel" not in str(outcome)


@pytest.mark.parametrize(
    "fault, replacement, observed",
    [
        ("HRESULT=[int]0", "HRESULT=-1", "absent"),
        ("HRESULT=[int]0", "HRESULT=$null", "absent"),
        ("HRESULT=[int]0", "HRESULT='0'", "absent"),
        ("HRESULT=[int]0", "HRESULT=0;ReturnValue=1", "absent"),
        ("[pscustomobject]@{HRESULT=[int]0}", "throw 'sentinel'", "absent"),
        ("else {''}", "else {'LAB\\Reader'}", "unchanged"),
        ("else {''}", "else {'LAB\\sentinel'}", "unexpected"),
        ("else {''}", "else {throw 'sentinel'}", "unknown"),
        ("else {''}", "else {$null}", "unknown"),
        (
            "return @{Name='v15'}",
            "if (Test-Path $marker) {return @{Name='v16'}}; return @{Name='v15'}",
            "unknown",
        ),
    ],
)
def test_partial_failure_is_not_replayed(provider, fault, replacement, observed):
    marker = provider(_FIXTURE.replace(fault, replacement))
    outcome = api.remove_unattended_account("SSRS", _USER, allow_remove=True, confirm=True)
    assert outcome["result"] is False and "sentinel" not in str(outcome)
    assert outcome["status"] == ("partial" if observed == "absent" else "uncertain")
    assert outcome["readback"] == observed
    assert bool(outcome["changes"]) == (observed == "absent")
    assert marker.read_text().splitlines() == ["write"]


def test_state_preview_apply_repeat_failure_and_exception(provider, monkeypatch):
    from saltext.mssql.states import win_mssql_rs_identity_mod as state

    marker = provider()
    function = "win_mssql_rs_identity.remove_unattended_account"
    functions = {function: api.remove_unattended_account}
    opts = {"test": True}
    monkeypatch.setattr(state, "__salt__", functions, raising=False)
    monkeypatch.setattr(state, "__opts__", opts, raising=False)
    assert state.__virtual__() == "win_mssql_rs_identity"
    absent = state.unattended_account_absent
    assert absent("SSRS", _USER)["result"] is False
    assert absent("SSRS", _USER, allow_remove=True)["result"] is None
    assert not marker.exists()
    opts["test"] = False
    assert absent("SSRS", _USER, allow_remove=True)["result"] is True
    assert absent("SSRS", _USER, allow_remove=True)["changes"] == {}
    assert marker.read_text().splitlines() == ["write"]
    marker.unlink()
    provider(_FIXTURE.replace("HRESULT=[int]0", "HRESULT=-1"))
    failed = absent("SSRS", _USER, allow_remove=True)
    assert failed["result"] is False and failed["changes"] and "absent" in failed["comment"]
    with patch.dict(functions, {function: _raise_error}):
        failed = absent("SSRS", _USER, allow_remove=True)
        assert failed["result"] is False and "sentinel" not in str(failed)


def _raise_error(**kwargs):
    raise RuntimeError("sentinel")


@pytest.mark.parametrize(
    "server, sender",
    [
        ("256.1.1.1", "reports@example.org"),
        ("127.1", "reports@example.org"),
        ("010.0.0.1", "reports@example.org"),
        ("2130706433", "reports@example.org"),
        ("0x7f000001", "reports@example.org"),
        ("mail", "reports@192.0.2.1"),
        ("mail", "reports@example.org\r\nBcc:sentinel"),
        ("user:sentinel@host", "reports@example.org"),
    ],
)
def test_ambiguous_smtp_targets_never_read_provider(server, sender):
    with patch.object(local, "read") as read:
        result = api.plan("SSRS", dict(smtp_server=server, sender_email_address=sender))
        assert result["result"] is False and "sentinel" not in str(result)
        read.assert_not_called()


def test_canonical_ipv4_smtp_target_is_metadata_only():
    with patch.object(local, "read") as read:
        read.return_value = {
            "WindowsServiceIdentityActual": None,
            "WindowsServiceIdentityConfigured": None,
            "UnattendedExecutionAccount": "",
            "SendUsingSMTPServer": True,
            "SMTPServer": "192.0.2.1",
            "SenderEmailAddress": "rs+reports@example.org",
        }
        result = api.plan(
            "SSRS", dict(smtp_server="192.0.2.1", sender_email_address="rs+reports@example.org")
        )
        assert result["result"] is True and not result["changes"]
        read.return_value["SMTPServer"] = "127.1"
        assert api.info()["result"] is False


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"version": "v15", "installation": ""},
        {"version": "v13", "installation": "a0e4866e-3157-4922-80a3-f16abf23aa97"},
        {
            "version": "v15",
            "installation": "a0e4866e-3157-4922-80a3-f16abf23aa97",
            "product": "PBIRS",
        },
    ],
)
def test_invalid_snapshot_cannot_redirect_apply(fields):
    with (
        patch.object(local, "read", return_value=dict(fields, account=_USER)),
        patch("subprocess.run") as command,
    ):
        result = api.remove_unattended_account("SSRS", _USER, allow_remove=True, confirm=True)
        assert result["result"] is False and not result["changes"]
        command.assert_not_called()


def test_pbirs_test_overrides_confirmation(provider):
    marker = provider(_FIXTURE.replace("SSRS", "PBIRS"))
    result = api.remove_unattended_account(
        "pbirs", _USER, allow_remove=True, confirm=True, test=True
    )
    assert result["status"] == "planned" and result["name"] == "PBIRS" and not marker.exists()
