"""Exercise public principal states without contacting SQL Server."""

import pytest

from saltext.mssql.modules import win_mssql_security_mod as security
from saltext.mssql.states import win_mssql_database_role_mod as dbrole
from saltext.mssql.states import win_mssql_database_user_mod as user
from saltext.mssql.states import win_mssql_login_mod as login
from saltext.mssql.states import win_mssql_role_mod as role


@pytest.fixture
def catalog(monkeypatch):
    opts = {"test": True}
    data = {"visible": 1, "writes": [], "opts": opts, "members": set(), "principals": {}}

    def query(sql, params=(), instance_name="MSSQLSERVER", database="master"):
        assert sql.count("?") == len(params)
        if "AS visible" in sql:
            rows = [{"visible": data["visible"]}]
        elif "_permissions" in sql:
            rows = data.get("grants_on_role", [])
        elif "role_members" in sql:
            rows = [{"name": name} for name in data["members"]]
        else:
            row = data["principals"].get((database, params[0]))
            rows = [row] if row else []
        return {"rows": rows}

    def run(sql, instance_name="MSSQLSERVER", confirm=False, database="master"):
        assert confirm is True
        data["writes"].append((database, sql))
        if "apply" in data:
            data["apply"](sql)
        return {"result": True}

    monkeypatch.setattr(security, "_query", query)
    monkeypatch.setattr(security, "_run", run)
    monkeypatch.setattr(security, "__pillar__", {}, raising=False)
    monkeypatch.setattr(security, "connect", lambda *a: pytest.fail("unexpected SQL"))
    functions = {"win_mssql_security." + k: v for k, v in vars(security).items() if callable(v)}
    for mod in (login, user, role, dbrole):
        monkeypatch.setattr(mod, "__salt__", functions, raising=False)
        monkeypatch.setattr(mod, "__opts__", opts, raising=False)
    return data


def principal(catalog, name="app", kind="S", db="master", **properties):
    row = dict(name=name, type=kind, principal_id=300, is_fixed_role=False, **properties)
    catalog["principals"][db, name] = row
    return row


def test_login_drift_and_repeat(catalog):
    row = principal(catalog, default_database_name="old", is_policy_checked=0,
                    is_expiration_checked=0)
    assert login.present("app")["changes"] == {}
    desired = dict(login_type="sql", default_database="Lab]1", check_policy=True,
                   check_expiration=True, password_profile="not-needed")
    preview = login.present("app", **desired)
    assert preview["result"] is None
    assert "old" in str(preview["changes"]) and "not-needed" not in str(preview)
    assert not catalog["writes"]
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: row.update(default_database_name="Lab]1", is_policy_checked=1,
                                               is_expiration_checked=1)
    assert login.present("app", **desired)["changes"] == preview["changes"]
    assert login.present("app", **desired)["changes"] == {}
    assert len(catalog["writes"]) == 1
    sql = catalog["writes"][0][1]
    assert "[Lab]]1]" in sql and "CHECK_EXPIRATION = ON" in sql and "PASSWORD" not in sql


def test_secret_never_leaves_create(catalog, caplog):
    secret = "LeakThis123"
    security.__pillar__["win_mssql"] = {"security": {"sql_logins": {"app": {"password": secret}}}}
    catalog["apply"] = lambda sql: (_ for _ in ()).throw(ValueError(sql))
    output = security.create_login("app", "sql", confirm=True)
    assert output["result"] is False and secret in catalog["writes"][0][1]
    assert secret not in str(output) + caplog.text


@pytest.mark.parametrize("value", [False, "true", 1, None])
def test_mapping_requires_explicit_consent(catalog, value):
    principal(catalog, db="Lab", login_name="old", default_schema_name="dbo", authentication_type=1)
    principal(catalog, "new")
    result = user.present("app", "Lab", "new", "sales", allow_remap=value)
    assert result["result"] is False and not catalog["writes"]


def test_user_remap_and_schema(catalog):
    row = principal(catalog, db="Lab", login_name="old", default_schema_name="dbo",
                    authentication_type=1)
    principal(catalog, "new")
    assert user.present("app", "Lab")["changes"] == {}
    desired = dict(login_name="new", default_schema="sales", allow_remap=True)
    preview = user.present("app", "Lab", **desired)
    assert preview["result"] is None and not catalog["writes"]
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: row.update(login_name="new", default_schema_name="sales")
    assert user.present("app", "Lab", **desired)["changes"] == preview["changes"]
    assert user.present("app", "Lab", **desired)["changes"] == {}
    assert catalog["writes"] == [("Lab", "ALTER USER [app] WITH LOGIN = [new], DEFAULT_SCHEMA = [sales]")]


