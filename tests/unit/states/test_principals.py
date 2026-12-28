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
            rows = [{"visible": data["visible"], "database_name": data.get("actual_db", database),
                     "database_id": data.get("database_id", 7)}]
        elif "_permissions" in sql:
            rows = data.get("grants_on_role", [])
        elif "role_members" in sql:
            rows = data.get("member_rows")
            if rows is None:
                rows = [
                    {"name": name, "member_principal_id": data["principals"][database, name]["principal_id"]}
                    for name in data["members"]
                ]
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
    row = dict(name=name, type=kind, principal_id=300 + len(catalog["principals"]), is_fixed_role=False,
               sid=name.encode().hex(), create_date="2025-01-01T00:00:00", **properties)
    catalog["principals"][db, name] = row
    return row


@pytest.mark.parametrize("test", [True, False])
@pytest.mark.parametrize("kind,expected", [(None, "failed"), ("U", "failed"), ("S", "noop")])
def test_password_profile_requires_resolved_sql_login(catalog, test, kind, expected):
    if kind:
        principal(catalog, kind=kind)
    result = security.manage_principal("app", "login", password_profile="not-needed",
                                       test=test, confirm=not test)
    assert not catalog["writes"] and not result["changes"] and "plan" not in result
    assert result["status"] == expected
    if expected == "failed":
        assert result["error"]["code"] == "planning_failed"
        assert "require SQL logins" in result["comment"]


def test_login_drift_and_repeat(catalog):
    row = principal(catalog, default_database_name="old", is_policy_checked=0,
                    is_expiration_checked=0)
    assert login.present("app")["changes"] == {}
    desired = dict(settings=dict(login_type="sql", default_database="Lab]1", check_policy=True,
                                 check_expiration=True), password_profile="not-needed")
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
    output = security.create_login("app", {"login_type": "sql"}, confirm=True)
    assert output["result"] is False and secret in catalog["writes"][0][1]
    assert secret not in str(output) + caplog.text


@pytest.mark.parametrize("value", [False, "true", 1, None])
def test_mapping_requires_explicit_consent(catalog, value):
    principal(catalog, db="Lab", login_name="old", default_schema_name="dbo", authentication_type=1)
    principal(catalog, "new")
    result = user.present("app", "Lab", {"login_name": "new", "default_schema": "sales"}, allow_remap=value)
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("status", ["applied", "uncertain"])
def test_remap_preserves_public_user_target(catalog, status):
    row = principal(catalog, db="Lab", login_name="old", authentication_type=1)
    login_row = principal(catalog, "new")
    if status == "applied":
        catalog["apply"] = lambda sql: row.update(login_name="new", sid=login_row["sid"])
    target = dict(name="app", kind="user", database="Lab", instance_name="Named")
    result = security.manage_principal(**target, settings={"login_name": "new"},
                                       allow_remap=True, test=False, confirm=True)
    assert result["status"] == status
    assert len(catalog["writes"]) == 1
    assert result["target"] == target


def test_user_remap_and_schema(catalog):
    row = principal(catalog, db="Lab", login_name="old", default_schema_name="dbo",
                    authentication_type=1)
    principal(catalog, "new")
    assert user.present("app", "Lab")["changes"] == {}
    desired = dict(settings=dict(login_name="new", default_schema="sales"), allow_remap=True)
    preview = user.present("app", "Lab", **desired)
    assert preview["result"] is None and not catalog["writes"]
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: row.update(login_name="new", default_schema_name="sales",
                                               sid=catalog["principals"]["master", "new"]["sid"])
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
    desired = dict(settings=dict(owner="boss", members=["alice"], remove_members=["bob"]), **kwargs)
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
    assert login.present("app", settings={"check_policy": False})["result"] is False
    assert login.present("app", settings={"login_type": "windows"})["result"] is False
    catalog["opts"]["test"] = False
    failed = login.present("app", settings={"default_database": "Lab"})
    assert failed["result"] is False and failed["changes"] == {}
    assert len(catalog["writes"]) == 1
    assert not security.manage_principal("app", "unknown")["result"]
    assert not security.manage_principal("app", "login", test=False, confirm=1)["result"]


