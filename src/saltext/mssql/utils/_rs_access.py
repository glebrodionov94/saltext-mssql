"""Opt-in anonymous HTTP diagnostics for local report server reservations."""

import re
import socket
from time import monotonic

from saltext.mssql.utils import _rs_ops_provider as local
from saltext.mssql.utils import _rs_web_provider as cim
from saltext.mssql.utils._reporting import _url
from saltext.mssql.utils._rs_web import _rows

_WEB = "ReportServerWebService"
_PORTAL = "ReportServerWebApp"
_LOOPBACK = "127.0.0.1"
_FIELDS = [
    "IsInitialized",
    "IsWindowsServiceEnabled",
    "IsWebServiceEnabled",
    "SecureConnectionLevel",
    "VirtualDirectoryReportServer",
    "VirtualDirectoryReportManager",
]
_SCRIPT = r"""
$urls = Invoke-CimMethod -InputObject $c -MethodName ListReservedUrls
if (($urls.HRESULT -isnot [int] -and $urls.HRESULT -isnot [uint32]) -or
    $urls.HRESULT -ne 0) { exit 1 }
if ($null -ne $urls.ReturnValue -and (
    ($urls.ReturnValue -isnot [int] -and $urls.ReturnValue -isnot [uint32]) -or
    $urls.ReturnValue -ne 0)) { exit 1 }
$data = @{
    name=$c.InstanceName; initialized=$c.IsInitialized; level=$c.SecureConnectionLevel
    windows=$c.IsWindowsServiceEnabled; web=$c.IsWebServiceEnabled
    directories=@{ReportServerWebService=$c.VirtualDirectoryReportServer;
                  ReportServerWebApp=$c.VirtualDirectoryReportManager}
    reservations=@{length=$urls.Length; application=$urls.Application; url=$urls.UrlString}
}
ConvertTo-Json -InputObject $data -Depth 5 -Compress
"""


def _registered(name, application, port, path):
    service = local.registration(name)
    if (
        service["name"] != name
        or service["installed"] is not True
        or service["status"] != "running"
    ):
        return False
    data = cim.read(name, _FIELDS, _SCRIPT)
    if (
        data["name"] != name
        or data["initialized"] is not True
        or data["windows"] is not True
        or data["web"] is not True
        or type(data["level"]) is not int
        or data["level"] != 0
    ):
        return False
    directories = data["directories"]
    directory = path[1:-1]
    other = directories[_PORTAL if application == _WEB else _WEB]
    if directories[application] != directory:
        return False
    if other is not None and (
        not re.fullmatch(r"[A-Za-z0-9_$-]{0,128}", other)
        or other.casefold() == directory.casefold()
    ):
        return False

    # Compare raw provider values: URL normalization must not authorize aliases.
    candidates = []
    for row in _rows(data["reservations"], "application", "url"):
        if row["application"] not in (_WEB, _PORTAL):
            return False
        prefix = _url(row["url"])
        if row["application"] == application and prefix.endswith(f":{port}"):
            candidates.append(row["url"])
    return candidates == [f"http://{_LOOPBACK}:{port}"]


def _head(port, path, timeout):
    request = (
        f"HEAD {path} HTTP/1.1\r\nHost: {_LOOPBACK}:{port}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    deadline = monotonic() + timeout

    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    # One direct socket, one deadline even for a slow-drip status line.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as peer:
        peer.settimeout(remaining())
        peer.connect((_LOOPBACK, port))
        peer.settimeout(remaining())
        peer.sendall(request)
        response = bytearray()
        while len(response) < 1024:
            peer.settimeout(remaining())
            chunk = peer.recv(1024 - len(response))
            if not chunk:
                break
            response.extend(chunk)
            if b"\n" in response:
                line = response.partition(b"\n")[0]
                match = re.fullmatch(rb"HTTP/1\.[01] ([2-5][0-9]{2}) [\t -~\x80-\xff]*\r", line)
                if match:
                    return int(match[1])
                break
    raise ValueError


def _failure(error, reachable=None):
    return {
        "result": False,
        "reachable": reachable,
        "http_status": None,
        "authorization": "unknown",
        "content_healthy": None,
        "error": error,
    }


def check(name, application, port, path, timeout, confirm):
    if confirm is not True:
        return _failure("An anonymous HTTP request requires confirm=True")
    if (
        type(application) is not str
        or application not in (_WEB, _PORTAL)
        or type(port) is not int
        or not 1 <= port <= 65535
        or type(path) is not str
        or not re.fullmatch(r"/[A-Za-z0-9_$-]{1,128}/", path)
        or type(timeout) is not int
        or not 1 <= timeout <= 10
    ):
        return _failure("Check application, port, /Directory/ and timeout (1-10 seconds)")
    try:
        name = local.product(name)
        if not _registered(name, application, port, path):
            return _failure(
                "Require a running, initialized instance and exact loopback reservation"
            )
    except Exception:
        return _failure("Check local SSRS or PBIRS registration, CIM v14+ and read permissions")
    try:
        status = _head(port, path, timeout)
    except TimeoutError:
        return _failure("Local HTTP timeout", reachable=False)
    except (OSError, ValueError):
        return _failure("No valid local HTTP status received", reachable=False)
    return {
        "result": True,
        "reachable": True,
        "http_status": status,
        "authorization": {401: "authentication_required", 403: "forbidden"}.get(status, "unknown"),
        "content_healthy": None,
    }
