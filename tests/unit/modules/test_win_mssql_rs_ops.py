"""Local reporting diagnostics: no report traffic or file content."""

from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_rs_ops_mod as api
from saltext.mssql.utils import _rs_ops_provider as local


@pytest.fixture(autouse=True)
def windows(monkeypatch):
    monkeypatch.setattr(local, "require_windows", lambda: None)


def test_absent_is_not_a_running_or_reachable_report_server():
    with patch.object(api._local, "_service", return_value=None), patch.object(
        api._local, "value", return_value=None
    ):
        assert api.diagnostics(name="ssrs") == {
            "result": True,
            "name": "SSRS",
            "installed": False,
            "service": "SQLServerReportingServices",
            "status": None,
            "web_accessible": None,
        }


CONFIG = r"C:\Reports\ReportServer\rsreportserver.config"
LOGS = r"C:\Reports\LogFiles"


@pytest.fixture
def installed(monkeypatch):
    fields = {
        (r"Instance Names\RS", "PBIRS"): "PBIRS",
        (r"PBIRS\MSSQLServer\CurrentVersion", "CurrentVersion"): "15.0.1000.20",
        (r"PBIRS\Setup", "RsConfigFilePath"): CONFIG,
        (r"PBIRS\CPE", "ErrorDumpDir"): LOGS,
    }
    monkeypatch.setattr(local, "value", lambda key, field: fields[key, field])
    monkeypatch.setattr(local, "_service", lambda service: "stopped")
    return fields


def test_stopped_service_with_local_evidence(installed, tmp_path):
    config = tmp_path / "rsreportserver.config"
    config.write_bytes(b"not-xml")
    logs = tmp_path / "LogFiles"
    logs.mkdir()
    (logs / "sensitive.LOG").write_bytes(b"not-password")
    (logs / "ignore.txt").touch()
    with patch.object(local, "fixed_path", side_effect=[config, logs]), patch(
        "builtins.open", side_effect=AssertionError("no file reads")
    ):
        data = api.diagnostics("PBIRS", limit=2)
    assert data["result"] is True and data["installed"] is True
    assert data["service"] == "PowerBIReportServer" and data["status"] == "stopped"
    assert data["web_accessible"] is None
    assert data["version"] == "15.0.1000.20"
    assert data["configuration"]["bytes"] == 7
    assert data["logs"]["count"] == 1 and data["logs"]["bytes"] == 12
    assert data["logs"]["truncated"] is False and data["logs"]["latest_mtime"] > 0
    assert all(v not in str(data) for v in ("sensitive", "not-xml", "password", str(tmp_path)))


@pytest.mark.parametrize("limit", [True, 0, 129, 1.5, "1", None])
def test_invalid_bounds_before_discovery(limit):
    with patch.object(local, "_service") as read:
        assert api.diagnostics(limit=limit)["result"] is False
        read.assert_not_called()


@pytest.mark.parametrize("bad", ["SSRS\\REMOTE", "MSSQLSERVER", "https://secret", None])
def test_product_is_not_an_address(bad):
    with patch.object(local, "_service") as read:
        result = api.diagnostics(bad)
        assert not result["result"] and "secret" not in str(result)
        read.assert_not_called()


def test_denial_is_not_absence():
    with patch.object(local, "_service", side_effect=OSError("secret")):
        result = api.diagnostics()
        assert result["result"] is False and "installed" not in result
        assert "secret" not in str(result)


@pytest.mark.parametrize("instance", [None, "SSRS", "PBIRS\\secret"])
def test_partial_or_wrong_registration(installed, instance):
    installed[r"Instance Names\RS", "PBIRS"] = instance
    result = api.diagnostics("PBIRS")
    assert result["result"] is False and "secret" not in str(result)


def test_metadata_blocked_preserves_independent_status(installed):
    installed[r"PBIRS\Setup", "RsConfigFilePath"] = r"\\remote\secret\rsreportserver.config"
    with patch.object(api._ops.os, "stat", side_effect=AssertionError) as probe:
        result = api.diagnostics("PBIRS")
        probe.assert_not_called()
    assert result["result"] is False and result["status"] == "stopped"
    assert "secret" not in str(result)


def test_budget_includes_non_logs_and_only_one_lookahead():
    from types import SimpleNamespace

    def entries():
        for name in ("unrelated", "secret.log"):
            yield SimpleNamespace(name=name)
        pytest.fail("overran limit")

    with patch.object(api._ops.os, "scandir") as scan:
        scan.return_value.__enter__.return_value = entries()
        assert api._ops._logs(LOGS, 1) == {
            "count": 0, "bytes": 0, "latest_mtime": None, "truncated": True
        }


@pytest.mark.parametrize("path", [
    r"\\remote\share\LogFiles", r"\\?\C:\LogFiles", r"C:\..\LogFiles", r"C:\aux\LogFiles",
    r"C:\dir:stream\LogFiles", r"C:\dir.\LogFiles", r"C:\other", r"C:LogFiles",
])
def test_invalid_path_before_drive_lookup(path):
    with pytest.raises(ValueError):
        local.fixed_path(path, "LogFiles")


def test_reject_mapped_drive_and_parent_junction_before_child():
    from unittest.mock import Mock

    disk = Mock(DRIVE_FIXED=3)
    disk.GetDriveType.return_value = 3
    disk.QueryDosDevice.return_value = r"\Device\Mup\remote"
    with patch.dict("sys.modules", win32file=disk):
        with pytest.raises(ValueError):
            local.fixed_path(LOGS, "LogFiles")
        disk.GetDriveType.assert_not_called()
        disk.QueryDosDevice.return_value = r"\Device\HarddiskVolume2"
        disk.GetFileAttributes.return_value = 0x400
        with pytest.raises(ValueError):
            local.fixed_path(LOGS, "LogFiles")
        disk.GetFileAttributes.assert_called_once_with(r"C:\Reports")
        disk.GetFileAttributes.return_value = 16
        assert local.fixed_path(LOGS, "LogFiles") == LOGS


@pytest.mark.parametrize("code", [1060, 5, None])
def test_local_scm_query_rights_and_error_classification(code):
    from unittest.mock import Mock

    service = "SQLServerReportingServices"
    scm = Mock(SC_MANAGER_CONNECT=1, SERVICE_QUERY_STATUS=4, error=OSError)
    scm.QueryServiceStatus.return_value = (0, 4)
    if code:
        exc = OSError("hidden")
        exc.winerror = code
        scm.OpenService.side_effect = exc
    with patch.dict("sys.modules", win32service=scm, pywintypes=None):
        if code == 5:
            with pytest.raises(OSError):
                local._service(service)
        else:
            assert local._service(service) == (None if code else "running")
    scm.OpenSCManager.assert_called_once_with(None, None, 1)
    scm.OpenService.assert_called_once_with(scm.OpenSCManager.return_value, service, 4)
    assert scm.CloseServiceHandle.call_count == (1 if code else 2)
