"""Local SSRS/PBIRS web inventory: no network probes or configuration writes."""

import ipaddress
import re
from urllib.parse import urlsplit

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _rs_web_provider as local
from saltext.mssql.utils._reporting import _url, settings

_PROPERTIES = [
    "IsInitialized",
    "SecureConnectionLevel",
    "VirtualDirectoryReportServer",
    "VirtualDirectoryReportManager",
]
_SCRIPT = r"""
$urls = Invoke-CimMethod -InputObject $c -MethodName ListReservedUrls
$ips = Invoke-CimMethod -InputObject $c -MethodName ListIPAddresses
$certs = Invoke-CimMethod -InputObject $c -MethodName ListSSLCertificates
$bindings = Invoke-CimMethod -InputObject $c -MethodName ListSSLCertificateBindings `
    -Arguments @{Lcid=[int][Globalization.CultureInfo]::CurrentUICulture.LCID}
foreach ($r in @($urls, $ips, $certs, $bindings)) {
    if (($r.HRESULT -isnot [int] -and $r.HRESULT -isnot [uint32]) -or $r.HRESULT -ne 0) { exit 1 }
}
if (@($bindings.Errors | Where-Object { $_ }).Count) { exit 1 }
$data = @{
    initialized=$c.IsInitialized; secure_connection_level=$c.SecureConnectionLevel
    web=$c.VirtualDirectoryReportServer; portal=$c.VirtualDirectoryReportManager
    reservations=@{length=$urls.Length; application=$urls.Application; url=$urls.UrlString}
    addresses=@{length=$ips.Length; ip_address=$ips.IPAddress; version=$ips.IPVersion;
        dhcp=$ips.IsDhcpEnabled}
    certificates=@{length=$certs.Length; certificate_hash=$certs.CertificateHash}
    bindings=@{length=$bindings.Length; application=$bindings.Application;
        certificate_hash=$bindings.CertificateHash; ip_address=$bindings.IPAddress; port=$bindings.Port}
}
"""
_STORE = r"""
$now = [DateTime]::UtcNow
$data.store = @(foreach ($cert in (Get-ChildItem -LiteralPath 'Cert:\LocalMachine\My')) {
    if ($certs.CertificateHash -notcontains $cert.Thumbprint) { continue }
    $eku = @($cert.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.37' })
    $basic = @($cert.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.19' })
    $usage = @($cert.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.15' })
    $leaf = !$basic.Count -or ($basic.Count -eq 1 -and
        $basic[0].CertificateAuthority -is [bool] -and !$basic[0].CertificateAuthority)
    # X509KeyUsageFlags.DigitalSignature = 128.
    $sign = !$usage.Count -or ($usage.Count -eq 1 -and ($usage[0].KeyUsages -band 128))
    $server = $eku.Count -eq 1 -and ($eku[0].EnhancedKeyUsages.Value -contains '1.3.6.1.5.5.7.3.1')
    @{
        certificate_hash=$cert.Thumbprint; has_private_key=$cert.HasPrivateKey
        time_valid=($cert.NotBefore.ToUniversalTime() -le $now -and $now -lt $cert.NotAfter.ToUniversalTime())
        server_auth=$server; end_entity=$leaf; signing_allowed=$sign
    }
})
"""
_JSON = "ConvertTo-Json -InputObject $data -Depth 5 -Compress"
_CERTIFICATES = r"""
$certs = Invoke-CimMethod -InputObject $c -MethodName ListSSLCertificates
if (($certs.HRESULT -isnot [int] -and $certs.HRESULT -isnot [uint32]) -or $certs.HRESULT -ne 0) { exit 1 }
$data = @{certificates=@{length=$certs.Length; certificate_hash=$certs.CertificateHash}}
"""
_PORTAL = "ReportServerWebApp"
_APPS = ("ReportServerWebService", _PORTAL)


def _rows(data, *fields):
    length = data["length"]
    if type(length) is not int or length < 0:
        raise ValueError
    for field in fields:
        column = data[field]
        if column is None and not length:
            continue
        if not isinstance(column, list) or len(column) != length:
            raise ValueError
    for i in range(length):
        yield {key: data[key][i] for key in fields}


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-fA-F]{40}", value):
        raise ValueError
    return value.lower()


def _ip(value):
    if not isinstance(value, str) or "%" in value:
        raise ValueError
    return str(ipaddress.ip_address(value))


def _port(value):
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError
    return value


def _app(value):
    if value not in _APPS:
        raise ValueError
    return value


def portal(name):
    name = local.product(name)
    version = local.namespace_version(name)
    if (
        not isinstance(version, str)
        or not re.fullmatch(r"v[1-9][0-9]*", version)
        or int(version[1:]) < 14
    ):
        raise ValueError
    # ReportManager predates every supported native provider.
    return {"name": name, "provider_version": version, "application": _PORTAL}


