"""Projection, comparison and refusal contracts: never use real identities."""

import os
from unittest.mock import patch

import pytest

_SERVICE = r"NT SERVICE\SQLServerReportingServices"
_USER = r"LAB\Reader"


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell fixture")
@pytest.mark.parametrize("fault", ["", "ambiguous", "missing", "old"])
def test_local_identity_projection(monkeypatch, fault):
    from saltext.mssql.modules import win_mssql_rs_identity_mod as api
    from saltext.mssql.utils import _rs_web_provider

    fixture = r"""
function Get-CimInstance($Namespace, $ClassName, $Property) {
    if ($ClassName -eq '__NAMESPACE' -and $Namespace -eq 'root\Microsoft\SQLServer\ReportServer\RS_SSRS') {
        return @{Name='v15'}
    }
    if ($Namespace -notlike '*\RS_SSRS\v15\Admin' -or
        $ClassName -ne 'MSReportServer_ConfigurationSetting' -or
        ($Property -join ',') -ne ('InstanceName,IsSharePointIntegrated,WindowsServiceIdentityActual,' +
            'WindowsServiceIdentityConfigured,UnattendedExecutionAccount,SendUsingSMTPServer,' +
            'SMTPServer,SenderEmailAddress')) {throw 'unexpected request'}
    return [pscustomobject]@{
        InstanceName='SSRS'; IsSharePointIntegrated=$false
        WindowsServiceIdentityActual='NT SERVICE\SQLServerReportingServices'
        WindowsServiceIdentityConfigured='LAB\Old'; UnattendedExecutionAccount='LAB\Reader'
        SendUsingSMTPServer=$true; SMTPServer='mail.example.org'; SenderEmailAddress='rs@example.org'
        Other='sentinel'
    }
}
function Invoke-CimMethod { throw 'unexpected method' }
"""
    faults = {
        "ambiguous": ("return @{Name='v15'}", "return @{Name='v15'},@{Name='v16'}"),
        "missing": ("SenderEmailAddress=", "Unexpected="),
        "old": ("v15", "v13"),
    }
    if fault:
        fixture = fixture.replace(*faults[fault])
    monkeypatch.setattr(_rs_web_provider, "_HEADER", fixture + _rs_web_provider._HEADER)
    observed = api.info("ssrs")
    if fault:
        assert observed["result"] is False and "sentinel" not in str(observed)
        return
    assert observed["result"] and observed["exists"]
    item = observed["item"]
    assert item["id"] == {"name": "SSRS"} and item["scope"] == {}
    assert item["settings"] == dict(unattended_account=_USER, smtp_server="mail.example.org",
                                    sender_email_address="rs@example.org")
    assert item["state"] == {
        "service_actual": _SERVICE,
        "service_configured": r"LAB\Old",
        "unattended_account": _USER,
        "send_using_smtp_server": True,
        "smtp_server": "mail.example.org",
        "sender_email_address": "rs@example.org",
    }


@pytest.fixture
def current():
    with patch("saltext.mssql.utils._rs_web_provider.read") as read:
        read.return_value = {
            "WindowsServiceIdentityActual": _SERVICE,
            "WindowsServiceIdentityConfigured": _SERVICE,
            "UnattendedExecutionAccount": _USER,
            "SendUsingSMTPServer": True,
            "SMTPServer": "mail.example.org",
            "SenderEmailAddress": "rs@example.org",
            "Other": "sentinel",
        }
        yield read


