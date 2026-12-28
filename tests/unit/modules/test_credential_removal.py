"""Credential deletion guards using local doubles only."""

from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_backup_mod as api
from saltext.mssql.states import win_mssql_backup_mod as state
from tests.unit.modules.test_native_credentials import DROP, ITEM, NAME, ROW, SECRET
from saltext.mssql.utils import _operation


@pytest.mark.parametrize("exists", [None, 0, False, True])
def test_absence_requires_boolean_and_respects_race(monkeypatch, exists):
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    observed = iter([dict(result=True, exists=exists, item=ITEM if exists else None),
                     dict(result=True, exists=False, item=None)])
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_backup.credential_info": lambda *_a, **_kw: next(observed),
        "win_mssql_backup.drop_credential": lambda *_a, **_kw: _operation.outcome(
            "noop", "absent", credential_name=NAME),
    }, raising=False)
    ret = state.credential_absent(NAME, allow_drop=True)
    assert ret["result"] is (type(exists) is bool) and not ret["changes"]


@pytest.mark.parametrize("case", ["hidden", "wrong_name", "wrong_identity", "readback",
                                  "failure", "success", "absent", "null"])
def test_drop_scope(monkeypatch, case):
    conn = Mock()
    conn.cursor.return_value.nextset.return_value = False
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", Mock(return_value=conn))
    row = dict(ROW, admin=int(case != "hidden"))
    absent = dict(admin=1, name=None, credential_identity=None)
    if case == "wrong_name":
        row["name"] = NAME.upper()
    if case == "wrong_identity":
        row["credential_identity"] = "foreign"
    if case == "absent":
        row = absent
    after = RuntimeError(SECRET) if case == "failure" else {"rows": [row if case == "readback" else absent]}
    monkeypatch.setattr(api, "execute_query", Mock(side_effect=[{"rows": [row]}, after]))
    result = api.drop_credential(None if case == "null" else NAME, confirm=True)
    assert result["result"] is (case in ("success", "absent"))
    assert bool(result["changes"]) is (case == "success")
    assert SECRET not in repr(result)
    assert conn.cursor.return_value.execute.call_count == int(case in ("success", "failure", "readback"))
    if case == "null":
        api.connect.assert_not_called()


@pytest.mark.parametrize("after", [dict(result=False, error=SECRET), dict(result=True, exists=True, item=ITEM),
                                   dict(result=True, exists=False, item=None)])
def test_removal_requires_confirmed_absence(monkeypatch, after):
    monkeypatch.setattr(state, "__opts__", {"test": False}, raising=False)
    observed = Mock(side_effect=[dict(result=True, exists=True, item=ITEM), after])
    drop = Mock(return_value=_operation.outcome("applied", "removed", DROP, credential_name=NAME))
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_backup.credential_info": observed, "win_mssql_backup.drop_credential": drop,
    }, raising=False)
    result = state.credential_absent(NAME, allow_drop=True)
    assert result["result"] is (after.get("exists") is False)
    assert result["changes"] == (DROP if result["result"] else {})
    assert SECRET not in str(result)
    drop.assert_called_once_with(NAME, instance_name="MSSQLSERVER", confirm=True, test=False, s3_only=True)


def test_general_scope_requires_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", Mock())
    monkeypatch.setattr(api, "execute_query", Mock(return_value={
        "rows": [dict(admin=1, name=None, credential_identity=None)]}))
    assert api.drop_credential("general", confirm=True)["result"] is False
    api.connect.assert_not_called()
    result = api.drop_credential("general", confirm=True, s3_only=False)
    assert result["result"] is True and result["status"] == "noop"

def test_inventory_and_preview(monkeypatch):
    conn = Mock()
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", Mock(return_value=conn))
    monkeypatch.setattr(api, "execute_query", Mock(return_value={"rows": [dict(ROW, admin=1)]}))
    assert api.credential_info(NAME) == dict(result=True, exists=True, item=ITEM)
    reply = api.drop_credential(NAME, test=True)
    assert reply["status"] == "planned" and reply["plan"] == DROP and not reply["changes"]
    conn.cursor.assert_not_called()
