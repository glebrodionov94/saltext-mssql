"""Read-only certificate screening and binding replacement guards."""

import os
from copy import deepcopy
from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_rs_web_mod as api
from saltext.mssql.utils import _rs_web_provider as provider

_OLD = "ab" * 20
_NEW = "01cd" * 10
_APP = "ReportServerWebService"
_IP = "192.0.2.1"


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell fixture")
@pytest.mark.parametrize("fault", ["", "ca", "usage", "eku", "leaf"])
def test_local_certificate_projection(monkeypatch, fault):
    fixture = r"""
function Get-CimInstance($Namespace, $ClassName, $Property) {
    if ($ClassName -eq '__NAMESPACE') { return @{Name='v15'} }
    return @{InstanceName='PBIRS'; IsSharePointIntegrated=$false; IsInitialized=$true;
        VirtualDirectoryReportServer='ReportServer'; VirtualDirectoryReportManager='Reports';
        SecureConnectionLevel=1}
}
function Invoke-CimMethod($InputObject, $MethodName) {
    $r = @{HRESULT=0; Length=1}
    switch ($MethodName) {
        ListReservedUrls {
            $r.Application=@('ReportServerWebService'); $r.UrlString=@('https://192.0.2.1:443')
        }
        ListIPAddresses {
            $r.IPAddress=@('192.0.2.1'); $r.IPVersion=@('V4'); $r.IsDhcpEnabled=@($false)
        }
        ListSSLCertificates {
            $r.Length=3; $r.CertificateHash=@(('AB'*20),('01CD'*10),('EF'*20))
        }
        ListSSLCertificateBindings {
            $r.Application=@('ReportServerWebService'); $r.IPAddress=@('192.0.2.1')
            $r.CertificateHash=@('AB'*20); $r.Port=@(443); $r.Errors=@()
        }
        default { throw 'unexpected method' }
    }
    return [pscustomobject]$r
}
function Get-ChildItem($LiteralPath) {
    if ($LiteralPath -ne 'Cert:\LocalMachine\My') { throw 'wrong store' }
    $oids = [Security.Cryptography.OidCollection]::new()
    [void]$oids.Add([Security.Cryptography.Oid]::new('1.3.6.1.5.5.7.3.1'))
    $eku = [Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($oids,$false)
    foreach ($hash in @(('AB'*20),('01CD'*10),('AA'*20))) {
        [pscustomobject]@{Thumbprint=$hash; Subject='sentinel'; HasPrivateKey=$true;
            NotBefore=[DateTime]::UtcNow.AddDays(-2); Extensions=@($eku);
            NotAfter=[DateTime]::UtcNow.AddDays($(if ($hash -like 'AB*') {-1} else {1}))}
    }
}
"""
    extra = {
        "leaf": (
            "@{Oid=@{Value='2.5.29.19'}; CertificateAuthority=$false},"
            "@{Oid=@{Value='2.5.29.15'}; KeyUsages=160}"
        ),
        "ca": "@{Oid=@{Value='2.5.29.19'}; CertificateAuthority=$true}",
        "usage": "@{Oid=@{Value='2.5.29.15'}; KeyUsages=6}",
    }
    if fault == "eku":
        fixture = fixture.replace("1.3.6.1.5.5.7.3.1", "1.3.6.1.5.5.7.3.2")
    elif fault:
        fixture = fixture.replace("@($eku)", "@($eku," + extra[fault] + ")")
    monkeypatch.setattr(provider, "_HEADER", fixture + provider._HEADER)
    observed = api.certificates("pbirs")
    assert observed["result"] is True, observed
    assert observed["scope"]["name"] == "PBIRS" and observed["tls_verified"] is None
    assert all(row["scope"] == {"name": "PBIRS"} for row in observed["items"])
    old, new, missing = ({**row["id"], **row["state"]} for row in observed["items"])
    assert old["certificate_hash"] == _OLD and old["time_valid"] is False
    assert not old["candidate"] and new["certificate_hash"] == _NEW
    assert new["candidate"] is (fault in ("", "leaf"))
    assert missing["in_store"] is False and not missing["candidate"]
    assert "sentinel" not in str(observed) and "certificates" in api.__load__
    plan = api.plan_binding_replacement("PBIRS", *_ARGS[1:], allow_replace=True)
    if new["candidate"]:
        assert plan["status"] == "planned" and plan["plan"]["binding"]["old"]["certificate_hash"] == _OLD
    else:
        _refused(plan)


@pytest.fixture
def current():
    with patch.object(provider, "read") as read:
        read.return_value = {
            "initialized": True,
            "secure_connection_level": 1,
            "web": "ReportServer",
            "portal": "Reports",
            "addresses": dict(length=1, ip_address=[_IP], dhcp=[False], version=["V4"]),
            "reservations": dict(length=1, application=[_APP], url=[f"https://{_IP}:443"]),
            "certificates": dict(length=2, certificate_hash=[_OLD, _NEW]),
            "store": [
                dict(
                    certificate_hash=h, has_private_key=True, time_valid=True, server_auth=True,
                    end_entity=True, signing_allowed=True,
                )
                for h in (_OLD, _NEW)
            ],
            "bindings": dict(
                length=1, application=[_APP], port=[443], ip_address=[_IP], certificate_hash=[_OLD]
            ),
        }
        yield read