def test_selective_comparison_and_matching_snapshot(current):
    from saltext.mssql.modules import win_mssql_rs_identity_mod as api

    desired = dict(
        service_account=r"LAB\svc$",
        unattended_account=_USER.lower(),
        smtp_server="MAIL.example.org",
        sender_email_address="sender@example.org",
    )
    result = api.plan("PBIRS", desired)
    assert result["status"] == "planned" and "sentinel" not in str(result)
    assert result["plan"] == {
        "service_account": {"old": _SERVICE, "new": desired["service_account"]},
        "sender_email_address": {"old": "rs@example.org", "new": "sender@example.org"},
    }
    assert current.call_args.args[0] == "PBIRS"
    assert "sender@example.org" not in str(current.call_args)
    assert current.return_value["SenderEmailAddress"] == "rs@example.org"
    current.return_value.update(
        WindowsServiceIdentityActual=desired["service_account"],
        WindowsServiceIdentityConfigured=desired["service_account"],
        SenderEmailAddress=desired["sender_email_address"],
    )
    repeat = api.plan("PBIRS", desired)
    assert repeat["result"] is True and not repeat["changes"]
    current.return_value["SendUsingSMTPServer"] = False
    assert api.plan("PBIRS", desired)["plan"] == {"send_using_smtp_server": {"old": False, "new": True}}
    assert current.call_count == 3


def test_no_implicit_removal_or_ambiguous_service(current):
    from saltext.mssql.modules import win_mssql_rs_identity_mod as api

    for opts in (
        {},
        {"service_account": None, "unattended_account": _USER},
        {"secret": "sentinel"},
        dict(service_account=r"LAB\svc:sentinel"),
        dict(unattended_account=""),
        dict(smtp_server="mail"),
        dict(smtp_server="smtp://u:sentinel@host", sender_email_address="rs@example.org"),
        dict(smtp_server="mail", sender_email_address="rs@example.org\nsentinel"),
    ):
        result = api.plan("SSRS", opts)
        assert not result["changes"] and result["result"] is False and "sentinel" not in str(result)
    current.assert_not_called()
    current.return_value["WindowsServiceIdentityConfigured"] = r"LAB\Different"
    assert api.plan("SSRS", dict(service_account=_SERVICE))["result"] is False
    assert api.plan("SSRS", dict(unattended_account=_USER))["result"] is True
    current.return_value["UnattendedExecutionAccount"] = None
    assert api.plan("SSRS", dict(unattended_account=_USER))["result"] is False


def test_sanitized_read_errors(current):
    from saltext.mssql.modules import win_mssql_rs_identity_mod as api

    assert api.info("remote")["result"] is False
    current.assert_not_called()
    data = current.return_value
    current.side_effect = [
        dict(data, SMTPServer="smtp://u:sentinel@host"),
        dict(data, SendUsingSMTPServer=1),
        {},
        RuntimeError("sentinel"),
    ]
    for _ in range(4):
        result = api.info()
        assert result["result"] is False and "sentinel" not in str(result)


def test_removal_requires_exact_account_and_literal_consent(current):
    from saltext.mssql.modules import win_mssql_rs_identity_mod as api

    preview = api.plan_unattended_removal
    for consent in (1, "True", False, None):
        assert preview("SSRS", _USER, allow_remove=consent)["result"] is False
    assert preview("SSRS", "", allow_remove=True)["result"] is False
    current.assert_not_called()
    current.return_value = dict(version="v16", installation="1b89adbe-247d-4c7f-9f52-4839c09f1484", account=_USER)
    assert preview("SSRS", r"LAB\Wrong", allow_remove=True)["result"] is False
    result = preview("SSRS", _USER, allow_remove=True)
    assert result["status"] == "planned"
    assert result["plan"] == {"unattended_account": {"old": _USER, "new": ""}}
    assert current.return_value["account"] == _USER
    current.return_value["account"] = None
    assert preview("SSRS", _USER, allow_remove=True)["result"] is False
    current.return_value["account"] = ""
    repeat = preview("SSRS", _USER, allow_remove=True)
    assert repeat["result"] is True and not repeat["changes"]


def test_settings_exclude_disabled_smtp(current):
    from saltext.mssql.modules import win_mssql_rs_identity_mod as api

    current.return_value["SendUsingSMTPServer"] = False
    settings = api.info()["item"]["settings"]
    assert settings == dict(service_account=_SERVICE, unattended_account=_USER)
    result = api.plan("SSRS", settings)
    assert result["status"] == "noop" and result["kind"] == "comparison" and result["result"] is True and not result["changes"]
