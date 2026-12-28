"""Local web inventory and non-mutating plans."""

import os
from unittest.mock import patch

import pytest

_HASH = "ab" * 20
_APP = "ReportServerWebService"
_IP = "192.0.2.1"
_URL = f"https://{_IP}:443"


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell fixture")
@pytest.mark.parametrize("fault", ["", "status", "binding_error", "invalid_status", "sharepoint"])
def test_local_cim_projection(monkeypatch, fault):
    from saltext.mssql.modules import win_mssql_rs_web_mod as api
    from saltext.mssql.utils import _rs_web_provider

    fixture = r"""
function Get-CimInstance($Namespace, $ClassName, $Property) {
    if ($ClassName -eq '__NAMESPACE' -and $Namespace -eq 'root\Microsoft\SQLServer\ReportServer\RS_PBIRS') {
        return @{Name='v15'}
    }
    if ($Namespace -notlike '*\RS_PBIRS\v15\Admin' -or !$Property) {throw 'target'}
    return @{InstanceName='PBIRS'; IsSharePointIntegrated=$false; IsInitialized=$true;
        VirtualDirectoryReportServer='ReportServer'; VirtualDirectoryReportManager='Reports';
        SecureConnectionLevel=1}
}
function Invoke-CimMethod($InputObject, $MethodName, $Arguments) {
    $r = @{Length=1; HRESULT=0}
    switch ($MethodName) {
        ListReservedUrls { $r.Application=@('ReportServerWebService'); $r.UrlString=@('https://192.0.2.1:443') }
        ListIPAddresses { $r.IPAddress=@('192.0.2.1'); $r.IPVersion=@('V4'); $r.IsDhcpEnabled=@($false) }
        ListSSLCertificates { $r.CertificateHash=@('AB'*20) }
        ListSSLCertificateBindings {
            if (!$Arguments.Lcid) {throw 'missing locale'}
            $r.Application=@('ReportServerWebService'); $r.IPAddress=@('192.0.2.1')
            $r.CertificateHash=@('AB'*20); $r.Port=@(443); $r.Errors=@()
        }
        default {throw 'unexpected method'}
    }
    return [pscustomobject]$r
}
"""
    faults = {
        "status": ("HRESULT=0", "HRESULT=-1"),
        "invalid_status": ("HRESULT=0", "HRESULT=$false"),
        "binding_error": ("Errors=@()", "Errors=@('sentinel')"),
        "sharepoint": ("IsSharePointIntegrated=$false", "IsSharePointIntegrated=$true"),
    }
    if fault:
        fixture = fixture.replace(*faults[fault])
    monkeypatch.setattr(_rs_web_provider, "_HEADER", fixture + _rs_web_provider._HEADER)
    observed = api.info("pbirs")
    if fault:
        assert observed["result"] is False and "sentinel" not in str(observed)
        return
    assert observed["result"] is True, observed
    assert observed["exists"] and observed["item"]["id"] == {"name": "PBIRS"}
    observed = observed["item"]["state"]
    assert observed["initialized"] is True
    assert observed["secure_connection_level"] == 1
    assert observed["certificate_hashes"] == [_HASH]
    assert observed["addresses"] == [{"ip_address": _IP, "dhcp": False, "version": "V4"}]
    assert observed["reservations"] == [{"application": _APP, "url": _URL}]
    assert observed["bindings"] == [
        {"application": _APP, "ip_address": _IP, "port": 443, "certificate_hash": _HASH}
    ]
    assert observed["tls_verified"] is None


@pytest.fixture
def current():
    with patch("saltext.mssql.utils._rs_web_provider.read") as read:
        read.return_value = {
            "initialized": True,
            "secure_connection_level": 1,
            "web": "ReportServer",
            "portal": "Reports",
            "addresses": dict(length=1, ip_address=[_IP], dhcp=[False], version=["V4"]),
            "reservations": dict(length=2, application=[_APP, _APP], url=[_URL, "http://+:80"]),
            "certificates": dict(length=1, certificate_hash=[_HASH]),
            "bindings": dict(length=0, application=[], port=[], ip_address=[], certificate_hash=[]),
        }
        yield read


def test_add_only_binding_plan(current):
    from saltext.mssql.modules import win_mssql_rs_web_mod as api

    args = ("SSRS", _APP, _IP, 443, _HASH.upper())
    result = api.plan_binding(*args)
    assert result["status"] == "planned" and result["tls_verified"] is None
    assert result["plan"]["binding"]["new"] == dict(
        application=_APP, ip_address=_IP, port=443, certificate_hash=_HASH
    )
    binding = dict(length=1, application=[_APP], port=[443], ip_address=[_IP], certificate_hash=[_HASH])
    current.return_value["bindings"] = binding
    repeat = api.plan_binding(*args)
    assert repeat["result"] is True and not repeat["changes"]
    binding["certificate_hash"] = ["cd" * 20]
    assert api.plan_binding(*args)["result"] is False
    assert current.call_count == 3


def test_binding_requires_static_exact_non_conflicting_reservation(current):
    from saltext.mssql.modules import win_mssql_rs_web_mod as api

    args = ("SSRS", _APP, _IP, 443, _HASH)
    for i, bad in enumerate((r"host\SSRS", "other", "host", True, "invalid")):
        assert api.plan_binding(*args[:i], bad, *args[i + 1 :])["result"] is False
    current.assert_not_called()
    for i, bad in enumerate(("ReportServerWebApp", "192.0.2.2", 444, "cd" * 20), start=1):
        assert api.plan_binding(*args[:i], bad, *args[i + 1 :])["result"] is False
    current.return_value["addresses"]["dhcp"] = [True]
    assert api.plan_binding(*args)["result"] is False


def test_fail_closed(current):
    from saltext.mssql.modules import win_mssql_rs_web_mod as api

    assert api.info("remote")["result"] is False
    current.assert_not_called()
    data = current.return_value
    data["reservations"]["url"] = ["https://u:sentinel@host:443", _URL]
    for bad in (data, dict(data, reservations=dict(length=1, url=[_URL], application=[]))):
        current.return_value = bad
        result = api.info()
        assert result["result"] is False and "sentinel" not in str(result)
    current.side_effect = RuntimeError("sentinel")
    result = api.info()
    assert not result["result"] and "sentinel" not in str(result)


def test_exact_http_removal_only_with_consent_and_another_reservation(current):
    from saltext.mssql.modules import win_mssql_rs_web_mod as api

    args = ("SSRS", _APP, "http://+:80")
    for value in (1, "True", False, None):
        assert api.plan_url_removal(*args, allow_remove=value)["result"] is False
    for url in (_URL, "http://u:sentinel@host:80", "http://host:80/path"):
        result = api.plan_url_removal("SSRS", _APP, url, allow_remove=True)
        assert result["result"] is False and "sentinel" not in str(result)
    current.assert_not_called()
    # An unverified HTTPS prefix is not a fallback for the last HTTP URL.
    assert api.plan_url_removal(*args, allow_remove=True)["result"] is False
    current.return_value["reservations"]["url"][0] = "http://localhost:8080"
    plan = api.plan_url_removal(*args, allow_remove=True)
    assert plan["status"] == "planned"
    assert plan["plan"] == {"reservation": {"old": {"application": _APP, "url": args[2]}, "new": None}}
    current.return_value["reservations"] = dict(length=1, application=[_APP], url=[args[2]])
    assert api.plan_url_removal(*args, allow_remove=True)["result"] is False
    current.return_value["reservations"]["url"] = [_URL]
    result = api.plan_url_removal(*args, allow_remove=True)
    assert result["result"] is True and not result["changes"]
