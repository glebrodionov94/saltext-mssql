"""Anonymous local report endpoint checks with no real CIM, SCM or sockets."""

import os
import socket
from unittest.mock import MagicMock
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_rs_ops_mod as api
from saltext.mssql.utils import _rs_web_provider as cim

WEB = "ReportServerWebService"
PORTAL = "ReportServerWebApp"
TARGET = {"name": "SSRS", "application": WEB, "port": 8080, "path": "/ReportServer/"}


@pytest.fixture
def sources(monkeypatch):
    registration = Mock(return_value={"name": "SSRS", "installed": True, "status": "running"})
    read = Mock(
        return_value={
            "name": "SSRS",
            "initialized": True,
            "windows": True,
            "web": True,
            "level": 0,
            "directories": {WEB: "ReportServer", PORTAL: "Reports"},
            "reservations": {
                "length": 1,
                "application": [WEB],
                "url": ["http://127.0.0.1:8080"],
            },
        }
    )
    factory = MagicMock()
    monkeypatch.setattr(api._local, "registration", registration)
    monkeypatch.setattr(cim, "read", read)
    monkeypatch.setattr(socket, "socket", factory)
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=AssertionError))
    return registration, read, factory


@pytest.mark.parametrize("confirm", [None, 0, 1, "True", False])
def test_literal_consent_before_any_read(sources, confirm):
    for options in ({}, {"confirm": confirm}):
        result = api.accessibility(**TARGET, **options)
        assert result["result"] is False and result["reachable"] is None
        assert "confirm=True" in result["error"]
    for source in sources:
        source.assert_not_called()


@pytest.mark.parametrize(
    "name, application, path", [("SSRS", WEB, "/ReportServer/"), ("PBIRS", PORTAL, "/Reports/")]
)
def test_only_exact_anonymous_head(sources, monkeypatch, name, application, path):
    registration, read, factory = sources
    registration.return_value["name"] = read.return_value["name"] = name
    read.return_value["reservations"]["application"] = [application]
    peer = factory.return_value.__enter__.return_value
    peer.recv.side_effect = [b"HTTP/1.1 2", b"00 OK\r\nSet-Cookie: private\r\n\r\nprivate"]
    monkeypatch.setenv("HTTP_PROXY", "http://private.invalid")
    result = api.accessibility(name, application, 8080, path, confirm=True)
    assert result == {
        "result": True,
        "reachable": True,
        "http_status": 200,
        "authorization": "unknown",
        "content_healthy": None,
    }
    registration.assert_called_once_with(name)
    assert read.call_args.args[0] == name
    assert "ListReservedUrls" in read.call_args.args[2]
    factory.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)
    peer.connect.assert_called_once_with(("127.0.0.1", 8080))
    peer.sendall.assert_called_once_with(
        f"HEAD {path} HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nConnection: close\r\n\r\n".encode("ascii")
    )
    assert peer.recv.call_count == 2
    factory.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize(
    "key, value",
    [("name", "external"), ("application", "web")]
    + [("port", p) for p in (False, True, 0, 65536, 8080.0, "8080", None)]
    + [("timeout", t) for t in (True, 0, -1, 11, 1.5, "1", None)]
    + [
        ("path", p)
        for p in (
            "/",
            "//host/",
            "/a/b/",
            "/../",
            "/%2e/",
            "/x?y/",
            "/x#/",
            "/a\\b/",
            "/x/\r\n",
            "/x",
            "x/",
            "/" + "x" * 129 + "/",
            None,
        )
    ],
)
def test_reject_unsafe_inputs_before_discovery(sources, key, value):
    result = api.accessibility(**{**TARGET, key: value}, confirm=True)
    assert result["result"] is False and result["reachable"] is None
    for source in sources:
        source.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"name": "PBIRS"},
        {"initialized": 1},
        {"web": False},
        {"windows": None},
        {"level": False},
        {"level": 1},
        {"directories": {WEB: "reportserver", PORTAL: "Reports"}},
        {"directories": {WEB: "ReportServer", PORTAL: "REPORTSERVER"}},
        {"reservations": None},
    ],
)
def test_unconfirmed_instance_never_probed(sources, change):
    _, read, factory = sources
    read.return_value.update(change)
    result = api.accessibility(**TARGET, confirm=True)
    assert result["result"] is False and result["reachable"] is None
    factory.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "http://+:8080",
        "http://*:8080",
        "http://localhost:8080",
        "http://127.1:8080",
        "http://127.0.0.1:08080",
        "http://127.0.0.1:8081",
        "https://127.0.0.1:8080",
        "http://private@127.0.0.1:8080",
        "http://127.0.0.1:8080/path",
        "http://external:8080",
    ],
)
def test_only_literal_registered_origin(sources, url):
    _, read, factory = sources
    read.return_value["reservations"]["url"] = [url]
    result = api.accessibility(**TARGET, confirm=True)
    assert result["result"] is False and result["reachable"] is None
    assert "private" not in str(result)
    factory.assert_not_called()


