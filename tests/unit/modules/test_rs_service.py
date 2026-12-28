"""Local SCM and CIM doubles only; never contact an installed report server."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_rs_ops_mod as api
from saltext.mssql.utils import _rs_ops_provider as local


@pytest.fixture
def scm(monkeypatch):
    s = SimpleNamespace(
        SC_MANAGER_CONNECT=1,
        SERVICE_QUERY_STATUS=4,
        SERVICE_QUERY_CONFIG=1,
        SERVICE_ENUMERATE_DEPENDENTS=8,
        SERVICE_START=16,
        SERVICE_STOP=32,
        SERVICE_CONTROL_STOP=1,
        SERVICE_ACCEPT_STOP=1,
        SERVICE_ACTIVE=1,
        SERVICE_DISABLED=4,
        SERVICE_WIN32_OWN_PROCESS=16,
        current=1,
        writes=[],
        deps=[],
        active=[],
        startup=2,
        accepts=1,
        OpenSCManager=Mock(return_value="local"),
        CloseServiceHandle=Mock(),
        OpenService=Mock(side_effect=lambda manager, name, rights: name),
    )
    s.QueryServiceStatus = Mock(side_effect=lambda handle: (16, s.current, s.accepts, 0, 0, 0, 0))
    s.QueryServiceConfig = Mock(side_effect=lambda handle: (16, s.startup, 0, "", "", 0, s.deps))
    s.EnumDependentServices = Mock(side_effect=lambda handle, flag: s.active)

    def write(handle, status):
        s.writes.append((handle, status))
        s.current = status

    s.StartService = Mock(side_effect=lambda handle, args: write(handle, 4))
    s.ControlService = Mock(side_effect=lambda handle, code: write(handle, 1))
    monkeypatch.setitem(sys.modules, "win32service", s)
    monkeypatch.setattr(local, "require_windows", lambda: None)
    monkeypatch.setattr(
        local, "value", lambda key, field: "15.0.1" if field == "CurrentVersion" else field
    )
    return s


@pytest.mark.parametrize(
    "name,service", [("ssrs", "SQLServerReportingServices"), ("PBIRS", "PowerBIReportServer")]
)
def test_preview_start_readback_and_repeat(scm, name, service):
    plan = api.service(name, "running", test=True)
    assert plan["result"] is True and plan["changes"] == {} and plan["status"] == "planned" and not scm.writes
    assert plan["plan"] == {"status": {"old": "stopped", "new": "running"}}
    assert api.service(name, "running")["changes"] == plan["plan"]
    repeat = api.service(name, "running")
    assert repeat["result"] is True and not repeat["changes"]
    assert scm.writes == [(service, 4)]
    scm.OpenSCManager.assert_called_with(None, None, 1)


def test_guarded_stop_and_repeat(scm):
    scm.current = 4
    assert api.service("SSRS", "stopped")["result"] is False
    assert api.service("SSRS", "stopped", confirm=True, test=True)["status"] == "planned"
    assert not scm.writes
    assert api.service("SSRS", "stopped", confirm=True)["result"] is True
    assert not api.service("SSRS", "stopped", confirm=True)["changes"]
    assert scm.writes == [("SQLServerReportingServices", 1)]
    scm.ControlService.assert_called_once_with("SQLServerReportingServices", 1)


@pytest.mark.parametrize("field,value", [("active", ["secret"]), ("accepts", 0), ("current", 7)])
def test_stop_refuses_unsafe_target(scm, field, value):
    scm.current = 4
    setattr(scm, field, value)
    result = api.service("PBIRS", "stopped", confirm=True)
    assert result["result"] is False and not scm.writes and "secret" not in str(result)


@pytest.mark.parametrize("deps,startup", [(["secret"], 2), (["+group"], 2), ([], 4)])
def test_no_implicit_dependency_start_or_enable(scm, deps, startup):
    scm.deps, scm.startup = deps, startup
    result = api.service("SSRS", "running")
    assert result["result"] is False and not scm.writes and "secret" not in str(result)


def test_running_dependency_is_queried_only(scm):
    scm.deps = ["RPCSS"]
    scm.QueryServiceStatus.side_effect = lambda h: (16, 4 if h == "RPCSS" else scm.current, 1)
    assert api.service("SSRS", "running")["result"] is True
    scm.OpenService.assert_any_call("local", "RPCSS", 4)
    assert scm.writes == [("SQLServerReportingServices", 4)]


@pytest.mark.parametrize(
    "bad",
    [
        dict(confirm=1),
        dict(test="False"),
        dict(timeout=True),
        dict(timeout=301),
        dict(timeout=0),
        dict(timeout=1.5),
    ],
)
def test_bad_options_never_open_scm(scm, bad):
    assert api.service("SSRS", "running", **bad)["result"] is False
    scm.OpenSCManager.assert_not_called()


def test_sanitized_failure_after_write_attempt(scm):
    scm.StartService.side_effect = RuntimeError("secret")
    result = api.service("PBIRS", "running")
    assert result["result"] is False and "secret" not in str(result)
    assert result["status"] == "uncertain" and result["error"]["retryable"] is False
    assert result["changes"] == {} and "inspect" in result["comment"].lower()
    scm.StartService.assert_called_once()


def test_timeout_never_replays_start(scm, monkeypatch):
    clock = Mock()
    clock.monotonic.return_value = 0
    clock.sleep.side_effect = lambda seconds: setattr(clock.monotonic, "return_value", 1)
    monkeypatch.setattr(api._service, "time", clock)
    scm.StartService.side_effect = lambda *args: setattr(scm, "current", 2)
    assert api.service("PBIRS", "running", timeout=1)["result"] is False
    scm.StartService.assert_called_once()
    clock.sleep.assert_called_once()


def test_restart_only_running_with_explicit_consent(scm):
    assert api.restart("PBIRS", confirm=True)["result"] is False
    scm.current = 4
    assert api.restart("PBIRS")["result"] is False
    assert api.service("PBIRS", "restart", confirm=True)["result"] is False
    assert api.restart("PBIRS", confirm=True, test=True)["status"] == "planned"
    assert not scm.writes
    result = api.restart("PBIRS", confirm=True)
    assert result["result"] is True and result["changes"] == {"restart": True}
    assert scm.writes == [("PowerBIReportServer", 1), ("PowerBIReportServer", 4)]
    scm.OpenService.assert_called_with("local", "PowerBIReportServer", 61)


def test_restart_preflights_start_rights_before_stop(scm):
    scm.current = 4
    scm.OpenService.side_effect = ["registered", PermissionError("secret")]
    result = api.restart("SSRS", confirm=True)
    assert result["result"] is False and "secret" not in str(result) and not scm.writes


def test_restart_requires_stopped_readback(scm):
    scm.current = 4
    scm.ControlService.side_effect = None
    assert api.restart("SSRS", confirm=True)["result"] is False
    scm.ControlService.assert_called_once()
    scm.StartService.assert_not_called()


def test_restart_rechecks_dependencies_before_start(scm):
    scm.current = 4
    scm.QueryServiceConfig.side_effect = [(16, 2, 0, "", "", 0, []), (16, 4, 0, "", "", 0, [])]
    result = api.restart("SSRS", confirm=True)
    assert result["status"] == "partial" and result["result"] is False and "stopped" in result["comment"]
    assert result["changes"] == {"status": {"old": "running", "new": "stopped"}}
    assert scm.writes == [("SQLServerReportingServices", 1)]


def test_bound_registration_required(scm, monkeypatch):
    monkeypatch.setattr(local, "value", lambda key, field: "secret")
    for name in ("SSRS", "PBIRS", "secret", "\\\\server", None):
        result = api.service(name, "running")
        assert result["result"] is False and "secret" not in str(result)
    assert not scm.writes


@pytest.mark.parametrize("desired", [True, False])
def test_web_preserves_running_service_and_repeats(scm, monkeypatch, desired):
    scm.current = 4
    provider = api._service
    read = Mock(side_effect=[not desired, not desired, desired, desired])
    change = Mock()
    monkeypatch.setattr(provider, "_web_status", read)
    monkeypatch.setattr(provider, "_set_web", change)
    preview = api.web_service("PBIRS", desired, confirm=True, test=True)
    assert preview["status"] == "planned" and not change.called
    result = api.web_service("PBIRS", desired, confirm=True)
    assert result["result"] is True and result["changes"] == preview["plan"]
    assert result["changes"] == {"web_enabled": {"old": not desired, "new": desired}}
    assert not api.web_service("PBIRS", desired, confirm=True)["changes"]
    change.assert_called_once_with("PBIRS", desired)
    assert not scm.writes


def test_no_web_call_on_stopped_or_no_consent(scm, monkeypatch):
    read = Mock(side_effect=AssertionError("no read"))
    monkeypatch.setattr(api._service, "_web_status", read)
    assert api.web_service("SSRS", True, confirm=True)["result"] is False
    scm.current = 4
    for kwargs in (
        dict(enabled=1, confirm=True),
        dict(enabled=True),
        dict(enabled=False, confirm=1),
    ):
        assert api.web_service("SSRS", **kwargs)["result"] is False
    read.assert_not_called()
    assert not scm.writes


@pytest.mark.parametrize("failure", ["denied", "readback", "changed", "invalid"])
def test_web_readback_and_refusal(scm, monkeypatch, failure):
    scm.current = 4
    read = Mock(side_effect=[None if failure == "invalid" else False, failure != "readback"])
    change = Mock()
    if failure == "denied":
        change.side_effect = PermissionError("secret")
    if failure == "changed":
        change.side_effect = lambda *args: setattr(scm, "current", 1)
    monkeypatch.setattr(api._service, "_web_status", read)
    monkeypatch.setattr(api._service, "_set_web", change)
    result = api.web_service("SSRS", True, confirm=True)
    assert result["result"] is False and "secret" not in str(result)
    assert change.call_count == (0 if failure == "invalid" else 1)
    assert not scm.writes


def test_local_cim_contract_and_no_setter_in_preview(scm, monkeypatch):
    import json

    provider = api._service
    scm.current = 4
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setattr(provider.cim, "require_windows", lambda: None)
    process = Mock(
        side_effect=[Mock(stdout=b"false"), Mock(stdout=b"false"), None, Mock(stdout=b"true")]
    )
    monkeypatch.setattr(provider.subprocess, "run", process)
    assert api.web_service("ssrs", True, confirm=True, test=True)["status"] == "planned"
    assert process.call_count == 1
    assert api.web_service("ssrs", True, confirm=True)["result"] is True
    assert process.call_count == 4
    for index, call in enumerate(process.call_args_list):
        script = call.args[0][-1]
        payload = json.loads(call.kwargs["input"])
        assert payload["product"] == "SSRS"
        assert call.kwargs["timeout"] == 45 and call.kwargs["check"] is True
        assert "-ComputerName" not in script and "-CimSession" not in script
        if index == 2:
            assert payload["enabled"] is True
            assert "-MethodName SetServiceState" in script and "$r.HRESULT" in script
            assert "EnableWindowsService = $c.IsWindowsServiceEnabled" in script
            assert "EnableWebService = $request.enabled" in script
        else:
            assert "Invoke-CimMethod" not in script
    assert not scm.writes


def test_deadline_shared_between_stop_and_start(scm, monkeypatch):
    clock = Mock()
    clock.monotonic.return_value = 0
    monkeypatch.setattr(api._service, "time", clock)
    scm.current = 4

    def stop(handle, code):
        scm.current = 1
        clock.monotonic.return_value = 1

    scm.ControlService.side_effect = stop
    result = api.restart("PBIRS", confirm=True, timeout=1)
    assert result["result"] is False
    scm.ControlService.assert_called_once()
    scm.StartService.assert_not_called()
