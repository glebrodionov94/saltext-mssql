"""Guarded login language state contract."""

from importlib import import_module
from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _operation


SID = "0x00112233445566778899AABBCCDDEEFF"
CHANGE = {"default_language": {"old": "us_english", "new": "Deutsch"}}


@pytest.mark.parametrize("preview, changes, expected", [
    (True, CHANGE, None), (False, CHANGE, True), (True, {}, True), (False, {}, True),
])
def test_language_state(monkeypatch, preview, changes, expected):
    state = import_module("saltext.mssql.states.win_mssql_identity_mod")
    status = ("planned" if preview else "applied") if changes else "noop"
    manage = Mock(return_value=_operation.outcome(status, "language", changes))
    monkeypatch.setattr(state, "__salt__", {"win_mssql_identity.manage_language": manage},
                        raising=False)
    monkeypatch.setattr(state, "__opts__", {"test": preview}, raising=False)
    assert state.__virtual__() == "win_mssql_identity"
    result = state.language("app", "Deutsch", SID, instance_name="LAB", allow_change=True)
    assert result["result"] is expected and result["changes"] == changes
    manage.assert_called_once_with(name="app", language="Deutsch", expected_sid=SID,
                                   instance_name="LAB", test=preview, confirm=not preview)


@pytest.mark.parametrize("flag", [False, None, "true", 1])
def test_state_requires_explicit_consent(monkeypatch, flag):
    state = import_module("saltext.mssql.states.win_mssql_identity_mod")
    manage = Mock()
    monkeypatch.setattr(state, "__salt__", {"win_mssql_identity.manage_language": manage},
                        raising=False)
    monkeypatch.setattr(state, "__opts__", {"test": False}, raising=False)
    result = state.language("app", "Deutsch", SID, allow_change=flag)
    assert result["result"] is False and not result["changes"]
    manage.assert_not_called()


def test_state_propagates_refusal(monkeypatch):
    state = import_module("saltext.mssql.states.win_mssql_identity_mod")
    manage = Mock(return_value=_operation.outcome("failed", "SID mismatch"))
    monkeypatch.setattr(state, "__salt__", {"win_mssql_identity.manage_language": manage},
                        raising=False)
    monkeypatch.setattr(state, "__opts__", {"test": True}, raising=False)
    result = state.language("app", "Deutsch", SID, allow_change=True)
    assert result == {"name": "app", "result": False, "changes": {}, "comment": "SID mismatch"}
