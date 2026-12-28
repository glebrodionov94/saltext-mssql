"""Offline evidence for visible SQL principals and explicit server role changes."""

from unittest.mock import MagicMock

import pytest

from saltext.mssql.modules import win_mssql_security_mod as security


@pytest.fixture
def connect(monkeypatch):
    """Record the actual catalog queries and DDL without opening an ODBC connection."""
    factory = MagicMock()
    cursor = factory.return_value.cursor.return_value
    cursor.rowcount = -1
    cursor.nextset.return_value = False
    monkeypatch.setattr(security, "__pillar__", {}, raising=False)
    monkeypatch.setattr(security, "connect", factory)
    return factory


def _visible(connect, *rows):
    cursor = connect.return_value.cursor.return_value
    cursor.description = [(key,) for key in rows[0]]
    cursor.__iter__.return_value = [tuple(row.values()) for row in rows]


def _statement(connect, database, timeout=5):
    connect.assert_called_once_with("REPORTS", {}, timeout, database)
    conn = connect.return_value
    cursor = conn.cursor.return_value
    cursor.execute.assert_called_once()
    cursor.close.assert_called_once_with()
    conn.close.assert_called_once_with()
    return " ".join(cursor.execute.call_args.args[0].split())


def _items(*rows, database=None):
    scope = {"instance_name": "REPORTS"}
    if database:
        scope["database"] = database
    return {"result": True, "visibility": "visible_only", "items": [
        {"id": {"name": row["name"]}, "scope": scope, "settings": None,
         "state": {k: v for k, v in row.items() if k != "name"}} for row in rows]}


def test_server_role_list_visible_roles(connect):
    fixed = {"name": "sysadmin", "is_fixed_role": True}
    custom = {"name": "team", "is_fixed_role": False}
    _visible(connect, fixed, custom)

    result = security.server_role_list(instance_name="REPORTS")

    assert result == _items(fixed, custom)
    sql = _statement(connect, "master")
    assert "FROM sys.server_principals WHERE type = 'R' ORDER BY name" in sql
    assert "is_fixed_role" in sql


def test_database_users_visible_principals(connect):
    contained = {"name": "reader", "user_type": "SQL_USER", "login_name": None}
    mapped = {"name": "writer", "user_type": "SQL_USER", "login_name": "app"}
    _visible(connect, contained, mapped)

    result = security.database_users("Sales", instance_name="REPORTS")

    assert result == _items(contained, mapped, database="Sales")
    sql = _statement(connect, "Sales")
    assert "FROM sys.database_principals AS dp" in sql
    assert "LEFT JOIN sys.server_principals AS sp ON dp.sid = sp.sid" in sql
    assert "dp.type IN ('S', 'U', 'G', 'E', 'X')" in sql
    assert "dp.name NOT IN ('dbo','guest','sys','INFORMATION_SCHEMA')" in sql


def test_database_role_list_visible_roles(connect):
    fixed = {"name": "db_owner", "is_fixed_role": True}
    custom = {"name": "team", "is_fixed_role": False}
    _visible(connect, fixed, custom)

    result = security.database_role_list("Sales", instance_name="REPORTS")

    assert result == _items(fixed, custom, database="Sales")
    sql = _statement(connect, "Sales")
    assert "FROM sys.database_principals WHERE type = 'R' ORDER BY name" in sql
    assert "is_fixed_role" in sql


@pytest.mark.parametrize(
    "inventory,args,scope",
    [
        (security.server_role_list, (), "master"),
        (security.database_users, ("Sales",), "Sales"),
        (security.database_role_list, ("Sales",), "Sales"),
    ],
)
def test_catalog_refusal_is_not_empty_inventory(connect, inventory, args, scope):
    connect.return_value.cursor.return_value.execute.side_effect = RuntimeError("access denied")

    result = inventory(*args, instance_name="REPORTS")

    assert result == {"result": False, "error": "access denied"}
    _statement(connect, scope)


def _role_preflight(monkeypatch, exists):
    def query(sql, params, instance_name, database):
        assert (instance_name, database) == ("REPORTS", "master")
        if "AS visible" in sql:
            return {"rows": [{"visible": 1}]}
        if "role_members" in sql:
            assert params == (302,)
            return {"rows": []}
        assert "sys.server_principals" in sql
        owner = params == ("ops]lead",)
        if not owner and not exists:
            return {"rows": []}
        return {"rows": [{"principal_id": 301 if owner else 302, "type": "S" if owner else "R",
                          "name": params[0], "is_fixed_role": False, "sid": "aabb",
                          "create_date": "2025-01-01T00:00:00"}]}

    monkeypatch.setattr(security, "_query", query)


@pytest.mark.parametrize(
    "owner,suffix", [(None, ""), ("ops]lead", " AUTHORIZATION [ops]]lead]")]
)
def test_create_server_role_confirmed(connect, owner, suffix, monkeypatch):
    _role_preflight(monkeypatch, exists=False)
    result = security.create_server_role(
        "team]1", owner=owner, instance_name="REPORTS", confirm=True
    )

    assert result == {"result": True, "role": "team]1", "name": "team]1", "rowcount": -1,
                      "attempted": True, "verified": False, "status": "accepted",
                      "comment": "Principal operation submitted without readback", "changes": {}}
    assert _statement(connect, "master", 15) == "CREATE SERVER ROLE [team]]1]" + suffix


def test_drop_server_role_confirmed(connect, monkeypatch):
    _role_preflight(monkeypatch, exists=True)
    result = security.drop_server_role("team]1", instance_name="REPORTS", confirm=True)

    assert result == {"result": True, "role": "team]1", "name": "team]1", "rowcount": -1,
                      "attempted": True, "verified": False, "status": "accepted",
                      "comment": "Principal operation submitted without readback", "changes": {}}
    assert _statement(connect, "master", 15) == "DROP SERVER ROLE [team]]1]"


@pytest.mark.parametrize("operation", [security.create_server_role, security.drop_server_role])
@pytest.mark.parametrize(
    "options",
    [{}, {"confirm": False}, {"confirm": None}, {"confirm": 1}, {"confirm": "true"}],
    ids=["omitted", "false", "null", "integer", "string"],
)
def test_server_role_requires_literal_consent(connect, operation, options):
    result = operation("team", instance_name="REPORTS", **options)

    assert result["result"] is False
    assert "confirm=True" in result["error"]["message"]
    connect.assert_not_called()


@pytest.mark.parametrize(
    "operation,statement,reason",
    [
        (security.create_server_role, "CREATE SERVER ROLE [team]", "role already exists"),
        (security.drop_server_role, "DROP SERVER ROLE [team]", "role still has members"),
    ],
)
def test_server_role_refusal_does_not_retry_or_cleanup(connect, operation, statement, reason, monkeypatch):
    _role_preflight(monkeypatch, exists=operation is security.drop_server_role)
    connect.return_value.cursor.return_value.execute.side_effect = RuntimeError(reason)

    result = operation("team", instance_name="REPORTS", confirm=True)

    assert result["result"] is False and result["status"] == "uncertain"
    assert result["attempted"] and not result["verified"] and reason not in str(result)
    assert _statement(connect, "master", 15) == statement