@pytest.mark.parametrize(
    "status, authorization",
    [(401, "authentication_required"), (403, "forbidden"), (302, "unknown"), (503, "unknown")],
)
def test_reachability_does_not_prove_access_or_health(sources, status, authorization):
    _, _, factory = sources
    peer = factory.return_value.__enter__.return_value
    peer.recv.return_value = (
        f"HTTP/1.0 {status} private\r\nLocation: https://external.invalid\r\n"
        "WWW-Authenticate: Negotiate\r\nSet-Cookie: private\r\n\r\n"
    ).encode("ascii")
    result = api.accessibility(**TARGET, confirm=True)
    assert result["result"] is True and result["reachable"] is True
    assert result["http_status"] == status and result["authorization"] == authorization
    assert result["content_healthy"] is None
    assert "private" not in str(result) and "external" not in str(result)
    factory.assert_called_once()
    peer.sendall.assert_called_once()
    peer.recv.assert_called_once()


def test_drip_cannot_renew_timeout(sources, monkeypatch):
    _, _, factory = sources
    clock = Mock(side_effect=[0, 0, 0.25, 0.5, 1])
    monkeypatch.setattr(api._rs_access, "monotonic", clock)
    peer = factory.return_value.__enter__.return_value
    peer.recv.return_value = b"H"
    result = api.accessibility(**TARGET, confirm=True, timeout=1)
    assert result["result"] is False and result["reachable"] is False
    assert result["error"] == "Local HTTP timeout"
    assert [c.args[0] for c in peer.settimeout.call_args_list] == [1, 0.75, 0.5]
    peer.recv.assert_called_once()
    factory.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize("other", ["ReportServer/", "ReportServer.", "Report%53erver"])
def test_ambiguous_second_directory_blocks_request(sources, other):
    _, read, factory = sources
    read.return_value["directories"][PORTAL] = other
    factory.return_value.__enter__.return_value.recv.return_value = b"HTTP/1.1 200 OK\r\n"
    result = api.accessibility(**TARGET, confirm=True)
    assert result["reachable"] is None and result["result"] is False
    factory.assert_not_called()


@pytest.mark.parametrize("change", [{"name": "PBIRS"}, {"installed": 1}, {"status": "stopped"}])
def test_no_cim_when_registration_fails(sources, change):
    registration, read, factory = sources
    registration.return_value.update(change)
    result = api.accessibility(**TARGET, confirm=True)
    assert result["reachable"] is None and result["result"] is False
    read.assert_not_called()
    factory.assert_not_called()


@pytest.mark.parametrize("index", [0, 1])
def test_no_leak_on_failed_discovery(sources, index):
    sources[index].side_effect = RuntimeError("private")
    result = api.accessibility(**TARGET, confirm=True)
    assert result["reachable"] is None and result["result"] is False
    assert "private" not in str(result)
    sources[2].assert_not_called()


