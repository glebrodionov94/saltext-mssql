"""Resource-specific principal inventory dispatch, without SQL Server."""

from importlib import import_module
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(
    "resource,listing,reader,key,flag",
    [
        ("login", "login_list", "login_info", "login", "include_roles"),
        ("database_user", "database_users", "database_user_info", "user", "include_roles"),
        ("role", "server_role_list", "server_role_info", "role", "include_members"),
        ("database_role", "database_role_list", "database_role_info", "role", "include_members"),
    ],
)
@pytest.mark.parametrize("details", [False, True])
def test_inventory(monkeypatch, resource, listing, reader, key, flag, details):
    module = f"win_mssql_{resource}"
    api = import_module(f"saltext.mssql.modules.{module}_mod")
    monkeypatch.setattr(api, "is_windows", lambda: False)
    assert api.__virtual__()[0] is False
    monkeypatch.setattr(api, "is_windows", lambda: True)
    assert api.__virtual__() == module

    row = {"id": {"name": "007"}, "state": {}, "scope": {}, "settings": None}
    if details:
        row["relationships"] = {flag.removeprefix("include_"): ["Reporting"]}
    inventory = Mock(return_value={"result": True, "items": [row]})
    lookup = Mock(return_value={"result": True, "exists": details, "item": row if details else None})
    functions = {f"win_mssql_security.{listing}": inventory, f"win_mssql_security.{reader}": lookup}
    monkeypatch.setattr(api, "__salt__", functions, raising=False)

    scope = {"database": "Sales"} if resource.startswith("database_") else {}
    args = tuple(scope.values()) + (("ERP", True) if details else ())
    expected = dict(scope, include_settings=False, instance_name="ERP" if details else "MSSQLSERVER", **{flag: details})
    assert api.list(*args) is inventory.return_value
    inventory.assert_called_once_with(**expected)
    assert api.info("007", *args) is lookup.return_value
    lookup.assert_called_once_with("007", **expected)

    api.info("007", *args, include_settings=True)
    lookup.assert_called_with("007", **{**expected, "include_settings": True})
    lookup.return_value = {"result": False, "error": "denied"}
    assert api.info("007", *args) is lookup.return_value

    if key in ("login", "user"):
        kind = "SERVER_ROLE" if key == "login" else "DATABASE_ROLE"
        lookup.return_value = {"result": True, "exists": True, "item": {"state": {key + "_type": kind}}}
        assert api.info("007", *args)["result"] is False
