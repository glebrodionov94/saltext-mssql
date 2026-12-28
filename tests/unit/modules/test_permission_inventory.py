"""Offline SQL contract for direct permission inventory."""

from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_permission_mod as module
from saltext.mssql.utils import _permissions as perms


@pytest.fixture
def catalog(monkeypatch):
    connect = Mock()
    monkeypatch.setattr(module, "__pillar__", {}, raising=False)
    monkeypatch.setattr(module, "connect", connect)
    query = Mock(
        side_effect=[
            {"rows": [{"major": 16, "engine": 3}]},
            {"rows": [{"visible": 1}]},
            {"rows": []},
        ]
    )
    monkeypatch.setattr(perms, "execute_query", query)
    return connect, query


def test_server_inventory(catalog):
    connect, query = catalog
    assert module.__func_alias__["list_"] == "list"
    reply = module.list_()
    assert reply == {
        "result": True,
        "scope": "server",
        "database": None,
        "visibility": "visible_only",
        "items": [],
    }
    connect.assert_called_once_with("MSSQLSERVER", {}, 10, "master")
    connect.return_value.close.assert_called_once_with()
    assert query.call_count == 3
    assert query.call_args_list[1].args[2] == ("VIEW ANY SECURITY DEFINITION",)
    _, sql, params = query.call_args.args
    assert "FROM sys.server_permissions" in sql
    assert sql.count("LEFT JOIN sys.server_principals") == 2
    assert "WHERE" not in sql and params == ()


@pytest.mark.parametrize("database", [None, "ERP] West"])
def test_bulk_grantee_filter(catalog, database):
    connect, query = catalog
    principal = "O'Brien%_"
    rows = [
        {
            "class": 1 if database else 100,
            "class_desc": "OBJECT_OR_COLUMN" if database else "SERVER",
            "major_id": 42 if database else 0,
            "minor_id": n if database else 0,
            "permission_name": "SELECT" if database else "CONNECT SQL",
            "state": state,
            "state_desc": desc,
            "grantee_principal_id": 4,
            "grantee_name": principal,
            "grantor_principal_id": n + 1,
            "grantor_name": None,
        }
        for n, (state, desc) in enumerate(
            [("G", "GRANT"), ("W", "GRANT_WITH_GRANT_OPTION"), ("D", "DENY"), ("R", "REVOKE")]
        )
    ]
    query.side_effect = [
        {"rows": [{"major": 15, "engine": 3}]},
        {"rows": [{"visible": 1}]},
        {"rows": rows},
    ]
    reply = module.list_(database, "DEV", principal)
    scope = "database" if database else "server"
    assert reply["scope"] == scope and reply["database"] == database
    assert [{**item["id"], **item["state"]} for item in reply["items"]] == rows
    assert all(item["scope"] == {"instance_name": "DEV", "database": database}
               and item["settings"] is None for item in reply["items"])
    connect.assert_called_once_with("DEV", {}, 10, database or "master")
    assert query.call_count == 3
    if database:
        assert query.call_args_list[1].args[2] == ("VIEW DEFINITION", database)
    _, sql, params = query.call_args.args
    assert f"FROM sys.{scope}_permissions" in sql
    assert sql.count(f"LEFT JOIN sys.{scope}_principals") == 2
    assert "WHERE grantee.name = ?" in sql and params == (principal,)
    assert principal not in sql and (not database or database not in sql)
    assert all(field in sql for field in rows[0])
    assert "ORDER BY" in sql


@pytest.mark.parametrize("database", [None, "ERP"])
def test_hidden_catalog_is_not_empty(catalog, database):
    connect, query = catalog
    query.side_effect = [{"rows": [{"major": 16, "engine": 3}]}, {"rows": [{"visible": 0}]}]
    reply = module.list_(database)
    assert reply["result"] is False and "items" not in reply
    assert "visibility" in reply["error"]
    assert query.call_count == 2
    connect.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("field", ["database", "principal"])
@pytest.mark.parametrize("value", [False, " ", "x\0", "x" * 129])
def test_invalid_filter_never_broadens_inventory(catalog, field, value):
    connect, _ = catalog
    assert module.list_(**{field: value})["result"] is False
    connect.assert_not_called()


def test_provider_error_is_redacted(catalog):
    connect, query = catalog
    query.side_effect = RuntimeError("private provider detail")
    reply = module.list_()
    assert reply["result"] is False and "private" not in reply["error"]
    connect.return_value.close.assert_called_once_with()
