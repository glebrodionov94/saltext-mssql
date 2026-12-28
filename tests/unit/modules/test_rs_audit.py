"""Offline report server contract regressions. No live CIM, SCM or SQL."""

import os
from unittest.mock import Mock, patch

import pytest

from saltext.mssql.modules import win_mssql_rs_catalog_mod as catalog
from saltext.mssql.modules import win_mssql_rs_ops_mod as ops
from saltext.mssql.states import win_mssql_rs_identity_mod as account
from saltext.mssql.states import win_mssql_rs_ops_mod as service
from saltext.mssql.utils import _reporting as rs
from saltext.mssql.utils import _reporting_provider as provider
from saltext.mssql.utils import _rs_catalog_provider as cim
from saltext.mssql.utils import _rs_ops_provider as local
from saltext.mssql.utils import _rs_web as web


@pytest.mark.parametrize("flag", [0, "", "False", None])
def test_invalid_test_never_delegates(monkeypatch, flag):
    call = Mock(return_value=dict(result=True, changes={}, comment="ok"))
    monkeypatch.setattr(account, "__opts__", {"test": flag}, raising=False)
    monkeypatch.setattr(account, "__salt__", {account._FUNCTION: call}, raising=False)
    assert account.unattended_account_absent("SSRS", "reader", True)["result"] is False
    call.assert_not_called()


def test_state_readback_and_invalid_response(monkeypatch):
    call = Mock(return_value=dict(status="uncertain", result=False, changes={}, comment="failed", readback="absent"))
    monkeypatch.setattr(account, "__opts__", {}, raising=False)
    monkeypatch.setattr(account, "__salt__", {account._FUNCTION: call}, raising=False)
    assert account.unattended_account_absent("SSRS", "reader", True)["readback"] == "absent"
    monkeypatch.setattr(service, "__opts__", {}, raising=False)
    monkeypatch.setattr(service, "__salt__", {"win_mssql_rs_ops.service": call}, raising=False)
    call.return_value = dict(result=1, changes=[], comment="sentinel")
    result = service.running("SSRS")
    assert result["result"] is False and "sentinel" not in str(result)


def test_optional_web_diagnostic():
    registration = dict(installed=True, name="SSRS", status="running")
    with patch.object(local, "registration", return_value=registration), patch.object(
        ops._ops, "metadata", return_value={}
    ), patch.object(ops._service, "_web_status", return_value=False) as read:
        assert ops.diagnostics(include_web=True)["web_enabled"] is False
        assert ops.diagnostics(include_web=1)["result"] is False
        read.assert_called_once()


def test_timeout_review_rejects_missing_signature():
    row = dict(name="SSRS", native=True, provider=16, initialized=True, installation=True,
               identity="id", database="Reporting", machine="LAB", server="LAB", logon_type=2,
               logon_timeout=15, query_timeout=30, methods=["SetDatabaseQueryTimeout"], setters={})
    with patch.object(cim, "_read", return_value=row):
        review = catalog.plan("timeouts", settings=dict(query_timeout=50))
        assert review["result"] is False and review["blockers"]
        assert catalog.manage_timeouts(settings=dict(query_timeout=50), test=True)["result"] is False
        row["setters"]["SetDatabaseQueryTimeout"] = "QueryTimeout"
        assert catalog.plan("timeouts", settings=dict(query_timeout=50))["kind"] == "review"
        assert catalog.manage_timeouts(settings=catalog.info()["item"]["settings"], test=True)["status"] == "noop"
        row["initialized"] = False
        assert catalog.plan("timeouts", settings=dict(query_timeout=50))["result"] is False


def test_media_refuses_redirected_parent():
    with patch.object(local, "fixed_path", side_effect=ValueError) as check, patch.object(
        rs.os.path, "isfile", return_value=True
    ):
        with pytest.raises(ValueError):
            rs.media("SSRS", r"C:\junction\SQLServerReportingServices.exe", "a" * 64, "Developer", True)
        check.assert_called_once()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell fixture")
@pytest.mark.parametrize("fault", ["", "IsInitialized", "SecureConnectionLevel", "DatabaseName", "length"])
def test_native_projection_before_coercion(monkeypatch, fault):
    fixture = r"""
$admin=$true; $version='16.0.1'; $id='SSRS'; $svc=@(@{Status='Running'})
function Get-CimInstance($Namespace,$ClassName) {
    if ($ClassName -eq '__NAMESPACE') { return @{Name='v16'} }
    if ($ClassName -eq 'Win32_OperatingSystem') { return @{OSLanguage=1033} }
    return [pscustomobject]@{
        InstanceName='SSRS'; IsSharePointIntegrated=$false; IsInitialized=$false
        DatabaseName=''; DatabaseServerName=''; DatabaseLogonType=2
        InstallationID='1b89adbe-247d-4c7f-9f52-4839c09f1484'; WindowsServiceIdentityActual='LAB\rs'
        SecureConnectionLevel=0; VirtualDirectoryReportServer=''; VirtualDirectoryReportManager=''
    }
}
function Invoke-CimMethod { return [pscustomobject]@{HRESULT=0; Length=0; Application=@(); UrlString=@()} }
"""
    if fault == "length":
        fixture = fixture.replace("Length=0", "Length=1")
    elif fault:
        fixture = fixture.replace(fault + "=", "Missing=")
    script = provider._SCRIPT
    script = script[:script.index("$principal =")] + fixture + script[script.index("if (!$id -or $svc"):]
    monkeypatch.setattr(provider, "_SCRIPT", script)
    if fault:
        with pytest.raises(provider.ProviderError):
            provider.run("SSRS", "read")
    else:
        assert provider.run("SSRS", "read")["state"]["initialized"] is False


def test_shared_port_add_review_and_ssl_ip():
    app, other = web._APPS
    url = "https://192.0.2.1:443"
    state = dict(name="SSRS", initialized=True, directories={app: "Reports"},
                 addresses=[dict(ip_address="192.0.2.1", dhcp=False)], certificate_hashes=["a" * 40],
                 reservations=[dict(application=a, url=url) for a in (app, other)], bindings=[])
    with patch.object(web, "inventory", return_value=state):
        plan = web.binding("SSRS", app, "192.0.2.1", 443, "a" * 40)
        assert plan["warnings"] and plan["http_sys_ownership_verified"] is None
        assert plan["kind"] == "comparison"
        state["certificates"] = [dict(certificate_hash="a" * 40, candidate=True)]
        state["bindings"] = [dict(application=a, ip_address="192.0.2.2", port=443,
                                  certificate_hash="a" * 40) for a in (app, other)]
        with pytest.raises(ValueError):
            web.check_enforcement("SSRS", [url], [url])
        for binding in state["bindings"]:
            binding["ip_address"] = "192.0.2.1"
        web.check_enforcement("SSRS", [url], [url])
        state["certificates"][0]["candidate"] = False
        with pytest.raises(ValueError):
            web.check_enforcement("SSRS", [url], [url])