def test_create_login_profile_preflight_and_no_rotation(catalog):
    assert login.present("app", settings={"login_type": "sql"})["result"] is False
    secret = "Synthetic'password"
    profiles = {"app": {"password": secret}}
    security.__pillar__["win_mssql"] = {"security": {"sql_logins": profiles}}
    preview = login.present("app", settings={"login_type": "sql"})
    assert preview["result"] is None and not catalog["writes"] and secret not in str(preview)
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: principal(catalog, default_database_name="master",
                                            is_policy_checked=1, is_expiration_checked=0)
    result = login.present("app", settings={"login_type": "sql"})
    assert result["result"] and secret not in str(result)
    profiles.clear()
    assert login.present("app", settings={"login_type": "sql"})["changes"] == {}
    assert len(catalog["writes"]) == 1


def test_role_permission_guard_and_partial_readback(catalog):
    row = principal(catalog, "team", "R", owner="original")
    principal(catalog, "boss")
    catalog["grants_on_role"] = [{"permission": "CONTROL"}]
    assert role.present("team", settings={"owner": "boss"})["result"] is False
    catalog["grants_on_role"] = []
    catalog["apply"] = lambda sql: row.update(owner="boss")
    catalog["opts"]["test"] = False
    result = role.present("team", settings={"owner": "boss", "members": ["boss"]})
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
                          "minor_id": 0, "grantor_principal_id": 1,
                          "class": 0, "major_id": 0, "grantee_principal_id": 300}
                         for name, kind in rows[params[-1]].items()]}

    monkeypatch.setattr(perms, "execute_query", query)
    direct, _ = perms.snapshot(None, target, perms._Identity(300, 0, 7, None, None, "S", "aa", "2025-01-01T00:00:00"))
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
    result = login.present("app", settings={"login_type": "sql"})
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
    result = role.present("team", settings={"members": ["app"]})
    assert result["result"] and result["changes"] == {
        "exists": {"old": False, "new": True}, "members": {"app": {"old": False, "new": True}}}
    assert role.present("team", settings={"members": ["app"]})["changes"] == {}
    assert len(catalog["writes"]) == 2


