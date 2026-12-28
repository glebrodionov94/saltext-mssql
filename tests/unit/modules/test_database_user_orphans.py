"""Offline SID matching against synthetic principal catalogs."""

import sqlite3
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_database_user_mod as users


@pytest.fixture
def catalog(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.executescript("""
        ATTACH DATABASE ':memory:' AS sys;
        CREATE TABLE sys.database_principals (principal_id, name, type, authentication_type, sid);
        CREATE TABLE sys.server_principals (name, type, sid);
        INSERT INTO sys.server_principals VALUES ('renamed', 'S', 10), ('lost', 'S', 20);
        INSERT INTO sys.database_principals VALUES
            (1, 'dbo', 'S', 1, 1), (2, 'guest', 'S', 1, 2),
            (3, 'INFORMATION_SCHEMA', 'S', 1, 3), (4, 'sys', 'S', 1, 4),
            (5, 'contained', 'S', 2, 5), (6, 'without', 'S', 0, 6),
            (7, 'windows', 'U', 1, 7), (8, 'group', 'G', 1, 8),
            (9, 'cert', 'C', 1, 9), (10, 'mapped', 'S', 1, 10),
            (11, 'lost', 'S', 1, 11), (12, 'another', 'S', 1, 12);
    """)
    db.create_function("DB_NAME", 0, lambda: "Sales")
    db.create_function("DB_ID", -1, lambda *args: 7)
    db.create_function("HAS_PERMS_BY_NAME", 3, lambda *args: 1)
    calls = []
    db.set_trace_callback(calls.append)
    connect = Mock(return_value=db)
    monkeypatch.setattr(users, "__pillar__", {}, raising=False)
    monkeypatch.setattr(users, "_connect", connect, raising=False)
    return db, calls, connect


def test_only_instance_sql_users_missing_login_sid(catalog):
    _, calls, connect = catalog
    assert users.orphaned("Sales", "ERP") == {
        "result": True,
        "database": "Sales",
        "items": [{"id": {"name": name}, "scope": {"database": "Sales", "instance_name": "ERP"},
                   "settings": None, "state": {"orphaned": True}} for name in ("another", "lost")],
    }
    connect.assert_called_once_with("ERP", {}, 5, "Sales")
    assert len(calls) == 3
    assert all(sql.strip().upper().startswith("SELECT") for sql in calls)


@pytest.mark.parametrize("scope", [None, "DATABASE"])
@pytest.mark.parametrize("visible", [0, None])
def test_visibility_required_even_when_empty(catalog, scope, visible):
    db, calls, _ = catalog
    db.execute("DELETE FROM sys.database_principals")
    db.create_function("HAS_PERMS_BY_NAME", 3, lambda _, kind, perm: visible if kind == scope else 1)
    reply = users.orphaned("Sales")
    assert reply["result"] is False and "visibility" in reply["error"]
    assert "items" not in reply
    assert not any("server_principals" in sql for sql in calls)


def test_empty(catalog):
    db, calls, _ = catalog
    db.execute("DELETE FROM sys.database_principals")
    calls.clear()
    assert users.orphaned("Sales") == {"result": True, "database": "Sales", "items": []}
    assert len(calls) == 3


def test_driver_failure_is_private(catalog):
    _, _, connect = catalog
    connect.side_effect = RuntimeError("SECRET")
    reply = users.orphaned("Sales")
    assert reply["result"] is False and "SECRET" not in str(reply)


def test_missing_projection_is_not_empty(catalog, monkeypatch):
    execute = users._execute_query

    def malformed(conn, sql, params):
        if "server_principals" in sql:
            return {"columns": [], "rows": []}
        return execute(conn, sql, params)

    monkeypatch.setattr(users, "_execute_query", malformed)
    assert users.orphaned("Sales")["result"] is False
