"""Local SSRS/PBIRS web inventory: no network probes or configuration writes."""

import ipaddress
import re

from saltext.mssql.utils import _rs_web_provider as local
from saltext.mssql.utils._reporting import _url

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
ConvertTo-Json -InputObject $data -Depth 5 -Compress
"""
_APPS = ("ReportServerWebService", "ReportServerWebApp")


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


def inventory(name):
    name = local.product(name)
    data = local.read(name, _PROPERTIES, _SCRIPT)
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
    return {
        "name": name,
        "result": None if changes else True,
        "changes": changes,
        "tls_verified": None,
        "comment": "Read-only comparison; no TLS or endpoint probe",
    }


def binding(name, application, ip_address, port, certificate_hash):
    try:
        app = _app(application)
        ip = _ip(ip_address)
        address = ipaddress.ip_address(ip)
        if address.is_unspecified or address.is_multicast or address.is_link_local:
            raise ValueError
        digest = _hash(certificate_hash)
        _port(port)
    except ValueError:
        raise local.Refusal("Expected a web application, specific IP, port and SHA-1 thumbprint") from None
    state = inventory(name)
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
        r for r in state["bindings"] if r["port"] == port and r["ip_address"] in (ip, "0.0.0.0", "::")
    ]
    if endpoints and endpoints != [wanted]:
        raise local.Refusal("Conflicting or shared binding; no replacement planned")
    return _preview(state["name"], {} if endpoints else {"add_binding": wanted})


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
    return _preview(state["name"], {"remove_url": {"application": app, "url": target}})