def inventory(name, *, screen=False):
    name = local.product(name)
    data = local.read(name, _PROPERTIES, _SCRIPT + (_STORE if screen else "") + _JSON)
    level = data["secure_connection_level"]
    if type(data["initialized"]) is not bool or type(level) is not int or level < 0:
        raise ValueError
    directories = dict(zip(_APPS, (data["web"], data["portal"])))
    for value in directories.values():
        if value is not None and not re.fullmatch(r"[A-Za-z0-9_$-]{0,128}", value):
            raise ValueError
    addresses = []
    for row in _rows(data["addresses"], "ip_address", "version", "dhcp"):
        address = _ip(row["ip_address"])
        if row["version"] != ("V6" if ":" in address else "V4") or type(row["dhcp"]) is not bool:
            raise ValueError
        addresses.append(dict(row, ip_address=address))
    return {
        "name": name,
        "initialized": data["initialized"],
        "secure_connection_level": level,
        "tls_verified": None,
        "directories": directories,
        **({"certificates": _screen(data)} if screen else {}),
        "addresses": addresses,
        "certificate_hashes": [
            _hash(r["certificate_hash"]) for r in _rows(data["certificates"], "certificate_hash")
        ],
        "reservations": [
            {"application": _app(r["application"]), "url": _url(r["url"])}
            for r in _rows(data["reservations"], "application", "url")
        ],
        "bindings": [
            {
                "application": _app(r["application"]),
                "ip_address": _ip(r["ip_address"]),
                "port": _port(r["port"]),
                "certificate_hash": _hash(r["certificate_hash"]),
            }
            for r in _rows(data["bindings"], "application", "ip_address", "port", "certificate_hash")
        ],
    }


def _preview(name, changes):
    return _operation.outcome(
        "planned" if changes else "noop", "Read-only comparison; no TLS or endpoint probe",
        changes, name=name, kind="comparison", tls_verified=None,
    )


def _overlaps(address, other):
    # Detect IPv4-mapped aliases for conflicts, never for a positive match.
    peer = ipaddress.ip_address(other)
    if peer.version == 6 and peer.ipv4_mapped:
        peer = peer.ipv4_mapped
    return peer.is_unspecified or peer == address


def _binding_target(name, application, ip_address, port, certificate_hash, *, screen=False):
    try:
        app = _app(application)
        ip = _ip(ip_address)
        address = ipaddress.ip_address(ip)
        if address.version == 6 and address.ipv4_mapped:
            raise ValueError
        if address.is_unspecified or address.is_multicast or address.is_link_local:
            raise ValueError
        digest = _hash(certificate_hash)
        _port(port)
    except ValueError:
        raise local.Refusal("Expected a web application, specific IP, port and SHA-1 thumbprint") from None
    state = inventory(name, screen=screen)
    if not state["initialized"] or not state["directories"][app]:
        raise local.Refusal("Check initialization and virtual directory")
    if [r["dhcp"] for r in state["addresses"] if r["ip_address"] == ip] != [False]:
        raise local.Refusal("Require one static local IP address")
    if state["certificate_hashes"].count(digest) != 1:
        raise local.Refusal("Require one matching local certificate hash")
    host = f"[{ip}]" if address.version == 6 else ip
    url = f"https://{host}:{port}"
    urls = [r["url"] for r in state["reservations"] if r["application"] == app]
    if [u for u in urls if u.startswith("https:") and u.endswith(f":{port}")] != [url]:
        raise local.Refusal("Require a single HTTPS reservation on this application/port for this IP")
    wanted = dict(application=app, ip_address=ip, port=port, certificate_hash=digest)
    endpoints = [
        r
        for r in state["bindings"]
        if r["port"] == port and _overlaps(address, r["ip_address"])
    ]
    return state, wanted, endpoints


def binding(name, application, ip_address, port, certificate_hash):
    state, wanted, endpoints = _binding_target(name, application, ip_address, port, certificate_hash)
    if endpoints and endpoints != [wanted]:
        raise local.Refusal("Conflicting or shared binding; no replacement planned")
    result = _preview(state["name"], {} if endpoints else {"binding": {"old": None, "new": wanted}})
    result.update(http_sys_ownership_verified=None, warnings=[])
    try:
        _check_sharing(state, application, port)
    except local.Refusal as exc:
        result["warnings"].append(str(exc))
    return result


def _check_sharing(state, application, port):
    if any(
        row["application"] != application
        and row["url"].startswith("https:")
        and row["url"].endswith(f":{port}")
        for row in state["reservations"]
    ):
        raise local.Refusal("Another application reserves HTTPS on this port; review sharing")


def binding_removal(name, application, ip_address, port, certificate_hash, allow_remove):
    if allow_remove is not True:
        raise local.Refusal("Even a removal preview requires allow_remove=True")
    state, wanted, endpoints = _binding_target(name, application, ip_address, port, certificate_hash)
    if endpoints != [wanted]:
        raise local.Refusal("Require one exact, existing, unshared binding")
    _check_sharing(state, application, port)
    return _preview(state["name"], {"binding": {"old": wanted, "new": None}})