@pytest.mark.parametrize("db", ["master", "Lab"])
def test_owner_and_direct_members_only(catalog, db):
    mod = role if db == "master" else dbrole
    kwargs = {} if mod is role else {"database": db}
    row = principal(catalog, "team", "R", db, owner="old")
    for member in ("alice", "bob", "other", "boss"):
        principal(catalog, member, db=db)
    catalog["members"].update(["other", "bob"])
    desired = dict(owner="boss", members=["alice"], remove_members=["bob"], **kwargs)
    assert mod.present("team", **desired)["result"] is False
    desired["allow_remove"] = True
    preview = mod.present("team", **desired)
    assert preview["result"] is None and not catalog["writes"]

    def apply(sql):
        if "AUTHORIZATION" in sql:
            row.update(owner="boss")
        elif "ADD MEMBER [alice]" in sql:
            catalog["members"].add("alice")
        elif "DROP MEMBER [bob]" in sql:
            catalog["members"].remove("bob")

    catalog.update(apply=apply)
    catalog["opts"]["test"] = False
    assert mod.present("team", **desired)["changes"] == preview["changes"]
    assert mod.present("team", **desired)["changes"] == {}
    assert catalog["members"] == {"other", "alice"}
    assert len(catalog["writes"]) == 3


def test_guarded_membership_and_missing_role(catalog):
    principal(catalog)
    assert role.member_present("team", "app")["result"] is False
    principal(catalog, "team", "R", owner="admin")
    catalog["members"].add("app")
    assert role.member_absent("team", "app")["result"] is False
    assert role.member_absent("team", "app", allow_remove=True)["result"] is None
    assert role.absent("team", allow_drop=True)["result"] is False
    assert not catalog["writes"]


def test_protected_and_invisible(catalog):
    principal(catalog, "not_login", "R")
    principal(catalog, "renamed")["principal_id"] = 1
    principal(catalog, "fixed", "R")["is_fixed_role"] = True
    principal(catalog, "dbo", db="Lab")["principal_id"] = 1
    assert login.present("not_login")["result"] is False
    assert login.absent("renamed", allow_drop=True)["result"] is False
    assert login.disabled("renamed")["result"] is False
    assert role.absent("fixed", allow_drop=True)["result"] is False
    assert user.absent("dbo", "Lab", allow_drop=True)["result"] is False
    catalog["visible"] = 0
    assert login.present("hidden")["result"] is False
    assert not catalog["writes"]


def test_create_then_drop(catalog):
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: principal(catalog, kind="U", default_database_name="master",
                                            is_policy_checked=None, is_expiration_checked=None)
    assert login.present("app")["result"] is True
    assert login.present("app")["changes"] == {}
    assert login.absent("app", allow_drop=1)["result"] is False
    catalog["apply"] = lambda sql: catalog["principals"].clear()
    assert login.absent("app", allow_drop=True)["result"] is True
    assert login.absent("app")["changes"] == {}
    assert len(catalog["writes"]) == 2


def test_invalid_or_unverified(catalog):
    principal(catalog, default_database_name="old", is_policy_checked=1, is_expiration_checked=1)
    assert login.present("app", check_policy=False)["result"] is False
    assert login.present("app", login_type="windows")["result"] is False
    catalog["opts"]["test"] = False
    failed = login.present("app", default_database="Lab")
    assert failed["result"] is False and failed["changes"] == {}
    assert len(catalog["writes"]) == 1
    assert not security.manage_principal("app", "unknown")["result"]
    assert not security.manage_principal("app", "login", test=False, confirm=1)["result"]


def test_create_login_profile_preflight_and_no_rotation(catalog):
    assert login.present("app", login_type="sql")["result"] is False
    secret = "Synthetic'password"
    profiles = {"app": {"password": secret}}
    security.__pillar__["win_mssql"] = {"security": {"sql_logins": profiles}}
    preview = login.present("app", login_type="sql")
    assert preview["result"] is None and not catalog["writes"] and secret not in str(preview)
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: principal(catalog, default_database_name="master",
                                            is_policy_checked=1, is_expiration_checked=0)
    result = login.present("app", login_type="sql")
    assert result["result"] and secret not in str(result)
    profiles.clear()
    assert login.present("app", login_type="sql")["changes"] == {}
    assert len(catalog["writes"]) == 1


