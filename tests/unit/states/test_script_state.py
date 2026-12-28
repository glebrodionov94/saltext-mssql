"""Exercise the Salt state contract with recording execution functions."""

from importlib import import_module
from importlib.util import find_spec
from unittest.mock import Mock

import pytest

MODULE = "saltext.mssql.states.win_mssql_script_mod"
OPTIONS = dict(database="Reports", test_sql="SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?",
               set_sql="INSERT INTO dbo.Markers (id) VALUES (?)", test_parameters=[7],
               set_parameters=[7])


def test_state_loader(monkeypatch):
    assert find_spec(MODULE) is not None, "Missing win_mssql_script state"
    module = import_module(MODULE)
    monkeypatch.setattr(module, "__salt__", {}, raising=False)
    assert module.__virtual__()[0] is False
    module.__salt__["win_mssql_script.apply"] = Mock()
    assert module.__virtual__() == "win_mssql_script"


@pytest.fixture
def state(monkeypatch):
    module = import_module(MODULE)
    apply = Mock()
    monkeypatch.setattr(module, "__salt__", {"win_mssql_script.apply": apply}, raising=False)
    monkeypatch.setattr(module, "__opts__", {"test": False}, raising=False)
    return module, apply


@pytest.mark.parametrize("test,changed,expected", [
    (True, True, None), (True, False, True), (False, True, True), (False, False, True),
])
def test_preview_and_noop(state, test, changed, expected):
    module, apply = state
    module.__opts__["test"] = test
    changes = {"compliant": {"old": False, "new": True}} if changed else {}
    apply.return_value = dict(result=True, comment="marker", changes={} if test and changed else changes,
                              status=("planned" if test else "applied") if changed else "noop")
    if changed and test:
        apply.return_value["plan"] = changes
    result = module.applied("marker", confirm=not test, **OPTIONS)
    assert result["name"] == "marker" and result["result"] is expected
    assert result["changes"] == changes and result["comment"]
    apply.assert_called_once_with(**OPTIONS, instance_name="MSSQLSERVER", timeout=5,
                                  statement_timeout=30, test=test, confirm=not test)


@pytest.mark.parametrize("options", [{}, {"confirm": "True"}, {"confirm": 1}, {"confirm": None}])
def test_explicit_consent_required(state, options):
    module, apply = state
    assert module.applied("marker", **OPTIONS, **options)["result"] is False
    apply.assert_not_called()


def test_failure_sanitized(state):
    module, apply = state
    apply.side_effect = [RuntimeError("sentinel"), dict(result=False, status="uncertain", comment="sentinel",
                         error=dict(code="VerificationError"), changes={}, set_executed=True)]
    for index in range(2):
        result = module.applied("marker", **OPTIONS, confirm=True)
        assert result["result"] is False and "sentinel" not in str(result)
        assert result["changes"] == {}
        if index:
            assert "uncertain" in result["comment"]


@pytest.mark.parametrize("changes", [
    None, [], "sentinel", {"sql": "sentinel"},
    {"compliant": {"old": 0, "new": 1}},
    {"compliant": {"old": False, "new": True, "debug": "sentinel"}},
])
@pytest.mark.parametrize("preview", [True, False])
def test_invalid_changes_never_reach_state_output(state, changes, preview):
    module, apply = state
    module.__opts__["test"] = preview
    apply.return_value = dict(result=True, status="planned" if preview else "applied",
                              changes={} if preview else changes, comment="sentinel")
    if preview:
        apply.return_value["plan"] = changes
    result = module.applied("marker", confirm=True, **OPTIONS)
    assert result["result"] is False and result["changes"] == {}
    assert "sentinel" not in repr(result)


def test_preview_never_claims_an_executed_write(state):
    module, apply = state
    module.__opts__["test"] = True
    apply.return_value = {"result": False, "error_type": "VerificationError"}
    result = module.applied("marker", **OPTIONS)
    assert result["result"] is False and result["changes"] == {}
    assert "completed" not in result["comment"]



@pytest.mark.parametrize("result,changes", [(0, {"set_executed": True}), (False, {}),
                                            (False, {"set_executed": 1})])
def test_verification_failure_requires_explicit_evidence(state, result, changes):
    module, apply = state
    apply.return_value = {"result": result, "error_type": "VerificationError", "changes": changes}
    ret = module.applied("marker", confirm=True, **OPTIONS)
    assert ret["result"] is False and ret["changes"] == {}
    assert "completed" not in ret["comment"]


def test_rolled_back_statement_does_not_trigger_onchanges(state):
    module, apply = state
    apply.return_value = dict(result=False, status="failed", comment="sentinel", set_executed=True,
                              error=dict(code="VerificationError"), changes={})
    result = module.applied("marker", confirm=True, **OPTIONS)
    assert result["result"] is False and result["changes"] == {}
    assert "rollback" in result["comment"]