def test_contradictory_membership_guard(catalog):
    principal(catalog)
    principal(catalog, "team", "R")
    result = role.present("team", settings={"members": ["app"], "remove_members": ["app"]}, allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


def test_legacy_execution_boolean_guards(catalog):
    assert not security.set_server_role_member("team", "app", add=0, confirm=True)["result"]
    assert not security.set_login_enabled("app", enabled=None, confirm=True)["result"]
    assert not catalog["writes"]


def test_invalid_policy_combination_when_metadata_hidden(catalog):
    principal(catalog, is_policy_checked=1, is_expiration_checked=None)
    result = login.present("app", settings={"check_policy": False})
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("field,value", [
    ("is_disabled", None), ("is_disabled", "0"), ("principal_id", 0),
    ("principal_id", True), ("sid", None), ("create_date", None),
    ("sid", "not-hex"), ("sid", " "), ("create_date", "unknown"),
])
def test_invalid_login_evidence_cannot_authorize_alter(catalog, field, value):
    row = principal(catalog, is_disabled=False)
    row[field] = value
    catalog["opts"]["test"] = False
    result = login.enabled("app") if value == "0" else login.disabled("app")
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("field,value", [("is_fixed_role", None), ("is_fixed_role", 0.0)])
def test_unknown_fixed_flag_cannot_authorize_drop(catalog, field, value):
    principal(catalog, "team", "R")[field] = value
    catalog["opts"]["test"] = False
    result = role.absent("team", allow_drop=True)
    assert result["result"] is False and not catalog["writes"]


def test_database_catalog_spelling_must_match_before_drop(catalog):
    principal(catalog, db="Lab")
    catalog["actual_db"] = "Láb"
    catalog["opts"]["test"] = False
    result = user.absent("app", "Lab", allow_drop=True)
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("value", [2, "0", 0.0])
def test_invalid_expiration_cannot_authorize_policy_change(catalog, value):
    principal(catalog, is_policy_checked=0, is_expiration_checked=value)
    catalog["opts"]["test"] = False
    result = login.present("app", settings={"check_policy": True})
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("principal_name", ["team", "alice", "bob"])
@pytest.mark.parametrize("field,value", [
    ("principal_id", 902), ("sid", "cafebabe"), ("create_date", "2026-01-02T00:00:00"),
])
def test_replacement_stops_role_sequence(catalog, principal_name, field, value):
    principal(catalog, "team", "R")
    principal(catalog, "alice")
    principal(catalog, "bob")

    def apply(sql):
        catalog["members"].add("alice" if "[alice]" in sql else "bob")
        catalog["principals"]["master", principal_name][field] = value

    catalog.update(apply=apply)
    catalog["opts"]["test"] = False
    result = role.present("team", settings={"members": ["alice", "bob"]})
    assert result["result"] is False and not result["changes"]
    assert catalog["writes"] == [("master", "ALTER SERVER ROLE [team] ADD MEMBER [alice]")]


def test_replacement_before_first_write(catalog, monkeypatch):
    row = principal(catalog, is_disabled=False)
    query = security._query
    reads = []

    def replacing_query(*args):
        if args[1] == ("app",):
            if reads:
                row["sid"] = "bbcc"
            reads.append(True)
        return query(*args)

    monkeypatch.setattr(security, "_query", replacing_query)
    catalog["opts"]["test"] = False
    result = login.disabled("app")
    assert result["result"] is False and not catalog["writes"]


def test_replacement_cannot_verify_alter(catalog):
    row = principal(catalog, is_disabled=False)
    catalog["apply"] = lambda sql: row.update(is_disabled=True, sid="aabb")
    catalog["opts"]["test"] = False
    result = login.disabled("app")
    assert result["result"] is False and not result["changes"]
    assert len(catalog["writes"]) == 1


@pytest.mark.parametrize("kind,auth,login_name", [
    ("S", 3, "old"), ("U", 1, "old"), ("S", True, "old"), ("S", 1, "new"),
])
def test_mapping_rejects_inconsistent_login_evidence(catalog, kind, auth, login_name):
    principal(catalog, db="Lab", kind=kind, authentication_type=auth,
              login_name=login_name, default_schema_name="dbo")
    principal(catalog, "new", kind)
    catalog["opts"]["test"] = False
    result = user.present("app", "Lab", {"login_name": "new", "default_schema": "sales"}, allow_remap=True)
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("kind,auth,mapped,valid", [
    ("S", 0, None, True), ("S", 2, None, False), ("S", 1, "app", False),
    ("U", 3, None, False), ("S", None, None, False), ("S", 0, "app", False),
])
def test_without_login_requires_loginless_readback(catalog, kind, auth, mapped, valid):
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: principal(catalog, db="Lab", kind=kind,
                                            login_name=mapped, authentication_type=auth)
    result = user.present("app", "Lab")
    assert result["result"] is valid and bool(result["changes"]) is valid
    assert catalog["writes"] == [("Lab", "CREATE USER [app] WITHOUT LOGIN")]
    # Omitted mapping on existing users still means unmanaged.
    assert user.present("app", "Lab")["changes"] == {}
    assert len(catalog["writes"]) == 1


def test_remap_requires_target_sid_not_just_name(catalog):
    row = principal(catalog, db="Lab", login_name="old", authentication_type=1)
    principal(catalog, "new")
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: row.update(login_name="new")
    result = user.present("app", "Lab", {"login_name": "new"}, allow_remap=True)
    assert result["result"] is False and not result["changes"]
    assert len(catalog["writes"]) == 1


@pytest.mark.parametrize("operation,args", [
    (security.drop_login, ("renamed",)),
    (security.set_login_enabled, ("renamed", False)),
    (security.set_server_role_member, ("team", "renamed")),
    (security.drop_server_role, ("team",)),
    (security.create_server_role, ("new", "")),
    (security.create_database_user, ("new", "Lab", "")),
    (security.map_database_user, ("app", "app", "Lab")),
    (security.drop_database_user, ("dbo", "Lab")),
    (security.create_database_role, ("new", "Lab", "")),
    (security.drop_database_role, ("team", "Lab")),
    (security.set_database_role_member, ("team", "dbo", "Lab")),
    (security.create_login, (" app",)),
])
def test_direct_ddl_cannot_bypass_principal_guards(catalog, operation, args):
    principal(catalog, "renamed", is_disabled=False)["principal_id"] = 1
    principal(catalog, "team", "R")["is_fixed_role"] = True
    principal(catalog, "team", "R", "Lab")["is_fixed_role"] = True
    principal(catalog, "dbo", db="Lab")["principal_id"] = 1
    principal(catalog, "app")
    principal(catalog, "app", db="Lab", authentication_type=2, login_name=None)
    result = operation(*args, confirm=True)
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("operation,args", [
    (security.create_login, ("new",)), (security.drop_login, ("app",)),
    (security.set_login_enabled, ("app", False)),
    (security.set_server_role_member, ("team", "app")),
    (security.create_database_user, ("new", "Lab")),
])
def test_direct_ddl_requires_visible_metadata(catalog, operation, args):
    principal(catalog, is_disabled=False)
    principal(catalog, "team", "R")
    catalog["visible"] = None
    assert operation(*args, confirm=True)["result"] is False
    assert not catalog["writes"]


@pytest.mark.parametrize("name", [r"NT SERVICE\Example", r"NT AUTHORITY\Example", "##example##"])
def test_protected_names_are_guarded_even_before_creation(catalog, name):
    catalog["opts"]["test"] = False
    assert login.present(name)["result"] is False and not catalog["writes"]


def test_membership_only_never_transfers_ownership(catalog):
    principal(catalog, "team", "R", owner="ops")
    principal(catalog, "app")
    result = security.manage_principal("team", "server_role", test=False, confirm=True,
                                       action="membership", settings={"owner": "app"})
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("member_rows", [
    [{"name": "app", "member_principal_id": 754}],
    [{"name": "app", "member_principal_id": 301}] * 2,
    [{"name": "app", "member_principal_id": None}],
])
def test_ambiguous_member_evidence_blocks_removal(catalog, member_rows):
    principal(catalog, "team", "R")
    principal(catalog)
    catalog["member_rows"] = member_rows
    catalog["opts"]["test"] = False
    result = role.member_absent("team", "app", allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("db,permission_class", [("master", 101), ("Lab", 4)])
def test_permissions_on_role_scoped_before_owner_change(catalog, monkeypatch, db, permission_class):
    row = principal(catalog, "team", "R", db, owner="ops")
    principal(catalog, "app", db=db)
    query = security._query
    probes = []

    def recorded(sql, params, instance, database):
        if "_permissions" in sql:
            probes.append((database, params))
            assert "class = ? AND major_id = ?" in sql
            assert "grantee_principal_id" not in sql
            return {"rows": [{"permission_on_role": 1}]}
        return query(sql, params, instance, database)

    monkeypatch.setattr(security, "_query", recorded)
    catalog["opts"]["test"] = False
    result = (role.present("team", settings={"owner": "app"}) if db == "master" else
              dbrole.present("team", db, settings={"owner": "app"}))
    assert probes == [(db, (permission_class, row["principal_id"]))]
    assert result["result"] is False and "permissions ON" in result["comment"]
    assert not catalog["writes"]


@pytest.mark.parametrize("database_id", [None, 0, True, 9])
def test_database_replacement_before_user_create(catalog, monkeypatch, database_id):
    query = security._query

    def replaced(*args):
        rows = query(*args)
        catalog["database_id"] = database_id
        return rows

    monkeypatch.setattr(security, "_query", replaced)
    catalog["opts"]["test"] = False
    result = user.present("app", "Lab")
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("columns", [[], ["name", "name"]])
def test_unreadable_catalog_is_not_absence(monkeypatch, columns):
    from unittest.mock import Mock

    connection = Mock()
    run = Mock(return_value={"result": False})
    monkeypatch.setattr(security, "__pillar__", {}, raising=False)
    monkeypatch.setattr(security, "connect", lambda *args: connection)
    monkeypatch.setattr(security, "_run", run)

    def read(conn, sql, params):
        if "AS visible" in sql:
            return {"columns": ["visible"], "rows": [{"visible": 1}]}
        return {"columns": columns, "rows": []}

    monkeypatch.setattr(security, "execute_query", read)
    result = security.create_server_role("team", confirm=True)
    assert result["result"] is False
    run.assert_not_called()


@pytest.mark.parametrize("database", [None, "Lab"])
def test_created_role_must_not_be_fixed_before_granting_membership(catalog, database):
    db = database or "master"
    principal(catalog, db=db)
    catalog["opts"]["test"] = False

    def apply(sql):
        if "CREATE" in sql:
            principal(catalog, "team", "R", db)["is_fixed_role"] = True
        else:
            catalog["members"].add("app")

    catalog["apply"] = apply
    result = (dbrole.present("team", db, settings={"members": ["app"]}) if database else
              role.present("team", settings={"members": ["app"]}))
    assert result["result"] is False and not result["changes"]
    assert len(catalog["writes"]) == 1 and not catalog["members"]


@pytest.mark.parametrize("operation,args,db,statement", [
    (security.drop_login, ("app",), "master", "DROP LOGIN [app]"),
    (security.create_database_user, ("u", "Lab", "app"), "Lab", "CREATE USER [u] FOR LOGIN [app]"),
    (security.map_database_user, ("u1", "app", "Lab"), "Lab", "ALTER USER [u1] WITH LOGIN = [app]"),
    (security.drop_database_user, ("u1", "Lab"), "Lab", "DROP USER [u1]"),
    (security.create_database_role, ("new", "Lab", "u1"), "Lab", "CREATE ROLE [new] AUTHORIZATION [u1]"),
    (security.drop_database_role, ("team", "Lab"), "Lab", "DROP ROLE [team]"),
    (security.set_database_role_member, ("team", "u1", "Lab"), "Lab", "ALTER ROLE [team] ADD MEMBER [u1]"),
    (security.set_server_role_member, ("team", "app"), "master", "ALTER SERVER ROLE [team] ADD MEMBER [app]"),
])
def test_direct_ddl_keeps_scope_and_action(catalog, operation, args, db, statement):
    principal(catalog)
    principal(catalog, "u1", db="Lab", login_name="old", authentication_type=1)
    principal(catalog, "team", "R", db)
    result = operation(*args, confirm=True)
    assert result["result"] is True
    assert catalog["writes"] == [(db, statement)]


def test_direct_map_cannot_create_missing_user(catalog):
    principal(catalog)
    result = security.map_database_user("missing", "app", "Lab", confirm=True)
    assert result["result"] is False and not catalog["writes"]



def test_role_cannot_become_fixed_between_member_changes(catalog):
    row = principal(catalog, "team", "R")
    principal(catalog, "alice")
    principal(catalog, "bob")

    def apply(sql):
        catalog["members"].add("alice" if "[alice]" in sql else "bob")
        row["is_fixed_role"] = True

    catalog["apply"] = apply
    catalog["opts"]["test"] = False
    result = role.present("team", settings={"members": ["alice", "bob"]})
    assert result["result"] is False and not result["changes"]
    assert len(catalog["writes"]) == 1


def test_principal_partial_status(catalog):
    principal(catalog, "team", "R")
    for member in ("alice", "bob"):
        principal(catalog, member)
    opts = {"members": ["alice", "bob"]}
    plan = security.manage_principal("team", "server_role", settings=opts)
    assert plan["status"] == "planned" and plan["changes"] == {}
    catalog["apply"] = lambda sql: catalog["members"].add("alice")
    result = security.manage_principal("team", "server_role", settings=opts, test=False, confirm=True)
    assert result["status"] == "uncertain" and not result["result"]
    assert result["error"]["stage"] == "readback"
    assert list(plan["plan"]["members"]) == ["alice", "bob"] and "plan" not in result
    assert result["changes"] == {"members": {"alice": {"old": False, "new": True}}}
    assert len(catalog["writes"]) == 2


def test_direct_mapping_metadata(catalog):
    login_row = principal(catalog)
    row = principal(catalog, "u", db="Lab", login_name="old", authentication_type=1)
    changed = security.map_database_user("u", "app", "Lab", confirm=True)
    assert changed["attempted"] and not changed["verified"] and changed["name"] == "u"
    row.update(login_name="app", sid=login_row["sid"])
    noop = security.map_database_user("u", "app", "Lab", confirm=True)
    assert not noop["attempted"] and noop["verified"] and "rowcount" not in noop
    assert len(catalog["writes"]) == 1


@pytest.mark.parametrize("db", [None, "Lab"])
def test_strict_membership_requires_both_nodes(catalog, db):
    probe = security.database_role_membership if db else security.server_role_membership
    args = ("team", "app", db) if db else ("team", "app")
    assert not probe(*args)["result"]
    principal(catalog, "team", "R", db or "master")
    assert not probe(*args)["result"]
    principal(catalog, db=db or "master")
    assert probe(*args)["is_member"] is False
    catalog["members"].add("app")
    assert probe(*args)["is_member"] is True
    catalog["visible"] = 0
    assert not probe(*args)["result"]


@pytest.mark.parametrize("kind,db", [("login", None), ("user", "Lab"),
                                     ("server_role", None), ("database_role", "Lab")])
def test_catalog_settings_round_trip(catalog, monkeypatch, kind, db):
    is_role = kind.endswith("role")
    principal(catalog, "app", db=db or "master", kind="R" if is_role else "S",
              owner="lead", authentication_type=0, login_name=None, default_schema_name="reports",
              default_database_name="master", is_policy_checked=1, is_expiration_checked=0)
    principal(catalog, "lead", db=db or "master")
    row = {"name": "app", "catalog_visible": 1, "supported": 1}
    if is_role:
        row.update(owner="lead")
    elif db:
        row.update(user_type="SQL_USER", authentication_type=0, login_name=None,
                   default_schema_name="reports", mapped_type=None)
    else:
        row.update(login_type="SQL_LOGIN", is_disabled=0, default_database_name="master",
                   is_policy_checked=1, is_expiration_checked=0)
    with monkeypatch.context() as reader:
        reader.setattr(security, "_query", lambda *_: {"rows": [row]})
        info = getattr(security, ("database_user" if kind == "user" else kind) + "_info")
        item = info("app", include_settings=True, **({"database": db} if db else {}))
    settings = item["item"]["settings"]
    assert settings and not {"allow_drop", "exact", "password_profile"}.intersection(settings)
    for test in (True, False):
        reply = security.manage_principal("app", kind, database=db, settings=settings,
                                          test=test, confirm=not test)
        assert reply["status"] == "noop" and reply["changes"] == {}
    assert not catalog["writes"]


@pytest.mark.parametrize("flag", ["absent", "allow_drop"])
def test_present_does_not_accept_removal_flags(catalog, flag):
    result = security.manage_principal("app", "login", settings={flag: False}, test=False, confirm=True)
    assert result["result"] is False and not catalog["writes"]


def test_one_shot_preflight_is_not_an_attempt(catalog):
    for result in (security.drop_login("app"), security.drop_login("app", confirm=True)):
        assert result["result"] is False and result["status"] == "failed"
        assert not result["attempted"] and not result["verified"]
    assert not catalog["writes"]

@pytest.mark.parametrize("settings", [None, [], {"login_type": None}, {"check_policy": 0},
                                      {"allow_drop": True}, {"password": "synthetic"}])
def test_invalid_settings_before_read(catalog, monkeypatch, settings):
    monkeypatch.setattr(security, "_query", lambda *_: pytest.fail("unexpected read"))
    result = security.manage_principal("app", "login", settings=settings)
    assert result["status"] == "failed" and result["error"]["stage"] == "validate"
    assert "synthetic" not in repr(result)
    assert not catalog["writes"]


def test_create_login_final_preflight_refusal_is_not_uncertain(catalog, monkeypatch):
    def reject(*args, **kwargs):
        raise security._security.Refusal("metadata changed")

    monkeypatch.setattr(security, "_direct_plan", reject)
    result = security.manage_principal("app", "login", test=False, confirm=True)
    assert not catalog["writes"] and result["status"] == "failed"
    assert result["error"]["stage"] == "plan" and not result["changes"]


@pytest.mark.parametrize("invalid", [1, 0, None, "false"])
def test_invalid_state_test_flag_never_dispatches(catalog, monkeypatch, invalid):
    catalog["opts"]["test"] = invalid
    monkeypatch.setitem(login.__salt__, "win_mssql_security.manage_principal",
                        lambda *_a, **_kw: pytest.fail("unexpected dispatch"))
    assert login.present("app")["result"] is False
    assert not catalog["writes"]
