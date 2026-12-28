"""Read-only standalone reporting media qualification."""

import hashlib
import json
import sys
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_rs_package_mod as api
from saltext.mssql.utils import _rs_package as package


PAYLOAD = b"not executable"
PINS = {
    "name": "PBIRS",
    "action": "upgrade",
    "expected_version": "15.0.1.4",
    "expected_edition_id": 2017617798,
    "media_path": r"C:\private\PowerBIReportServer.exe",
    "expected_media_version": "15.0.2.3",
    "expected_sha256": hashlib.sha256(PAYLOAD).hexdigest(),
}


@pytest.fixture
def current(monkeypatch):
    row = dict(result=True, installed=True, name="PBIRS", edition="Developer",
               edition_id=2017617798, version="15.0.1.4", status="running")
    monkeypatch.setattr(api, "_installed", Mock(return_value=row))
    monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("unexpected launch"))
    return row


def test_exact_preflight_is_review_only(current, monkeypatch):
    evidence = dict(product="Microsoft Power BI Report Server", product_version="15.0.2.3",
                    file_version="15.0.2.4", signature_checked=True, sha256_matched=True)
    verify = Mock(return_value=evidence)
    monkeypatch.setattr(package, "verified_media", verify, raising=False)
    result = api.preflight(**PINS)
    assert result["result"] is True and result["changes"] == {} and result["review_only"]
    assert result["candidate"] == evidence and result["current"] == current
    assert "verify_entitlement" in result["required_checks"]
    assert result == api.preflight(**PINS) and verify.call_count == 2
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("override", [
    {"action": "uninstall", "media_path": None}, {"action": "install"},
    {"expected_version": "15.0.1"}, {"expected_edition_id": True},
    {"expected_edition_id": 2176971986}, {"name": "SSRS"}, {"name": "MSSQLSERVER"},
    {"expected_sha256": None}, {"expected_sha256": "a" * 64 + "\n"},
    {"expected_sha256": "z" * 64}, {"expected_media_version": "15.0.2"},
    {"expected_media_version": "15.0.02.3"}, {"expected_media_version": "15.0.2.65536"},
    {"expected_media_version": "16.0.1.4"}, {"expected_media_version": "15.0.0.1"},
    {"action": "repair"}, {"expected_media_version": None},
])
def test_unsupported_before_open(current, monkeypatch, override):
    verify = Mock(side_effect=OSError("private"))
    monkeypatch.setattr(package, "verified_media", verify, raising=False)
    result = api.preflight(**{**PINS, **override})
    assert result["result"] is False and result["changes"] == {} and "private" not in str(result)
    verify.assert_not_called()


@pytest.mark.parametrize("changed", [
    {"edition": "Unknown"}, {"status": "starting"}, {"installed": False},
    {"edition": "Evaluation"}, {"version": "15.0.1.5"},
])
def test_refuse_inventory_drift_before_media(current, monkeypatch, changed):
    current.update(changed)
    verify = Mock(side_effect=OSError("private"))
    monkeypatch.setattr(package, "verified_media", verify, raising=False)
    assert api.preflight(**PINS)["result"] is False
    verify.assert_not_called()


def test_exact_repair_and_media_drift(current, monkeypatch):
    candidate = dict(product_version="15.0.1.4", product="Microsoft Power BI Report Server",
                     signature_checked=True, sha256_matched=True)
    verify = Mock(return_value=candidate)
    monkeypatch.setattr(package, "verified_media", verify, raising=False)
    pins = dict(PINS, action="repair", expected_media_version="15.0.1.4")
    assert api.preflight(**pins)["result"] is True
    candidate["product_version"] = "15.0.3.4"
    assert api.preflight(**PINS)["result"] is False
    verify.side_effect = PermissionError("private")
    result = api.preflight(**pins)
    assert not result["result"] and "private" not in str(result) and "candidate" not in result


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file handles")
def test_local_file_is_locked_and_digest_checked_first(tmp_path, current, monkeypatch):
    path = tmp_path / "PowerBIReportServer.exe"
    path.write_bytes(PAYLOAD)
    pins = dict(PINS, media_path=str(path))
    events = []

    def trust(filename, handle):
        assert filename == str(path) and int(handle)
        with pytest.raises(PermissionError):
            path.write_bytes(b"changed")
        events.append("trust")
        return "Microsoft Corporation"

    def resources(name, filename):
        assert filename == str(path) and name == "PBIRS"
        with pytest.raises(PermissionError):
            path.unlink()
        events.append("resources")
        return dict(product_version="15.0.2.3", signature_checked=False)

    monkeypatch.setattr(package, "_publisher", trust, raising=False)
    monkeypatch.setattr(package, "media", resources)
    assert not api.preflight(**dict(pins, expected_sha256="0" * 64))["result"]
    assert not events
    result = api.preflight(**pins)
    assert result["result"] and events == ["trust", "resources"]
    assert result["candidate"]["signature_checked"] and result["candidate"]["sha256_matched"]
    assert str(tmp_path) not in str(result) and path.read_bytes() == PAYLOAD
    monkeypatch.setattr(package, "_publisher", lambda *a: "Microsoft Corporation private")
    denied = api.preflight(**pins)
    assert not denied["result"] and "private" not in str(denied)
    assert events == ["trust", "resources"]
    path.unlink()