_ARGS = ("SSRS", _APP, _IP, 443, _OLD.upper(), _NEW.upper())


def _plan():
    return api.plan_binding_replacement(*_ARGS, allow_replace=True)


def test_exact_replacement_single_read_and_convergence(current):
    before = deepcopy(current.return_value)
    plan = _plan()
    endpoint = dict(application=_APP, ip_address=_IP, port=443)
    assert plan["status"] == "planned" and plan["tls_verified"] is None
    assert plan["http_sys_ownership_verified"] is None
    assert plan["plan"] == {
        "binding": {
            "old": dict(endpoint, certificate_hash=_OLD),
            "new": dict(endpoint, certificate_hash=_NEW),
        }
    }
    assert "plan_binding_replacement" in api.__load__
    assert before == current.return_value
    assert current.call_count == 1
    script = current.call_args.args[2]
    assert "Get-ChildItem" in script and "ListSSLCertificateBindings" in script
    assert "CreateSSL" not in script and "Remove" not in script
    current.return_value["bindings"]["certificate_hash"] = [_NEW]
    current.return_value["certificates"] = dict(length=1, certificate_hash=[_NEW])
    current.return_value["store"].pop(0)
    result = _plan()
    assert result["result"] is True and not result["changes"]


def _refused(result):
    assert result["result"] is False and result["changes"] == {}
    assert "sentinel" not in str(result)


def test_consent_and_distinct_exact_inputs_before_read(current):
    _refused(api.plan_binding_replacement(*_ARGS))
    for flag in (1, "True", None):
        _refused(api.plan_binding_replacement(*_ARGS, allow_replace=flag))
    for i, bad in enumerate((r"remote\SSRS", "other", "::", True, "sentinel", _NEW + "\n")):
        args = (*_ARGS[:i], bad, *_ARGS[i + 1 :])
        _refused(api.plan_binding_replacement(*args, allow_replace=True))
    _refused(api.plan_binding_replacement(*_ARGS[:-1], _OLD, allow_replace=True))
    _refused(api.certificates("remote"))
    current.assert_not_called()


@pytest.mark.parametrize("peer", [_IP, "::", "0.0.0.0", "::ffff:192.0.2.1"])
def test_no_overlapping_bindings_even_for_desired_hash(current, peer):
    current.return_value["bindings"] = dict(
        length=2, application=[_APP, "ReportServerWebApp"], port=[443, 443],
        ip_address=[_IP, peer], certificate_hash=[_NEW, _NEW],
    )
    _refused(_plan())


@pytest.mark.parametrize("host", [_IP, "+", "*", "reports.example.org"])
def test_reject_other_application_reservation_without_binding(current, host):
    current.return_value["reservations"] = dict(
        length=2, application=[_APP, "ReportServerWebApp"],
        url=[f"https://{_IP}:443", f"https://{host}:443"],
    )
    _refused(_plan())


def test_never_add_or_overwrite_unexpected_binding(current):
    data = current.return_value
    data["bindings"]["certificate_hash"] = ["ef" * 20]
    _refused(_plan())
    data["bindings"] = dict(length=0, application=[], port=[], ip_address=[], certificate_hash=[])
    _refused(_plan())


@pytest.mark.parametrize("index", [0, 1])
def test_unique_wmi_and_store_evidence_required(current, index):
    data = current.return_value
    row = data["store"].pop(index)
    _refused(_plan())
    data["store"].extend([row, row])
    _refused(_plan())
    data["store"].pop()
    hashes = data["certificates"]["certificate_hash"]
    hashes.append(hashes[index])
    data["certificates"]["length"] = 3
    _refused(_plan())
    data["certificates"] = dict(length=1, certificate_hash=[hashes[1 - index]])
    data["store"] = [r for r in data["store"] if r != row]
    _refused(_plan())


@pytest.mark.parametrize("key", ["has_private_key", "time_valid", "server_auth", "end_entity", "signing_allowed"])
def test_new_must_pass_all_checks_even_on_repeat(current, key):
    data = current.return_value
    data["store"][1][key] = False
    _refused(_plan())
    data["bindings"]["certificate_hash"] = [_NEW]
    _refused(_plan())
    data["store"][1][key] = 1
    _refused(api.certificates())
    _refused(_plan())


def test_expired_old_key_allowed_but_missing_key_blocks_rollback(current):
    old = current.return_value["store"][0]
    old["time_valid"] = False
    assert _plan()["status"] == "planned"
    old["has_private_key"] = False
    _refused(_plan())


def test_sanitize_provider_failure(current):
    current.side_effect = RuntimeError("sentinel")
    _refused(_plan())
    _refused(api.certificates())
