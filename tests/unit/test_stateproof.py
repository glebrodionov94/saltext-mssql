"""Offline Salt state boundary checks with execution function doubles."""

from unittest.mock import Mock

import pytest

from saltext.mssql.states import win_mssql_database_state_mod as database
from saltext.mssql.utils import _instance_operation, _operation


@pytest.mark.parametrize("bad", [None, 0, 1, "", "false", [], {}])
def test_invalid_test_option_never_authorizes_instance_call(bad):
    manage = Mock(return_value={"result": True})
    ret = _instance_operation.apply("lab", manage, {"test": bad})
    manage.assert_not_called()
    assert ret["result"] is False
    assert ret["changes"] == {}
    assert "test" in ret["comment"]


@pytest.fixture(params=["instance", "database"])
def invoke(request, monkeypatch):
    def call(preview, response):
        manage = Mock(return_value=response)
        opts = {"test": preview}
        if request.param == "instance":
            ret = _instance_operation.apply("lab", manage, opts)
        else:
            monkeypatch.setattr(database, "__opts__", opts, raising=False)
            monkeypatch.setattr(
                database, "__salt__", {"win_mssql_database_state.manage": manage}, raising=False
            )
            ret = database.online("lab")
        manage.assert_called_once()
        assert manage.call_args.kwargs["confirm"] is not preview
        assert manage.call_args.kwargs["test"] is preview
        return ret

    return call


@pytest.mark.parametrize(
    "status, changes",
    [(1, {}), ("false", {}), (None, {"planned": True}), (True, []), (True, None)],
)
def test_malformed_apply_response_fails_closed(invoke, status, changes):
    ret = invoke(False, {"result": status, "changes": changes, "comment": "verified"})
    assert ret["result"] is False
    assert ret["changes"] == {}
    assert "verified" not in ret["comment"]


@pytest.mark.parametrize("preview", [False, True])
def test_failure_reports_only_apply_progress(invoke, preview):
    changes = {"completed": ["step 1"]}
    response = _operation.outcome("failed" if preview else "partial", "Verification failed",
                                  {} if preview else changes)
    ret = invoke(preview, response)
    assert ret == {
        "name": "lab",
        "result": False,
        "comment": "Verification failed",
        "changes": {} if preview else changes,
    }
    assert response["changes"] == ({} if preview else {"completed": ["step 1"]})


@pytest.mark.parametrize("changes", [{}, {"state": {"old": "OFFLINE", "new": "ONLINE"}}])
def test_preview_success_is_pending_only_for_changes(invoke, changes):
    response = _operation.outcome("planned" if changes else "noop", "Checked", changes)
    ret = invoke(True, response)
    assert ret["result"] is (None if changes else True)
    assert ret["changes"] == changes
    assert response["result"] is True