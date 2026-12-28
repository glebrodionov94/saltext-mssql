"""Unit tests for the SQL Server service state."""
from __future__ import annotations
from unittest.mock import Mock

import pytest

import saltext.mssql.states.win_mssql_service_mod as state

from saltext.mssql.modules import win_mssql_instance_mod as api


@pytest.fixture(autouse=True)
def loaded(monkeypatch):
    monkeypatch.setattr(state, "__salt__", {"win_mssql_instance.manage_service": api.manage_service}, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)


def test_stopped_requires_explicit_opt_in():
    result = state.stopped("MSSQLSERVER")
    assert result["result"] is False
    assert "allow_stop=True" in result["comment"]

def test_missing_scope_does_not_target_default_engine(monkeypatch):
    read = Mock(return_value={"result": True, "state": "stopped"})
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(api, "__salt__", {"win_mssql_windows.service_status": read}, raising=False)
    assert state.stopped("LAB", allow_stop=True)["result"] is False
    read.assert_not_called()


def test_stop_preview_apply_repeat(monkeypatch):
    read = Mock(side_effect=[{"result": True, "state": old} for old in ("running", "running", "stopped", "stopped")])
    control = Mock(return_value={"result": True, "output": ["stop"]})
    monkeypatch.setattr(state, "__opts__", {"test": True}, raising=False)
    monkeypatch.setattr(api, "__salt__", {"win_mssql_windows.service_status": read,
                                         "win_mssql_windows.service_control": control}, raising=False)
    args = dict(name="maintenance", instance_name="LAB", allow_stop=True)
    preview = state.stopped(**args)
    assert preview["result"] is None
    control.assert_not_called()
    state.__opts__["test"] = False
    applied = state.stopped(**args)
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    assert state.stopped(**args)["changes"] == {}
    control.assert_called_once_with("LAB", action="stop", timeout=60, confirm=True)


def test_running_is_idempotent(monkeypatch):
    monkeypatch.setattr(api, "__salt__", {
        "win_mssql_windows.service_status": lambda instance: {"result": True, "state": "running"},
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    result = state.running("MSSQLSERVER", instance_name="MSSQLSERVER")
    assert result["result"] is True
    assert result["changes"] == {}


@pytest.mark.parametrize("flag,timeout", [(None, 5), (0, 5), ("false", 5), (True, 4), (False, "5"), (False, True)])
def test_invalid_before_read(monkeypatch, flag, timeout):
    read = Mock()
    monkeypatch.setattr(state, "__opts__", {"test": flag}, raising=False)
    monkeypatch.setattr(api, "__salt__", {"win_mssql_windows.service_status": read}, raising=False)
    assert state.running(instance_name="LAB", timeout=timeout)["result"] is False
    read.assert_not_called()


@pytest.mark.parametrize("old,output,expected", [("unknown", [], False), ("start_pending", [], False),
                                              ("stopped", [], True), ("stopped", ["start"], True)])
def test_transition(monkeypatch, old, output, expected):
    read = Mock(side_effect=[{"result": True, "state": old}, {"result": True, "state": "running"}])
    control = Mock(return_value={"result": True, "output": output})
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(api, "__salt__", {"win_mssql_windows.service_status": read,
                                         "win_mssql_windows.service_control": control}, raising=False)
    ret = state.running("engine", instance_name="LAB")
    assert read.call_count == 1 + int(expected)
    read.assert_called_with("LAB")
    assert ret["name"] == "engine" and ret["result"] is expected
    assert bool(ret["changes"]) == bool(output)
    assert control.call_count == int(expected)


@pytest.mark.parametrize("failure", [ValueError("SECRET"), {"result": False, "error": "SECRET"}])
def test_private_service_failure(monkeypatch, failure):
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(api, "__salt__", {"win_mssql_windows.service_status": Mock(side_effect=[failure])}, raising=False)
    ret = state.running(instance_name="LAB")
    assert ret["result"] is False and "SECRET" not in str(ret)


def test_unverified_service_transition(monkeypatch):
    control = Mock(return_value={"result": True, "output": ["start"]})
    read = Mock(return_value={"result": True, "state": "stopped"})
    monkeypatch.setattr(api, "__salt__", {"win_mssql_windows.service_status": read,
                                         "win_mssql_windows.service_control": control}, raising=False)
    result = api.manage_service("LAB", "running", confirm=True)
    assert result["status"] == "uncertain" and not result["changes"]
    control.assert_called_once()
