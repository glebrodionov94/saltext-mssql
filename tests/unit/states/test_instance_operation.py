"""Instance state dispatch, privacy and cross-loader account contract."""

from unittest.mock import Mock

import pytest

from saltext.mssql.states import win_mssql_service_account_mod as account
from saltext.mssql.utils import _instance_operation, _operation


@pytest.mark.parametrize("test", [True, False])
def test_service_account_status(monkeypatch, test):
    delta = {"account": {"old": "old", "new": "new"}}
    reply = _operation.outcome("planned" if test else "applied", "Account change", delta,
                               restart_required=True, restart_pending=None)
    execute = Mock(return_value=reply)
    monkeypatch.setattr(account, "__opts__", {"test": test}, raising=False)
    monkeypatch.setattr(account, "__salt__", {"win_mssql_host.manage_service_account": execute}, raising=False)
    result = account.managed("DatabaseEngine", "new", instance_name="ERP", password_profile="reference")
    execute.assert_called_once_with(service_type="DatabaseEngine", account="new", instance_name="ERP",
                                    password_profile="reference", force=False, test=test, confirm=not test)
    assert result["result"] is (None if test else True)
    assert result["changes"] == delta
    assert result["restart_required"] and result["restart_pending"] is None


@pytest.mark.parametrize("test", [True, False])
def test_reject_contradictory_receipt(test):
    reply = _operation.outcome("applied" if test else "planned", "SECRET", {"value": 4},
                               activation={"unexpected": "SECRET"}, restart_required=True)
    result = _instance_operation.apply("label", Mock(return_value=reply), {"test": test})
    assert result["result"] is False and not result["changes"]
    assert "SECRET" not in repr(result) and "restart_required" not in result


def test_provider_error_private():
    result = _instance_operation.apply("label", Mock(side_effect=RuntimeError("SECRET")), {})
    assert result["result"] is False and "SECRET" not in repr(result)