@pytest.mark.parametrize(
    "apps, urls",
    [
        ([PORTAL], ["http://127.0.0.1:8080"]),
        ([WEB, WEB], ["http://127.0.0.1:8080"] * 2),
        ([WEB, WEB], ["http://127.0.0.1:8080", "http://+:8080"]),
        ([WEB, WEB], ["http://127.0.0.1:8080"]),
        ([WEB, "other"], ["http://127.0.0.1:8080"] * 2),
    ],
)
def test_missing_or_ambiguous_reservation(sources, apps, urls):
    _, read, factory = sources
    read.return_value["reservations"] = {"length": len(apps), "application": apps, "url": urls}
    result = api.accessibility(**TARGET, confirm=True)
    assert result["reachable"] is None and result["result"] is False
    factory.assert_not_called()


@pytest.mark.parametrize(
    "wire",
    [
        b"",
        b"not HTTP\r\n",
        b"HTTP/1.1 999 bad\r\n",
        b"HTTP/1.1 200 private\n",
        b"HTTP/1.1 100 Continue\r\n",
        b"HTTP/1.1 200 " + b"x" * 1011,
    ],
)
def test_only_bounded_final_status_line_counts(sources, wire):
    peer = sources[2].return_value.__enter__.return_value
    peer.recv.side_effect = [wire, b""]
    result = api.accessibility(**TARGET, confirm=True)
    assert result["reachable"] is False and result["result"] is False
    assert result["http_status"] is None and "private" not in str(result)
    peer.recv.assert_called_once_with(1024)


@pytest.mark.parametrize("phase", ["connect", "sendall", "recv"])
def test_no_retries_or_exception_details(sources, phase):
    _, _, factory = sources
    peer = factory.return_value.__enter__.return_value
    getattr(peer, phase).side_effect = OSError("private")
    result = api.accessibility(**TARGET, confirm=True)
    assert result["reachable"] is False and result["result"] is False
    assert result["authorization"] == "unknown" and result["content_healthy"] is None
    assert "private" not in str(result)
    factory.assert_called_once()
    peer.connect.assert_called_once()
    factory.return_value.__exit__.assert_called_once()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell fixture")
@pytest.mark.parametrize("code", ["[uint32]0", "1", "'0'", "$false"])
def test_native_projection_only_accepts_numeric_success(monkeypatch, code):
    fixture = r"""
function Get-CimInstance($Namespace, $ClassName, $Property) {
    if ($Namespace -eq 'root\Microsoft\SQLServer\ReportServer\RS_SSRS' -and
        $ClassName -eq '__NAMESPACE') { return @{Name='v15'} }
    if ($Namespace -notlike '*\RS_SSRS\v15\Admin' -or
        $ClassName -ne 'MSReportServer_ConfigurationSetting') {throw 'target'}
    $settings = @{
        InstanceName='SSRS'; IsSharePointIntegrated=$false; IsInitialized=$true
        IsWindowsServiceEnabled=$true; IsWebServiceEnabled=$true; SecureConnectionLevel=0
        VirtualDirectoryReportServer='ReportServer'; VirtualDirectoryReportManager='Reports'
    }
    foreach ($key in $settings.Keys) { if ($Property -notcontains $key) {throw 'missing'} }
    return $settings
}
function Invoke-CimMethod($InputObject, $MethodName) {
    if ($MethodName -cne 'ListReservedUrls' -or $InputObject.InstanceName -cne 'SSRS') {
        throw 'unexpected method'
    }
    return @{
        HRESULT=0; ReturnValue=CODE; Length=2
        Application=@('ReportServerWebService', 'ReportServerWebApp')
        UrlString=@('http://127.0.0.1:8080', 'http://127.0.0.1:8080')
    }
}
"""
    monkeypatch.setattr(cim, "_HEADER", fixture.replace("CODE", code) + cim._HEADER)
    service = {"name": "SSRS", "installed": True, "status": "running"}
    monkeypatch.setattr(api._local, "registration", Mock(return_value=service))
    factory = MagicMock()
    monkeypatch.setattr(socket, "socket", factory)
    peer = factory.return_value.__enter__.return_value
    peer.recv.return_value = b"HTTP/1.1 204 No Content\r\n"
    result = api.accessibility(**TARGET, confirm=True)
    if code == "[uint32]0":
        assert result["http_status"] == 204
        peer.connect.assert_called_once_with(("127.0.0.1", 8080))
    else:
        assert result["reachable"] is None
        factory.assert_not_called()
