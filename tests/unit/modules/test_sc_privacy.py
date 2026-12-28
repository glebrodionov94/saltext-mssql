"""Public service results must not expose sc.exe diagnostics."""

import sys
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_windows_mod as module


SERVICE = "MSSQL$TEST"
SECRET = "private-sc-sentinel"


def _response(state=None, rc=0):
    line = SECRET
    response = CompletedProcess([], rc, line + "-stdout", SECRET + "-stderr")
    response.state = state
    return response


@pytest.fixture
def sc(monkeypatch, caplog):
    monkeypatch.setattr(module, "require_windows", lambda: None)
    monkeypatch.setattr(
        module, "discover_instances", lambda: [{"name": "TEST", "service_name": SERVICE}]
    )
    run = Mock()
    monkeypatch.setattr(module.subprocess, "run", run)

    def query(service):
        response = run(["SCM", "query", service])
        if response.returncode:
            raise OSError(SECRET)
        return (0, response.state)

    scm = SimpleNamespace(SC_MANAGER_CONNECT=1, SERVICE_QUERY_STATUS=4,
                          OpenSCManager=lambda *args: "manager",
                          OpenService=lambda manager, service, flags: service,
                          QueryServiceStatus=query, CloseServiceHandle=lambda handle: None)
    monkeypatch.setitem(sys.modules, "win32service", scm)
    caplog.set_level("DEBUG", logger=module.__name__)
    yield run
    assert SECRET not in caplog.text


def test_status_exposes_only_numeric_scm_state(sc):
    sc.return_value = _response(4)
    assert module.service_status("TEST") == {
        "result": True, "service": SERVICE, "state_code": 4, "state": "running"
    }


@pytest.mark.parametrize("failure", [_response(rc=5), _response(4, rc=5), OSError(SECRET)])
def test_failed_query_is_private_and_blocks_control(sc, failure):
    sc.side_effect = [failure, failure]
    status = module.service_status("TEST")
    assert status["result"] is False
    assert status["error"] and SECRET not in repr(status)
    control = module.service_control("TEST", confirm=True)
    assert control["status"] == "failed" and control["error"]["message"] == status["error"]
    assert SECRET not in repr(control)
    assert [call.args[0] for call in sc.call_args_list] == [["SCM", "query", SERVICE]] * 2


@pytest.mark.parametrize(
    "action, responses, commands",
    [
        ("restart", [4, None, 1, None, 4], ["query", "stop", "query", "start", "query"]),
        ("start", [4], ["query"]),
        ("stop", [4, None, 1], ["query", "stop", "query"]),
    ],
)
def test_control_only_reports_safe_actions(sc, action, responses, commands):
    sc.side_effect = [_response(code) for code in responses]
    result = module.service_control("TEST", action=action, confirm=True)
    assert SECRET not in repr(result)
    assert result["status"] == ("noop" if action == "start" else "applied")
    assert bool(result["changes"]) == (action != "start")
    assert {k: result[k] for k in ("result", "service", "action", "output")} == {
        "result": True,
        "service": SERVICE,
        "action": action,
        "output": [command for command in commands if command != "query"],
    }
    assert [call.args[0] for call in sc.call_args_list] == [
        ["SCM" if command == "query" else "sc.exe", command, SERVICE] for command in commands
    ]


@pytest.mark.parametrize("failure", [_response(rc=5), OSError(SECRET)])
def test_failed_stop_is_private_and_aborts_restart(sc, failure):
    sc.side_effect = [_response(4), failure, _response(4)]
    result = module.service_control("TEST", action="restart", confirm=True)
    assert result["result"] is False
    assert result["error"] and SECRET not in repr(result)
    assert [call.args[0][1] for call in sc.call_args_list if call.args[0][1] != "query"] == ["stop"]


@pytest.mark.parametrize("confirm, action", [(1, "start"), ("True", "stop"), (True, "delete")])
def test_control_guards_run_before_sc(sc, confirm, action):
    result = module.service_control("TEST", action=action, confirm=confirm)
    assert result["result"] is False
    sc.assert_not_called()

@pytest.mark.parametrize("code", [None, 0, 2, 3, 5, 6, 7, 8])
def test_unsafe_initial_state_blocks_commands(sc, code):
    sc.return_value = _response(code)
    assert module.service_status("TEST")["result"] is False
    assert module.service_control("TEST", confirm=True)["result"] is False
    assert all(call.args[0][1] == "query" for call in sc.call_args_list)


def test_restart_failure_keeps_verified_stop(sc):
    sc.side_effect = [_response(4), _response(), _response(1), _response(rc=5), _response(4)]
    result = module.service_control("TEST", confirm=True)
    assert result["result"] is False
    assert result["confirmed"] == ["stop"]
    assert result["status"] == "partial" and result["changes"] == {"state": {"old": "running", "new": "stopped"}}
    assert SECRET not in repr(result)



def test_restart_timeout_after_verified_stop(sc, monkeypatch):
    clock = iter([0, 0, 1, 2])
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    sc.side_effect = [_response(4), _response(), _response(1), _response(), _response(2)]
    result = module.service_control("TEST", confirm=True, timeout=2)
    assert result["result"] is False and "timed out" in result["error"]["message"]
    assert result["confirmed"] == ["stop"] and result["output"] == ["stop", "start"]


def test_pending_after_command_waits_without_replay(sc, monkeypatch):
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None))
    sc.side_effect = [_response(1), _response(), _response(2), _response(4)]
    result = module.service_control("TEST", action="start", confirm=True)
    assert result["result"] is True and result["output"] == ["start"]
    assert [call.args[0][1] for call in sc.call_args_list] == ["query", "start", "query", "query"]


def test_service_interop_repeat_is_read_only(sc, monkeypatch):
    from saltext.mssql.states import win_mssql_service_mod as state

    monkeypatch.setattr(state, "__opts__", {"test": False}, raising=False)
    from saltext.mssql.modules import win_mssql_instance_mod as instance
    monkeypatch.setattr(state, "__salt__", {"win_mssql_instance.manage_service": instance.manage_service}, raising=False)
    monkeypatch.setattr(instance, "__salt__", {
        "win_mssql_windows.service_status": module.service_status,
        "win_mssql_windows.service_control": module.service_control,
    }, raising=False)
    sc.side_effect = [_response(code) for code in (1, 1, None, 4, 4, 4, 4)]
    applied = state.running("label", instance_name="TEST")
    assert applied["result"] is True and applied["changes"]["runtime_state"]["new"] == "running"
    repeat = state.running("label", instance_name="TEST")
    assert repeat["result"] is True and repeat["changes"] == {}
    assert module.service_control("TEST", action="start", confirm=True)["status"] == "noop"
    assert [call.args[0][1] for call in sc.call_args_list if call.args[0][1] != "query"] == ["start"]
