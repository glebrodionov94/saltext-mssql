"""State dispatch through the public execution provider."""

from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("test, status", [(True, None), (False, True)])
def test_dispatch(monkeypatch, test, status):
    from saltext.mssql.states import win_mssql_agent_mail_mod as state

    provider = Mock(return_value={"result": status, "changes": {"enabled": True},
                                  "restart_required": True, "comment": "Restart SQL Server Agent"})
    monkeypatch.setattr(state, "__salt__", {"win_mssql_agent_mail.manage": provider}, raising=False)
    monkeypatch.setattr(state, "__opts__", {"test": test}, raising=False)
    assert state.__virtual__() == "win_mssql_agent_mail"
    ret = state.managed("label", profile_name="Ops", instance_name="DEV", save_in_sent_folder=False)
    assert ret["name"] == "label" and ret["result"] is status and ret["restart_required"]
    provider.assert_called_once_with(enabled=True, profile_name="Ops", instance_name="DEV",
                                     save_in_sent_folder=False, test=test, confirm=not test)
