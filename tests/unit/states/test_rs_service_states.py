"""Report service states never schedule a restart."""

from unittest.mock import Mock

import pytest

from saltext.mssql.states import win_mssql_rs_ops_mod as state


@pytest.mark.parametrize("status", ["running", "stopped"])
def test_states_forward_preview_and_return_noop(monkeypatch, status):
    call = Mock(return_value={"result": True, "status": "planned", "changes": {}, "plan": {"status": {}}, "comment": "plan"})
    monkeypatch.setattr(state, "__salt__", {}, raising=False)
    assert state.__virtual__()[0] is False
    monkeypatch.setattr(state, "__salt__", {"win_mssql_rs_ops.service": call})
    assert state.__virtual__() == "win_mssql_rs_ops"
    monkeypatch.setattr(state, "__opts__", {"test": True}, raising=False)
    manage = getattr(state, status)
    args = {"confirm": True} if status == "stopped" else {}
    result = manage("PBIRS", timeout=8, **args)
    assert result == dict(name="PBIRS", result=None, changes={"status": {}}, comment="plan")
    call.assert_called_once_with("PBIRS", status, timeout=8, test=True, confirm=bool(args))
    state.__opts__["test"] = False
    call.return_value = {"status": "noop", "result": True, "changes": {}, "comment": "unchanged"}
    assert manage("PBIRS", **args) == dict(name="PBIRS", result=True, changes={}, comment="unchanged")
    call.side_effect = PermissionError("secret")
    ret = manage("PBIRS", **args)
    assert ret["result"] is False and "secret" not in str(ret)
    assert not hasattr(state, "restart")


def test_web_preview_forwarded(monkeypatch):
    call = Mock(return_value={"result": True, "status": "planned", "changes": {}, "plan": {"web_enabled": {}}, "comment": "plan"})
    monkeypatch.setattr(state, "__salt__", {"win_mssql_rs_ops.web_service": call}, raising=False)
    monkeypatch.setattr(state, "__opts__", {"test": True}, raising=False)
    assert state.web_service("SSRS", False, confirm=True)["result"] is None
    call.assert_called_once_with("SSRS", False, confirm=True, test=True)