def removal(name, application, url, allow_remove):
    if allow_remove is not True:
        raise local.Refusal("Even a removal preview requires allow_remove=True")
    try:
        app = _app(application)
        target = _url(url)
        if not target.startswith("http://"):
            raise ValueError
    except ValueError:
        raise local.Refusal("Use a supported application and explicit HTTP prefix only") from None
    state = inventory(name)
    urls = [r["url"] for r in state["reservations"] if r["application"] == app]
    if target not in urls:
        return _preview(state["name"], {})
    if not state["initialized"] or not state["directories"][app] or urls.count(target) != 1:
        raise local.Refusal("Check initialization, directory and reservation uniqueness")
    if not any(u != target and u.startswith("http://") for u in urls):
        raise local.Refusal("Refusing removal of the last HTTP reservation for this application")
    return _preview(state["name"], {
        "reservation": {"old": {"application": app, "url": target}, "new": None},
    })


def _screen(data):
    hashes = [_hash(r["certificate_hash"]) for r in _rows(data["certificates"], "certificate_hash")]
    if len(set(hashes)) != len(hashes) or not isinstance(data["store"], list):
        raise ValueError
    checks = ("has_private_key", "time_valid", "server_auth", "end_entity", "signing_allowed")
    store = {}
    for row in data["store"]:
        digest = _hash(row["certificate_hash"])
        if digest in store or digest not in hashes or any(type(row[k]) is not bool for k in checks):
            raise ValueError
        store[digest] = {key: row[key] for key in checks}
    result = []
    for digest in hashes:
        flags = store.get(digest, dict.fromkeys(checks))
        result.append(
            {
                "certificate_hash": digest,
                "in_store": digest in store,
                "candidate": all(flags.values()),
                **flags,
            }
        )
    return result


def certificates(name):
    name = local.product(name)
    data = local.read(name, [], _CERTIFICATES + _STORE + _JSON)
    return {"name": name, "certificates": _screen(data), "tls_verified": None}


def binding_replacement(
    name, application, ip_address, port, old_certificate_hash, new_certificate_hash, allow_replace
):
    if allow_replace is not True:
        raise local.Refusal("Even a replacement preview requires allow_replace=True")
    try:
        old = _hash(old_certificate_hash)
        new = _hash(new_certificate_hash)
        if old == new:
            raise ValueError
    except ValueError:
        raise local.Refusal("Require two distinct SHA-1 thumbprints") from None
    state, wanted, endpoints = _binding_target(
        name, application, ip_address, port, new, screen=True
    )
    _check_sharing(state, application, port)
    previous = dict(wanted, certificate_hash=old)
    if endpoints != [previous] and endpoints != [wanted]:
        raise local.Refusal("Require one exact, unshared old or desired binding")
    certs = {row["certificate_hash"]: row for row in state["certificates"]}
    if not certs[new]["candidate"]:
        raise local.Refusal("Check new certificate eligibility with win_mssql_rs_web.certificates")
    changes = {}
    if endpoints == [previous]:
        if old not in certs or not certs[old]["has_private_key"]:
            raise local.Refusal("Require the old WMI certificate with a private key in LocalMachine/My")
        changes["binding"] = {"old": previous, "new": wanted}
    return {
        **_preview(state["name"], changes),
        "http_sys_ownership_verified": None,
        "comment": "Review only; check all HTTP.sys consumers and effective TLS separately",
    }


def web_settings(state):
    fields = {}
    for app, prefix in zip(_APPS, ("report_server", "reports")):
        fields[prefix + "_directory"] = state["directories"][app]
        fields[prefix + "_urls"] = [r["url"] for r in state["reservations"] if r["application"] == app]
    return settings(fields)


def check_enforcement(name, web_urls, portal_urls):
    """Require exact static endpoints and screened certificates, not port-only matches."""
    state = inventory(name, screen=True)
    candidates = {c["certificate_hash"] for c in state["certificates"] if c["candidate"]}
    for app, urls in zip(_APPS, (web_urls, portal_urls)):
        secure = {_url(url) for url in urls if _url(url).startswith("https:")}
        if not secure:
            raise local.Refusal("Require HTTPS reservations on both applications")
        for url in secure:
            parsed = urlsplit(url)
            address = ipaddress.ip_address(parsed.hostname)
            if (address.is_unspecified or address.is_multicast or address.is_link_local
                    or getattr(address, "ipv4_mapped", None)
                    or [r["dhcp"] for r in state["addresses"] if r["ip_address"] == str(address)] != [False]):
                raise local.Refusal("Require one static IP per HTTPS endpoint")
            peers = [r for r in state["bindings"] if r["port"] == parsed.port
                     and _overlaps(address, r["ip_address"])]
            matches = [r for r in peers if r["application"] == app]
            if (len(matches) != 1 or matches[0]["certificate_hash"] not in candidates
                    or any(r["ip_address"] != str(address) or r["certificate_hash"] != matches[0]["certificate_hash"]
                           for r in peers)):
                raise local.Refusal("Check IP, certificate eligibility and shared HTTPS bindings")
