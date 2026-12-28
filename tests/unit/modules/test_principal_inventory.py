"""Exercise the security reader through its real SQL and cursor iteration, offline."""

import sqlite3
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_security_mod as security


CASES = [
    ("login_list", "login_info", "login", (), "roles"),
    ("database_users", "database_user_info", "user", ("Sales",), "roles"),
    ("server_role_list", "server_role_info", "role", (), "members"),
    ("database_role_list", "database_role_info", "role", ("Sales",), "members"),
]


@pytest.fixture
def connect(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(security, "__pillar__", {}, raising=False)
    monkeypatch.setattr(security, "connect", factory)
    return factory


@pytest.mark.parametrize("listing,info,key,args,detail", CASES)
@pytest.mark.parametrize("count", [2, 1000])
def test_direct_inventory(connect, listing, info, key, args, detail, count):
    db = sqlite3.connect(":memory:")
    db.create_function("HAS_PERMS_BY_NAME", 3, lambda *_: 1)
    db.create_function("DB_NAME", 0, lambda: "Sales")
    scope = "database" if args else "server"
    db.executescript("""
        ATTACH DATABASE ':memory:' AS sys;
        CREATE TABLE sys.server_principals (
            principal_id INTEGER PRIMARY KEY, name, type, type_desc, is_disabled,
            default_database_name, create_date, modify_date, sid, is_fixed_role, owning_principal_id, authentication_type
        );
        CREATE TABLE sys.database_principals (
            principal_id INTEGER PRIMARY KEY, name, type, type_desc, default_schema_name,
            create_date, modify_date, sid, is_fixed_role, owning_principal_id, authentication_type
        );
        CREATE TABLE sys.sql_logins (principal_id, is_policy_checked, is_expiration_checked,
                                    password_hash);
        INSERT INTO sys.sql_logins VALUES (1, 1, 0, 'SECRET');
    """)
    db.execute(f"CREATE TABLE sys.{scope}_role_members (role_principal_id, member_principal_id)")
    db.executemany(
        f"INSERT INTO sys.{scope}_principals (principal_id, name, type) VALUES (?, ?, ?)",
        [(i, f"app'{i}", "S") for i in range(1, count + 1)]
        + [(-1, "team'1", "R"), (-2, "team'2", "R"), (-3, "empty", "R")],
    )
    db.executemany(
        f"INSERT INTO sys.{scope}_role_members VALUES (?, ?)",
        [(role, i) for role in (-1, -2) for i in range(1, count)] + [(-1, 99999)],
    )
    statements = []
    db.set_trace_callback(statements.append)
    connect.return_value.cursor = db.cursor

    def read(func, *params):
        statements.clear()
        connect.reset_mock()
        result = getattr(security, func)(*params)
        connect.assert_called_once_with("LAB", {}, 5, "Sales" if args else "master")
        assert len(statements) == 1
        assert result["result"] is True
        assert "SECRET" not in repr(result)
        return result

    try:
        plain = read(listing, *args, "LAB")["items"]
        assert "role_members" not in statements[0]
        assert all("relationships" not in row for row in plain)
        expanded = read(listing, *args, "LAB", True)["items"]
        assert len(expanded) == (3 if key == "role" else count)
        assert [{k: v for k, v in row.items() if k != "relationships"} for row in expanded] == plain
        by_name = {row["id"]["name"]: row for row in expanded}
        if key == "role":
            name = "team'1"
            assert by_name["empty"]["relationships"][detail] == []
            assert by_name[name]["relationships"][detail] == sorted(f"app'{i}" for i in range(1, count))
        else:
            name = "app'1"
            assert by_name[f"app'{count}"]["relationships"][detail] == []
            assert by_name[name]["relationships"][detail] == ["team'1", "team'2"]
        found = read(info, name, *args, "LAB", True)
        assert found["exists"] is True and found["item"] == by_name[name]
        missing = read(info, "unknown", *args, "LAB")
        assert missing["exists"] is False and missing["item"] is None
        other = getattr(security, info)("app'1" if key == "role" else "team'1", *args, "LAB")
        assert not other["result"] and "type" in other["error"]
        db.execute(f"UPDATE sys.{scope}_principals SET owning_principal_id=1 WHERE type='R'")
        db.execute(f"UPDATE sys.{scope}_principals SET type_desc=?, authentication_type=1 WHERE type='S'",
                   ("SQL_USER" if args else "SQL_LOGIN",))
        if not args:
            db.execute("UPDATE sys.server_principals SET default_database_name='master', is_disabled=0")
        projected = getattr(security, info)(name, *args, include_settings=True)["item"]
        if key == "role":
            assert projected["settings"] == {"owner": "app'1"}
        elif key == "user":
            assert projected["state"]["authentication_type"] == 1 and projected["settings"] is None
        else:
            assert projected["settings"] == {"login_type": "sql", "default_database": "master",
                                             "check_policy": True, "check_expiration": False}
            assert projected["state"]["enabled"] is True
        statements.clear()
        bulk = getattr(security, listing)(*args, include_settings=True)["items"]
        assert len(statements) == 1 and projected in bulk
    finally:
        db.close()


@pytest.mark.parametrize("listing,info,key,args,detail", CASES)
def test_bound_lookup_and_safe_failure(connect, listing, info, key, args, detail):
    cursor = connect.return_value.cursor.return_value
    cursor.execute.side_effect = RuntimeError("access denied: SECRET")
    name = "a' OR 1=1 --"
    result = getattr(security, info)(name, *args, **{f"include_{detail}": True})
    assert result["result"] is False and "exists" not in result
    assert "SECRET" not in repr(result)
    cursor.execute.assert_called_once()
    sql, params = cursor.execute.call_args.args
    assert name not in sql and params == (name,) and sql.count("?") == 1
    assert "password" not in sql.lower()
    connect.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("listing,info,key,args,detail", CASES)
@pytest.mark.parametrize("value", [None, 1, "False"])
def test_invalid_options_never_connect(connect, listing, info, key, args, detail, value):
    options = {f"include_{detail}": value}
    assert not getattr(security, listing)(*args, **options)["result"]
    assert not getattr(security, info)("app", *args, **options)["result"]
    assert not getattr(security, info)(None, *args)["result"]
    connect.assert_not_called()