@pytest.mark.skipif(sys.platform != "win32", reason="WinVerifyTrust")
def test_native_unsigned_bytes_are_not_trusted(tmp_path):
    import win32file

    path = tmp_path / "PowerBIReportServer.exe"
    path.write_bytes(PAYLOAD)
    handle = win32file.CreateFile(str(path), win32file.GENERIC_READ, win32file.FILE_SHARE_READ,
                                  None, win32file.OPEN_EXISTING, 0, None)
    try:
        with pytest.raises(ValueError):
            package._publisher(str(path), handle)
    finally:
        handle.Close()


@pytest.mark.parametrize("status", [0, 1, -1])
def test_trust_policy_and_primary_signer_cleanup(status, monkeypatch):
    import ctypes as ct

    calls = []

    def verify(window, guid, pointer):
        data = pointer._obj
        calls.append(data.action)
        assert window == -1 and data.ui == 2 and data.choice == 1
        assert data.revocation == 1 and data.flags == 0x3080
        assert data.info.contents.file == 123 and data.info.contents.path == PINS["media_path"]
        if data.action == 1:
            data.state = 456
            return status
        assert data.state == 456
        return 0

    def subject(cert, kind, flags, extra, buf, size):
        assert cert == 789 and kind == 4 and flags == 0
        buf.value = "Microsoft Corporation"
        return len(buf.value) + 1

    native = Mock()
    native.WinVerifyTrust.side_effect = verify
    native.CertGetNameStringW.side_effect = subject
    native.WTHelperGetProvCertFromChain.return_value.contents.certificate = 789
    monkeypatch.setattr(ct, "WinDLL", lambda dll, winmode: native, raising=False)
    if status:
        with pytest.raises(ValueError):
            package._publisher(PINS["media_path"], 123)
        native.WTHelperProvDataFromStateData.assert_not_called()
    else:
        assert package._publisher(PINS["media_path"], 123) == "Microsoft Corporation"
        native.WTHelperProvDataFromStateData.assert_called_once_with(456)
        native.WTHelperGetProvSignerFromChain.assert_called_once_with(
            native.WTHelperProvDataFromStateData.return_value, 0, False, 0
        )
    assert calls == [1, 2]


@pytest.mark.parametrize("path", [
    r"\\remote\private\PowerBIReportServer.exe", r"C:\private\setup.exe",
    r"C:\private\SQLServerReportingServices.exe", r"C:\private\..\PowerBIReportServer.exe",
    "https://private", "", None,
])
def test_no_redirect_or_engine_media(current, path, monkeypatch):
    monkeypatch.setattr(package, "_publisher", lambda *a: pytest.fail("trust reached"))
    result = api.preflight(**dict(PINS, media_path=path))
    assert not result["result"] and "private" not in str(result)


@pytest.mark.parametrize("version", ["15.0.1", "15.00.1.4", "17.0.1.4"])
def test_no_partial_or_ambiguous_installed_version(current, version, monkeypatch):
    current["version"] = version
    verify = Mock(side_effect=OSError("private"))
    monkeypatch.setattr(package, "verified_media", verify)
    assert not api.preflight(**dict(PINS, expected_version=version))["result"]
    verify.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file handles")
@pytest.mark.parametrize("other_translation", [False, True])
def test_ssrs_exact_product_across_translations(tmp_path, current, monkeypatch, other_translation):
    import win32api

    path = tmp_path / "SQLServerReportingServices.exe"
    path.write_bytes(PAYLOAD)
    current.update(name="SSRS", edition_id=2176971986)
    pins = dict(PINS, name="SSRS", expected_edition_id=2176971986, media_path=str(path),
                expected_sha256=PINS["expected_sha256"].upper())
    product = "Microsoft SQL Server Reporting Services"
    fields = {
        "\\": {"ProductVersionMS": 15 << 16, "ProductVersionLS": (2 << 16) | 3,
               "FileVersionMS": 15 << 16, "FileVersionLS": (2 << 16) | 4},
        r"\VarFileInfo\Translation": [(0x409, 0x4B0), (0x407, 0x4B0)],
        r"\StringFileInfo\040904b0\ProductName": product,
        r"\StringFileInfo\040704b0\ProductName": "private" if other_translation else product,
    }
    monkeypatch.setattr(win32api, "GetFileVersionInfo", lambda filename, field: fields[field])
    monkeypatch.setattr(package, "_publisher", lambda *a: "Microsoft Corporation")
    result = api.preflight(**pins)
    assert result["result"] is not other_translation
    assert "private" not in str(result)
    if not other_translation:
        assert result["candidate"]["file_version"] == "15.0.2.4"
        assert result["candidate"]["product_version"] == "15.0.2.3"
        assert result["candidate"]["cache_only"] is True
