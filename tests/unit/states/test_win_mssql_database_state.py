"""Salt wiring for local database ONLINE/OFFLINE transitions."""

import re
from pathlib import Path
from unittest.mock import Mock

from saltext.mssql.utils._operation import outcome

import pytest
import salt.config
import salt.state
import salt.utils.yaml

from saltext.mssql.modules import win_mssql_database_state_mod as api
from saltext.mssql.states import win_mssql_database_state_mod as state


@pytest.fixture
def manage(monkeypatch):
    function = Mock()
    monkeypatch.setattr(state, "__salt__", {"win_mssql_database_state.manage": function}, raising=False)
    monkeypatch.setattr(state, "__opts__", {"test": False}, raising=False)
    return function


def test_virtual(manage, monkeypatch):
    assert state.__virtual__() == "win_mssql_database_state"
    monkeypatch.setattr(api, "is_windows", lambda: True)
    assert api.__virtual__() == state.__virtual__()
    monkeypatch.setattr(api, "is_windows", lambda: False)
    assert api.__virtual__()[0] is False
    state.__salt__.clear()
    assert state.__virtual__()[0] is False


@pytest.mark.parametrize("test", [True, False])
@pytest.mark.parametrize("desired", ["ONLINE", "OFFLINE"])
def test_forward_plan_and_noop(manage, desired, test):
    state.__opts__["test"] = test
    offline = desired == "OFFLINE"
    options = {"allow_offline": True} if offline else {}
    function = state.offline if offline else state.online
    changes = {"state": {"old": "ONLINE" if offline else "OFFLINE", "new": desired}}
    manage.return_value = outcome("planned" if test else "applied", "plan", changes)
    assert function("Sales", instance_name="ERP", **options) == dict(name="Sales", result=None if test else True, changes=changes, comment="plan")
    manage.assert_called_once_with(name="Sales", desired=desired, instance_name="ERP",
                                   test=test, confirm=not test, allow_offline=offline)
    manage.return_value = outcome("noop", "matches")
    assert function("Sales", **options) == dict(name="Sales", result=True, changes={}, comment="matches")


@pytest.mark.parametrize("bad", [1, 0, "true", "false", None, []])
def test_state_literal_guards(manage, bad):
    assert state.offline("Sales")["result"] is False
    assert state.offline("Sales", allow_offline=bad)["result"] is False
    state.__opts__["test"] = bad
    assert state.online("Sales")["result"] is False
    manage.assert_not_called()


def test_state_failure(manage):
    manage.return_value = outcome("failed", "busy")
    assert state.offline("Sales", allow_offline=True) == dict(name="Sales", result=False, changes={}, comment="busy")
    manage.side_effect = RuntimeError("credential-sentinel")
    ret = state.online("Sales")
    assert ret["result"] is False and ret["changes"] == {}
    assert "credential-sentinel" not in repr(ret)


def test_documented_examples_compile_offline():
    path = Path(__file__).resolve().parents[3] / "docs/topics/database-state.md"
    examples = re.findall(r"```yaml\n(.*?)```", path.read_text(encoding="utf-8"), re.S)
    assert len(examples) == 2
    for text, action in zip(examples, ("offline", "online")):
        compiler = salt.state.Compiler(salt.config.DEFAULT_MINION_OPTS.copy(), {})
        high = compiler.pad_funcs(salt.utils.yaml.safe_load(text))
        assert not compiler.verify_high(high)
        compiled = compiler.compile_high_data(high)
        chunks, errors = (compiled, []) if isinstance(compiled, list) else compiled
        assert not errors and len(chunks) == 1
        chunk = chunks[0]
        assert chunk["state"] == "win_mssql_database_state" and chunk["fun"] == action
        assert chunk["instance_name"] == "MSSQLSERVER" and chunk["name"] == "Sales"
        assert chunk.get("allow_offline", False) is (action == "offline")