def test_role_permission_guard_and_partial_readback(catalog):
    row = principal(catalog, "team", "R", owner="original")
    principal(catalog, "boss")
    catalog["grants_on_role"] = [{"permission": "CONTROL"}]
    assert role.present("team", owner="boss")["result"] is False
    catalog["grants_on_role"] = []
    catalog["apply"] = lambda sql: row.update(owner="boss")
    catalog["opts"]["test"] = False
    result = role.present("team", owner="boss", members=["boss"])
    assert result["result"] is False
    assert list(result["changes"]) == ["owner"] and len(catalog["writes"]) == 2


def test_direct_permissions_independent_of_inherited(monkeypatch):
    from saltext.mssql.utils import _permissions as perms

    target = perms.Target("database", "app", database="Lab")
    writes = []
    inherited = {"SELECT": "grant", "UPDATE": "grant", "DELETE": "deny"}
    def query(conn, sql, params):
        assert "grantee_principal_id = ?" in sql and params == (0, 0, 300)
        rows = {300: {"DELETE": "grant"}, 301: inherited}
        return {"rows": [{"permission_name": name, "state": "G" if kind == "grant" else "D",
                          "minor_id": 0, "grantor_principal_id": 1}
                         for name, kind in rows[params[-1]].items()]}

    monkeypatch.setattr(perms, "execute_query", query)
    direct, _ = perms.snapshot(None, target, (300, 0, None))
    names = {key: key for key in inherited}
    desired = {"grant": ["SELECT"], "deny": ["UPDATE"], "revoke": ["DELETE"]}
    for _ in range(2):
        changes = perms.changes_for(target, direct, set(), names, desired, None, False, True, False)
        writes.extend(perms.statements(target, changes))
        for key, change in changes.items():
            if change["new"] is None:
                direct.pop(key)
            else:
                direct[key] = change["new"]
    assert writes == ["REVOKE DELETE FROM [app]", "GRANT SELECT TO [app]", "DENY UPDATE TO [app]"]
    assert direct == {"SELECT": "grant", "UPDATE": "deny"}
    assert inherited["DELETE"] == "deny"


@pytest.mark.parametrize("kind", ["U", "R"])
def test_new_login_readback_requires_requested_type(catalog, kind):
    security.__pillar__["win_mssql"] = {"security": {"sql_logins": {"app": {"password": "synthetic"}}}}
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: principal(catalog, kind=kind)
    result = login.present("app", login_type="sql")
    assert result["result"] is False and not result["changes"]


def test_omitted_creation_type_still_checks_created_identity(catalog):
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: principal(catalog, kind="S")
    result = login.present("app")
    assert result["result"] is False and not result["changes"]


def test_membership_name_case_mismatch_never_false_noop(catalog):
    principal(catalog, "team", "R")
    principal(catalog, "App")
    catalog["members"].add("App")
    result = role.member_absent("team", "app", allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


def test_role_creation_then_membership(catalog):
    principal(catalog)
    catalog["opts"]["test"] = False

    def apply(sql):
        if "CREATE SERVER ROLE" in sql:
            principal(catalog, "team", "R", owner="ops")
        else:
            catalog["members"].add("app")

    catalog["apply"] = apply
    result = role.present("team", members=["app"])
    assert result["result"] and list(result["changes"]) == ["created", "add:app"]
    assert role.present("team", members=["app"])["changes"] == {}
    assert len(catalog["writes"]) == 2


def test_contradictory_membership_guard(catalog):
    principal(catalog)
    principal(catalog, "team", "R")
    result = role.present("team", members=["app"], remove_members=["app"], allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


def test_legacy_execution_boolean_guards(catalog):
    assert not security.set_server_role_member("team", "app", add=0, confirm=True)["result"]
    assert not security.set_login_enabled("app", enabled=None, confirm=True)["result"]
    assert not catalog["writes"]


def test_invalid_policy_combination_when_metadata_hidden(catalog):
    principal(catalog, is_policy_checked=1, is_expiration_checked=None)
    result = login.present("app", check_policy=False)
    assert result["result"] is False and not catalog["writes"]
