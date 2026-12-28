"""Standalone reporting package inventory and non-executable review plans."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_rs_package_mod as api
from saltext.mssql.utils import _rs_ops_provider as local


@pytest.fixture(autouse=True)
def windows(monkeypatch):
    monkeypatch.setattr(local, "require_windows", lambda: None)


def test_absent_without_media_or_edition_reads():
    with patch.object(local, "_service", return_value=None), patch.object(
        local, "value", return_value=None
    ):
        data = api.inventory("pbirs")
        assert data["result"] is True and data["exists"] is False and data["item"] is None
        assert data["metadata"]["name"] == "PBIRS" and data["metadata"]["edition"] is None


def _registered_version(monkeypatch, version):
    monkeypatch.setattr(
        local, "value", lambda key, field: field if field != "CurrentVersion" else version
    )


@pytest.fixture
def installed(monkeypatch):
    monkeypatch.setattr(local, "_service", lambda service: "running")
    _registered_version(monkeypatch, "15.0.1.4")
    api_stub = SimpleNamespace(GetSystemDirectory=lambda: r"C:\Windows\System32")
    monkeypatch.setitem(sys.modules, "win32api", api_stub)
    with patch("subprocess.run") as run:
        run.return_value = SimpleNamespace(stdout=b"2017617798", returncode=0)
        yield run


@pytest.mark.parametrize("name,code,edition", [
    ("SSRS", 2176971986, "Developer"),
    ("PBIRS", 2017617798, "Developer"),
    ("PBIRS", 1369084056, "Evaluation"),
    ("SSRS", 101, "Unknown"),
])
def test_edition_is_product_specific_and_local(installed, name, code, edition):
    installed.return_value.stdout = json.dumps(code).encode()
    result = api.inventory(name)
    assert result["result"] is True and result["item"]["state"]["edition"] == edition
    assert result["item"]["state"]["edition_id"] == code
    args, kwargs = installed.call_args
    assert kwargs["timeout"] <= 30
    assert json.loads(kwargs["input"]) == {"name": name, "major": 15}
    script = args[0][-1]
    assert "MSReportServer_Instance" in script and "-ComputerName" not in script
    assert "Invoke-CimMethod" not in script and "-CimSession" not in script


@pytest.mark.parametrize("bad", [b'"secret"', b'{}', b'null', b'true', b'2017617798', b'-1'])
def test_bad_or_wrong_product_edition_is_not_absence(installed, bad):
    installed.return_value.stdout = bad
    result = api.inventory("SSRS")
    assert not result["result"] and result["metadata"]["installed"] and "secret" not in str(result)


def test_provider_error_is_not_returned(installed):
    installed.side_effect = OSError("secret")
    result = api.inventory("PBIRS")
    assert result["result"] is False and "secret" not in str(result)


def test_no_remote_or_engine_discovery(installed):
    for name in (r"remote\SSRS", "MSSQLSERVER", "https://secret", "", None):
        data = api.inventory(name)
        assert data["result"] is False and "secret" not in str(data)
    installed.assert_not_called()


MEDIA = r"C:\Media\PowerBIReportServer.exe"


@pytest.fixture
def media(monkeypatch, installed):
    def version(path, key):
        assert path == MEDIA
        return {
            "\\": {"ProductVersionMS": 15 << 16, "ProductVersionLS": (2 << 16) | 3,
                   "FileVersionMS": 15 << 16, "FileVersionLS": (2 << 16) | 4},
            r"\VarFileInfo\Translation": [(0x409, 0x4B0)],
            r"\StringFileInfo\040904b0\ProductName": "Microsoft Power BI Report Server",
        }[key]

    monkeypatch.setattr(sys.modules["win32api"], "GetFileVersionInfo", version, raising=False)
    with patch.object(local, "fixed_path", return_value=MEDIA) as guard:
        yield guard


def test_package_is_metadata_not_license_or_authenticity(media):
    result = api.inventory("PBIRS", media_path=MEDIA)
    assert result["result"] is True
    assert result["media"] == {
        "product": "Microsoft Power BI Report Server", "product_version": "15.0.2.3",
        "file_version": "15.0.2.4", "signature_checked": False,
    }
    media.assert_called_once_with(MEDIA, "PowerBIReportServer.exe")
    assert MEDIA not in str(result)


def test_mismatched_metadata_is_sanitized(media, monkeypatch):
    monkeypatch.setattr(sys.modules["win32api"], "GetFileVersionInfo", lambda *_: "secret")
    result = api.inventory("PBIRS", media_path=MEDIA)
    assert not result["result"] and "secret" not in str(result)


@pytest.mark.parametrize("path", [r"\\host\secret\PowerBIReportServer.exe", r"C:\setup.exe",
                                  "https://secret", r"C:\SQLServerReportingServices.exe", ""])
def test_refuse_nonlocal_or_other_media(installed, path):
    with patch.object(sys.modules["win32api"], "GetFileVersionInfo", create=True) as read:
        result = api.inventory("PBIRS", media_path=path)
        assert not result["result"] and "secret" not in str(result)
        read.assert_not_called()


PIN = {"name": "PBIRS", "expected_version": "15.0.1.4", "expected_edition_id": 2017617798}


def test_upgrade_review_is_repeatable_and_never_runnable(installed, media):
    first = api.plan(action="upgrade", media_path=MEDIA, **PIN)
    assert first["result"] is True and first["changes"] == {} and first["review_only"] is True
    assert first["current"]["edition"] == "Developer"
    assert first["candidate"]["product_version"] == "15.0.2.3"
    assert first["action"] == "upgrade" and "verify_entitlement" in first["required_checks"]
    assert first == api.plan(action="upgrade", media_path=MEDIA, **PIN)
    assert installed.call_count == 2
    for args, kwargs in installed.call_args_list:
        assert args[0][0].endswith("powershell.exe") and "MSReportServer_Instance" in args[0][-1]
        assert MEDIA not in str((args, kwargs))


def test_review_repair_only_with_matching_package(media, monkeypatch):
    assert not api.plan(action="repair", media_path=MEDIA, **PIN)["result"]
    _registered_version(monkeypatch, "15.0.2.3")
    pin = dict(PIN, expected_version="15.0.2.3")
    result = api.plan(action="repair", media_path=MEDIA, **pin)
    assert result["result"] and result["review_only"]
    assert "verify_repair_need" in result["required_checks"]
    assert not api.plan(action="upgrade", media_path=MEDIA, **pin)["result"]


def test_uninstall_review_rejects_media_and_requires_recovery_review(media):
    data = api.plan(action="uninstall", **PIN)
    assert data["result"] and data["changes"] == {} and data["review_only"]
    assert "verify_catalog_and_key_backups" in data["required_checks"]
    assert "approve_removal" in data["required_checks"]
    assert not api.plan(action="uninstall", media_path=MEDIA, **PIN)["result"]
    media.assert_not_called()


@pytest.mark.parametrize("override", [
    {"action": "install"}, {"action": "secret"}, {"action": []}, {"media_path": None},
    {"expected_version": "15.0.9.9"}, {"expected_edition_id": 1369084056},
    {"expected_edition_id": 2017617798.0}, {"expected_version": None},
])
def test_reject_stale_or_invalid_before_touching_media(media, override):
    params = dict(PIN, action="upgrade", media_path=MEDIA)
    data = api.plan(**{**params, **override})
    assert data["result"] is False and data["changes"] == {} and "secret" not in str(data)
    media.assert_not_called()


def test_unknown_edition_cannot_produce_a_plan(installed):
    installed.return_value.stdout = b"101"
    assert not api.plan(action="uninstall", **dict(PIN, expected_edition_id=101))["result"]


def test_no_plan_for_absent_installation(installed, monkeypatch):
    monkeypatch.setattr(local, "value", lambda *a: None)
    monkeypatch.setattr(local, "_service", lambda *a: None)
    assert not api.plan(action="uninstall", **PIN)["result"]
    installed.assert_not_called()
