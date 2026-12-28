"""Login execution contracts against an in-memory catalog and a recording DDL cursor."""

import sqlite3
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_security_mod as security


@pytest.fixture
def connect(monkeypatch):
    stub = Mock()
    monkeypatch.setattr(security, "__pillar__", {}, raising=False)
    monkeypatch.setattr(security, "connect", stub)
    return stub


@pytest.fixture
def catalog(connect):
    # Exercise the actual projections, joins and filters, not SQL Server permissions.
    db = sqlite3.connect(":memory:")
    db.create_function("HAS_PERMS_BY_NAME", 3, lambda *_: 1)
    db.executescript(r"""
        ATTACH DATABASE ':memory:' AS sys;
        CREATE TABLE sys.server_principals (
            principal_id, name, type, type_desc, is_disabled,
            default_database_name DEFAULT 'master', create_date, modify_date
        );
        INSERT INTO sys.server_principals (principal_id, name, type, type_desc, is_disabled)
        VALUES (1, 'app''s', 'S', 'SQL_LOGIN', 1),
               (2, 'LAB\user', 'U', 'WINDOWS_LOGIN', 0),
               (3, 'LAB\team', 'G', 'WINDOWS_GROUP', 0),
               (4, 'operators', 'R', 'SERVER_ROLE', 0),
               (5, '##internal##', 'S', 'SQL_LOGIN', 0);
        CREATE TABLE sys.sql_logins (
            principal_id, is_policy_checked, is_expiration_checked, password_hash
        );
        INSERT INTO sys.sql_logins VALUES (1, 1, 0, 'not-for-inventory');
    """)
    connect.return_value = db
    try:
        yield db
    finally:
        db.close()


def test_login_list_filters_principals_and_reports_disabled_types(catalog, connect):
    result = security.login_list(instance_name="LAB")
    connect.assert_called_once_with("LAB", {}, 5, "master")
    assert result["result"] is True
    assert [(r["id"]["name"], r["state"]["login_type"], r["state"]["is_disabled"]) for r in result["items"]] == [
        (r"LAB\team", "WINDOWS_GROUP", 0),
        (r"LAB\user", "WINDOWS_LOGIN", 0),
        ("app's", "SQL_LOGIN", 1),
    ]


def test_login_info_reports_disabled_sql_login_without_password(catalog, connect):
    result = security.login_info("app's", instance_name="LAB")
    connect.assert_called_once_with("LAB", {}, 5, "master")
    assert result == {
        "result": True,
        "exists": True,
        "item": {"id": {"name": "app's"}, "scope": {"instance_name": "LAB"}, "settings": None,
                 "state": {
            "login_type": "SQL_LOGIN",
            "is_disabled": 1,
            "default_database_name": "master",
            "create_date": None,
            "modify_date": None,
            "is_policy_checked": 1,
            "is_expiration_checked": 0,
        }},
    }


def test_login_info_reports_enabled_windows_login(catalog):
    result = security.login_info(r"LAB\user")
    assert result["result"] is True and result["exists"] is True
    assert result["item"]["state"]["login_type"] == "WINDOWS_LOGIN"
    assert result["item"]["state"]["is_disabled"] == 0
    assert result["item"]["state"]["is_policy_checked"] is None


@pytest.mark.parametrize("name", ["operators", "##internal##"])
def test_login_info_rejects_non_inventory_type_or_name(catalog, name):
    result = security.login_info(name)
    assert result["result"] is False and "exists" not in result
    assert "type" in result["error"]


def test_login_hidden_is_not_absent(catalog):
    catalog.create_function("HAS_PERMS_BY_NAME", 3, lambda *_: 0)
    result = security.login_info("unseen")
    assert not result["result"] and "exists" not in result
    assert "visibility" in result["error"]


def test_login_info_no_visible_match(catalog):
    assert security.login_info("unseen") == {"result": True, "exists": False, "item": None}


@pytest.mark.parametrize("lookup", [security.login_info, security.login_list])
def test_login_catalog_denial_is_not_absence(connect, lookup):
    connect.return_value.cursor.return_value.execute.side_effect = PermissionError("catalog denied")
    result = lookup("app's") if lookup is security.login_info else lookup()
    assert result == {"result": False, "error": "catalog denied"}
    connect.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("options", [{}, {"confirm": False}, {"confirm": 1}, {"confirm": "True"}])
def test_set_login_enabled_requires_literal_confirmation(connect, enabled, options):
    result = security.set_login_enabled("app", enabled=enabled, **options)
    assert result["result"] is False and "confirm=True" in result["error"]["message"]
    connect.assert_not_called()


@pytest.mark.parametrize("enabled", [None, 0, 1, "False", "True"])
def test_set_login_enabled_rejects_non_boolean(connect, enabled):
    result = security.set_login_enabled("app", enabled=enabled, confirm=True)
    assert result["result"] is False and "enabled must be a boolean" in result["error"]["message"]
    connect.assert_not_called()


@pytest.mark.parametrize("enabled, action", [(True, "ENABLE"), (False, "DISABLE")])
def test_set_login_enabled_confirmed_alter(connect, enabled, action, monkeypatch):
    def query(sql, params, instance_name, database):
        assert (instance_name, database) == ("LAB", "master")
        if "AS visible" in sql:
            return {"rows": [{"visible": 1}]}
        assert params == ("app]login",) and "sys.server_principals" in sql
        return {"rows": [{"principal_id": 301, "type": "S", "name": params[0],
                          "sid": "aabb", "create_date": "2025-01-01T00:00:00",
                          "is_disabled": enabled}]}

    monkeypatch.setattr(security, "_query", query)
    cursor = connect.return_value.cursor.return_value
    cursor.rowcount = -1
    cursor.nextset.return_value = None
    result = security.set_login_enabled(
        "app]login", enabled=enabled, instance_name="LAB", confirm=True
    )
    assert result["result"] is True and result["enabled"] is enabled
    assert result["name"] == "app]login"
    connect.assert_called_once_with("LAB", {}, 15, "master")
    cursor.execute.assert_called_once_with(f"ALTER LOGIN [app]]login] {action}")
    cursor.close.assert_called_once_with()
    connect.return_value.close.assert_called_once_with()
