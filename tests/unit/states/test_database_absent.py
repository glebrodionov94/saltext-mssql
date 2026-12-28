"""Offline database removal and catalog verification."""

from unittest.mock import Mock, call

import pytest

from saltext.mssql.states import win_mssql_database_mod as state


PRESENT = {"result": True, "exists": True, "database": {"name": "Lab", "database_id": 5, "database_guid": "11111111-2222-3333-4444-555555555555", "create_date": "2025-01-01T00:00:00"}}
ABSENT = {"result": True, "exists": False}


@pytest.fixture
def catalog(monkeypatch):
    read = Mock(return_value=PRESENT)
    write = Mock(return_value={"result": True})
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql.database_info": read,
        "win_mssql.execute": write,
    }, raising=False)
    return read, write


def test_preview_drop_verify_repeat(catalog):
    read, write = catalog
    read.side_effect = [PRESENT, PRESENT, PRESENT, ABSENT, ABSENT]
    state.__opts__["test"] = True
    preview = state.absent("Lab", instance_name="ERP", allow_drop=True)
    assert preview["result"] is None and preview["changes"] == {"database": {"old": "Lab", "new": None}}
    write.assert_not_called()
    state.__opts__["test"] = False
    applied = state.absent("Lab", instance_name="ERP", allow_drop=True)
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    assert read.call_count == 4
    repeat = state.absent("Lab", instance_name="ERP", allow_drop=True)
    assert repeat["result"] is True and repeat["changes"] == {}
    assert read.call_args_list == [call("Lab", instance_name="ERP", include_files=False)] * 5
    write.assert_called_once()
    assert "-- verified target\nDROP DATABASE [Lab];" in write.call_args.args[0]
    assert write.call_args.kwargs == dict(instance_name="ERP", confirm=True, parameters=[
        "Lab", 5, PRESENT["database"]["create_date"], PRESENT["database"]["database_guid"]])


@pytest.mark.parametrize("after", [PRESENT, {"result": True}, {"result": False, "error": "offline"}])
def test_unverified_drop_never_retried(catalog, after):
    read, write = catalog
    read.side_effect = [PRESENT, PRESENT, after]
    result = state.absent("Lab", allow_drop=True)
    assert result["result"] is False and result["changes"] == {}
    write.assert_called_once()
    assert read.call_count == 3


@pytest.mark.parametrize("before", [{"result": True}, {"result": True, "exists": "false"}])
def test_unknown_presence_is_not_convergence_or_permission_to_drop(catalog, before):
    read, write = catalog
    read.return_value = before
    result = state.absent("Lab", allow_drop=True)
    assert result["result"] is False and result["changes"] == {}
    write.assert_not_called()


def test_refusal_is_final(catalog):
    read, write = catalog
    write.return_value = {"result": False, "error": "private diagnostic"}
    result = state.absent("Lab", allow_drop=True)
    assert result["result"] is False and "private" not in str(result)
    assert not result["changes"]
    assert read.call_count == 2
    write.assert_called_once()


@pytest.mark.parametrize("invalid", [dict(name="lab"), dict(database_id=4), dict(database_id=True),
                                     dict(create_date=None), dict(create_date="later")])
def test_changed_identity_blocks_drop(catalog, invalid):
    read, write = catalog
    read.side_effect = [PRESENT, dict(PRESENT, database={**PRESENT["database"], **invalid})]
    result = state.absent("Lab", allow_drop=True)
    assert result["result"] is False and not result["changes"]
    write.assert_not_called()


@pytest.mark.parametrize("mode", ["alter", "drop"])
def test_late_replacement_cannot_receive_ddl(catalog, mode):
    read, write = catalog
    identity = dict(PRESENT["database"], recovery_model="FULL")
    read.return_value = dict(PRESENT, database=identity)
    executed = []

    def replaced(sql, **kwargs):
        if ("sp_getapplock" in sql and "sys.database_recovery_status" in sql
                and "BIN2" in sql and "create_date" in sql and "THROW" in sql
                and kwargs.get("parameters") == ["Lab", 5, identity["create_date"], identity["database_guid"]]):
            return {"result": False}
        executed.append(sql)
        return {"result": True}

    write.side_effect = replaced
    result = state.absent("Lab", allow_drop=True) if mode == "drop" else state.present("Lab", settings={"recovery_model": "SIMPLE"})
    assert result["result"] is False and not result["changes"]
    write.assert_called_once()
    assert not executed


@pytest.mark.parametrize("guid", [None, "not-a-guid", "00000000-0000-0000-0000-000000000000"])
def test_no_drop_without_proven_guid(catalog, guid):
    read, write = catalog
    read.return_value = dict(PRESENT, database=dict(PRESENT["database"], database_guid=guid))
    assert state.absent("Lab", allow_drop=True)["result"] is False
    write.assert_not_called()
