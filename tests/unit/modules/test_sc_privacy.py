"""Public service results must not expose sc.exe diagnostics."""

from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_windows_mod as module


SERVICE = "MSSQL$TEST"
SECRET = "private-sc-sentinel"


def _response(state=None, rc=0):
    line = f"STATE : {state}\n" if state is not None else ""
    return CompletedProcess([], rc, line + SECRET + "-stdout", SECRET + "-stderr")


@pytest.fixture
def sc(monkeypatch, caplog):
    monkeypatch.setattr(module, "require_windows", lambda: None)
    monkeypatch.setattr(
        module, "discover_instances", lambda: [{"name": "TEST", "service_name": SERVICE}]
    )
    run = Mock()
    monkeypatch.setattr(module.subprocess, "run", run)
    caplog.set_level("DEBUG", logger=module.__name__)
    yield run
    assert SECRET not in caplog.text


def test_status_exposes_only_parsed_state(sc):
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
    assert module.service_control("TEST", confirm=True) == status
    assert [call.args[0] for call in sc.call_args_list] == [["sc.exe", "query", SERVICE]] * 2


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
    assert result == {
        "result": True,
        "service": SERVICE,
        "action": action,
        "output": [command for command in commands if command != "query"],
    }
    assert [call.args[0] for call in sc.call_args_list] == [
        ["sc.exe", command, SERVICE] for command in commands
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
