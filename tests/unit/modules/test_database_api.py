"""Public database execution contracts; no SQL connection required."""

from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_database_mod as api
from saltext.mssql.utils import _database


@pytest.fixture
def salt(monkeypatch):
    functions = {"win_mssql.database_list": Mock(), "win_mssql.database_info": Mock()}
    monkeypatch.setattr(api, "__salt__", functions, raising=False)
    return functions


def test_platform(monkeypatch):
    monkeypatch.setattr(api, "is_windows", lambda: True)
    assert api.__virtual__() == "win_mssql_database"
    monkeypatch.setattr(api, "is_windows", lambda: False)
    assert api.__virtual__()[0] is False


def test_inventory(salt):
    listing = salt["win_mssql.database_list"]
    listing.return_value = {"result": True, "databases": []}
    assert api.list("ERP", detailed=True) == {"result": True, "items": []}
    listing.assert_called_once_with(instance_name="ERP", detailed=True, include_system=True,
                                    include_files=None, include_options=False, include_size=False, include_backup=False)
    reader = salt["win_mssql.database_info"]
    reader.return_value = {"result": True, "exists": True, "database": {"name": "Sales", "settings": {}}, "files": []}
    assert api.info("Sales")["item"] == {"id": {"name": "Sales"}, "scope": {"instance_name": "MSSQLSERVER"}, "settings": {}, "state": {"files": []}}
    reader.assert_called_once_with("Sales", instance_name="MSSQLSERVER", include_files=True,
                                   include_options=False, include_size=False, include_backup=False)


@pytest.mark.parametrize("found", [False, True])
def test_exists_requires_explicit_answer(salt, found):
    reader = salt["win_mssql.database_info"]
    reader.return_value = {"result": True, "exists": found, "database": {"name": "Sales", "settings": {}} if found else None}
    assert api.exists("Sales", "ERP") == {
        "result": True, "exists": found, "name": "Sales", "instance_name": "ERP"
    }
    reader.assert_called_once_with("Sales", instance_name="ERP", include_files=False,
                                   include_options=False, include_size=False, include_backup=False)


@pytest.mark.parametrize("reply", [None, {"result": False, "error": "denied"},
                                   {"result": True}, {"result": 1, "exists": False},
                                   {"result": True, "exists": 0}])
def test_failed_lookup_is_not_absence(salt, reply):
    salt["win_mssql.database_info"].return_value = reply
    result = api.exists("Sales")
    assert result["result"] is False and "exists" not in result


@pytest.mark.parametrize("function,args", [(api.list, ()), (api.info, ("Sales",)), (api.exists, ("Sales",))])
def test_provider_error(salt, function, args):
    for reader in salt.values():
        reader.side_effect = RuntimeError("private details")
    reply = function(*args)
    assert reply["result"] is False and "private details" not in str(reply)


@pytest.fixture
def reconcile(monkeypatch):
    worker = Mock()
    monkeypatch.setattr(_database, "reconcile", worker)
    return worker


@pytest.mark.parametrize("mode", ["create", "alter", "drop"])
@pytest.mark.parametrize("options", [{}, {"confirm": 1}, {"confirm": "True"},
                                     {"test": 0, "confirm": True}, {"test": "False", "confirm": True},
                                     {"test": True, "confirm": "False"}])
def test_refuse_unsafe_invocation(reconcile, mode, options):
    extra = {"allow_drop": True} if mode == "drop" else {}
    result = getattr(api, mode)("Sales", **extra, **options)
    assert result["name"] == "Sales" and result["result"] is False
    assert result["comment"] and result["changes"] == {}
    reconcile.assert_not_called()


@pytest.mark.parametrize("allow", [False, 1, "True", None])
@pytest.mark.parametrize("preview", [False, True])
def test_drop_requires_explicit_permission(reconcile, allow, preview):
    result = api.drop("Sales", confirm=True, allow_drop=allow, test=preview)
    assert result["result"] is False and "allow_drop" in result["comment"]
    reconcile.assert_not_called()


@pytest.mark.parametrize("mode", ["create", "alter", "drop"])
@pytest.mark.parametrize("preview,outcome", [(True, True), (False, True), (False, False)])
def test_delegate_and_preserve_result(salt, reconcile, mode, preview, outcome):
    properties = {"recovery_model": "FULL", "compatibility_level": 150,
                  "owner": "sa", "collation": "Latin1_General_CI_AS"}
    options = {"allow_drop": True} if mode == "drop" else {"settings": properties}
    from saltext.mssql.utils._operation import outcome as report

    status = "planned" if preview else "applied" if outcome else "failed"
    delta = {"database": {"old": None, "new": "Sales"}} if outcome else {}
    expected = report(status, "provider report", delta, name="Sales")
    reconcile.return_value = expected
    result = getattr(api, mode)("Sales", instance_name="ERP", confirm=not preview, test=preview, **options)
    assert result is expected
    reconcile.assert_called_once_with(salt, "Sales", mode=mode, instance_name="ERP", test=preview, **options)


def test_lookup_never_relays_provider_diagnostics(salt):
    for result in (True, False):
        salt["win_mssql.database_info"].return_value = dict(result=result, error="credential-secret", exists=False)
        reply = api.info("Lab")
        assert reply["result"] is False and "credential-secret" not in str(reply)


def test_database_phase_and_uncertainty(salt):
    salt["win_mssql.database_info"].return_value = {"result": True, "exists": False}
    salt["win_mssql.execute"] = Mock(return_value={"result": True})
    assert api.create("Lab", test=True)["phase"] == "preview"
    ret = api.create("Lab", confirm=True)
    assert ret["result"] is False and ret["phase"] == "verify" and ret["uncertain"]
    salt["win_mssql.execute"].assert_called_once()

@pytest.mark.parametrize("settings", [None, [], {"owner": None}, {"unknown": "credential-secret"}, {"compatibility_level": True}])
def test_invalid_settings_before_read(salt, settings):
    report = api.create("Lab", settings=settings, test=True)
    assert report["status"] == "failed" and "credential-secret" not in str(report)
    salt["win_mssql.database_info"].assert_not_called()


def test_inventory_roundtrip(salt):
    reader = salt["win_mssql.database_info"]
    reader.return_value = dict(result=True, exists=False)
    assert api.info("Lab") == dict(result=True, exists=False, item=None)
    assert api.create("Lab", test=True)["plan"] == {"database": {"old": None, "new": "Lab"}}
    row = dict(name="Lab", database_id=8, create_date="2026-01-01", owner="sa", settings={"owner": "sa"})
    reader.return_value = dict(result=True, exists=True, database=row)
    salt["win_mssql.database_list"].return_value = dict(result=True, databases=[row])
    item = api.list()["items"][0]
    assert item == api.info(**item["id"], **item["scope"], include_files=False)["item"]
    assert api.alter("Lab", settings=item["settings"], test=True)["status"] == "noop"


@pytest.mark.parametrize("foreign", [{"instance_name": "other"}, {"name": "Other"}])
def test_scope_mismatch_cannot_prove_absence(salt, foreign):
    salt["win_mssql.database_info"].return_value = dict(result=True, exists=False, **foreign)
    reply = api.info("Lab")
    assert reply["result"] is False and "exists" not in reply
    assert api.create("Lab", test=True)["status"] == "failed"
