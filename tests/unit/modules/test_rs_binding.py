"""Local portal discovery and review-only certificate binding removal."""

import os
from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_rs_web_mod as api
from saltext.mssql.utils import _rs_web_provider as provider

_PORTAL = "ReportServerWebApp"
_SERVICE = "ReportServerWebService"
_IP = "192.0.2.1"
_HASH = "ab" * 20


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell fixture")
@pytest.mark.parametrize("version", ["v14", "v15", "v12", "v14','v15"])
def test_portal_application_name_from_local_namespace(monkeypatch, version):
    fixture = r"""
function Get-CimInstance($Namespace, $ClassName, $Property) {
    if ($Namespace -eq 'root\Microsoft\SQLServer\ReportServer\RS_PBIRS' -and
        $ClassName -eq '__NAMESPACE') {
        @('VERSION') | ForEach-Object { @{Name=$_} }
        return
    }
    if ($Namespace -notlike '*\RS_PBIRS\v*\Admin' -or
        $ClassName -ne 'MSReportServer_ConfigurationSetting') {throw 'target'}
    return @{InstanceName='PBIRS'; IsSharePointIntegrated=$false}
}
function Invoke-CimMethod {throw 'no methods expected'}
"""
    monkeypatch.setattr(provider, "_HEADER", fixture.replace("VERSION", version) + provider._HEADER)
    observed = api.portal_application_name("pbirs")
    if version in ("v14", "v15"):
        assert observed == {
            "result": True,
            "name": "PBIRS",
            "provider_version": version,
            "application": _PORTAL,
        }
    else:
        assert observed["result"] is False and not observed["changes"]


def test_portal_requires_local_supported_provider():
    with patch.object(provider, "read", side_effect=RuntimeError("sentinel")) as read:
        assert api.portal_application_name(r"remote\SSRS")["result"] is False
        read.assert_not_called()
        failed = api.portal_application_name()
        assert failed["result"] is False and "sentinel" not in str(failed)
    assert "portal_application_name" in api.__load__


@pytest.fixture
def current():
    with patch.object(provider, "read") as read:
        read.return_value = {
            "initialized": True,
            "secure_connection_level": 1,
            "web": "ReportServer",
            "portal": "Reports",
            "addresses": dict(length=1, ip_address=[_IP], dhcp=[False], version=["V4"]),
            "reservations": dict(length=1, application=[_PORTAL], url=[f"https://{_IP}:443"]),
            "certificates": dict(length=1, certificate_hash=[_HASH]),
            "bindings": dict(
                length=1,
                application=[_PORTAL],
                port=[443],
                ip_address=[_IP],
                certificate_hash=[_HASH],
            ),
        }
        yield read


_ARGS = ("SSRS", _PORTAL, _IP, 443, _HASH.upper())


def test_exact_binding_removal_is_review_only(current):
    assert "plan_binding_removal" in api.__load__
    expected = dict(application=_PORTAL, ip_address=_IP, port=443, certificate_hash=_HASH)
    for _ in range(2):
        plan = api.plan_binding_removal(*_ARGS, allow_remove=True)
        assert plan["status"] == "planned" and plan["tls_verified"] is None
        assert plan["plan"] == {"binding": {"old": expected, "new": None}}
    assert current.call_count == 2
    assert "Remove" not in current.call_args.args[2]


def test_removal_requires_literal_consent_and_explicit_target(current):
    assert api.plan_binding_removal(*_ARGS)["result"] is False
    for consent in (1, "True", False, None):
        assert api.plan_binding_removal(*_ARGS, allow_remove=consent)["result"] is False
    for i, bad in enumerate((r"host\SSRS", "other", "0.0.0.0", True, "invalid")):
        args = (*_ARGS[:i], bad, *_ARGS[i + 1 :])
        assert api.plan_binding_removal(*args, allow_remove=True)["result"] is False
    current.assert_not_called()


@pytest.mark.parametrize(
    "delta",
    [
        {"application": [_SERVICE]},
        {"port": [444]},
        {"ip_address": ["192.0.2.2"]},
        {"certificate_hash": ["cd" * 20]},
        {"certificate_hash": []},
        {"length": 0, "application": [], "port": [], "ip_address": [], "certificate_hash": []},
    ],
)
def test_refuse_absent_mismatched_or_partial_binding(current, delta):
    current.return_value["bindings"].update(delta)
    observed = api.plan_binding_removal(*_ARGS, allow_remove=True)
    assert observed["result"] is False and not observed["changes"]


@pytest.mark.parametrize(
    "app, ip",
    [
        (_PORTAL, _IP),
        (_SERVICE, _IP),
        (_SERVICE, "0.0.0.0"),
        (_SERVICE, "::"),
        (_SERVICE, "::ffff:192.0.2.1"),
    ],
)
def test_refuse_duplicate_shared_or_wildcard_binding(current, app, ip):
    current.return_value["bindings"] = dict(
        length=2,
        application=[_PORTAL, app],
        port=[443, 443],
        ip_address=[_IP, ip],
        certificate_hash=[_HASH, _HASH],
    )
    observed = api.plan_binding_removal(*_ARGS, allow_remove=True)
    assert observed["result"] is False and not observed["changes"]


@pytest.mark.parametrize("host", [_IP, "+", "*", "reports.example.org"])
def test_refuse_potentially_shared_https_reservation(current, host):
    current.return_value["reservations"] = dict(
        length=2,
        application=[_PORTAL, _SERVICE],
        url=[f"https://{_IP}:443", f"https://{host}:443"],
    )
    observed = api.plan_binding_removal(*_ARGS, allow_remove=True)
    assert observed["result"] is False and not observed["changes"]


def test_removal_read_failure_is_sanitized(current):
    current.side_effect = RuntimeError("sentinel")
    observed = api.plan_binding_removal(*_ARGS, allow_remove=True)
    assert observed["result"] is False and not observed["changes"]
    assert "sentinel" not in str(observed)
