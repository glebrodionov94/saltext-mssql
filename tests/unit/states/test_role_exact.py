"""Exact direct membership through the public states and execution planner."""

import pytest

from saltext.mssql.modules import win_mssql_security_mod as security
from saltext.mssql.states import win_mssql_database_role_mod as dbrole
from saltext.mssql.states import win_mssql_role_mod as role

from .test_principals import catalog as catalog
from .test_principals import principal


@pytest.mark.parametrize("database", [None, "Lab"])
def test_exact_preview_apply_repeat(catalog, database):
    db = database or "master"
    state = dbrole if database else role
    kwargs = {"database": database} if database else {}
    principal(catalog, "team", "R", db)
    for member in ("keep", "zed", "alice", "new"):
        principal(catalog, member, db=db)
    catalog["members"].update(["zed", "keep", "alice"])
    desired = dict(settings={"members": ["new", "keep"]}, **kwargs)
    assert state.present("team", **desired)["changes"] == {"members": {"new": {"old": False, "new": True}}}
    assert state.present("team", exact=True, **desired)["result"] is False
    desired.update(exact=True, allow_remove=True)
    preview = state.present("team", **desired)
    assert preview["result"] is None and not catalog["writes"]
    assert list(preview["changes"]["members"]) == ["new", "alice", "zed"]
    assert [v["new"] for v in preview["changes"]["members"].values()] == [True, False, False]

    def apply(sql):
        member = sql.split(" MEMBER [")[1][:-1]
        if "ADD MEMBER" in sql:
            catalog["members"].add(member)
        else:
            catalog["members"].remove(member)

    catalog["apply"] = apply
    catalog["opts"]["test"] = False
    applied = state.present("team", **desired)
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    assert catalog["members"] == {"keep", "new"}
    repeat = state.present("team", **desired)
    assert repeat["result"] is True and not repeat["changes"]
    noun = "ROLE" if database else "SERVER ROLE"
    assert catalog["writes"] == [
        (db, f"ALTER {noun} [team] {action} MEMBER [{member}]")
        for action, member in [("ADD", "new"), ("DROP", "alice"), ("DROP", "zed")]
    ]


@pytest.mark.parametrize("options", [
    {}, {"members": "app"}, {"members": [], "remove_members": []},
    {"members": ["missing"]}, {"members": ["app", "app"]},
    {"members": [], "exact": 1}, {"members": [], "exact": "false"},
    {"members": [], "allow_remove": 1}, {"members": [], "allow_remove": False},
])
def test_invalid_exact_never_writes(catalog, options):
    principal(catalog, "team", "R")
    principal(catalog)
    catalog["members"].add("app")
    catalog["opts"]["test"] = False
    desired = {"exact": True, "allow_remove": True, **options}
    desired["settings"] = {k: desired.pop(k) for k in ("members", "remove_members") if k in desired}
    assert role.present("team", **desired)["result"] is False
    assert not catalog["writes"]


@pytest.mark.parametrize("name", ["public", "fixed", "##internal"])
def test_reject_protected_role_even_without_drift(catalog, name):
    principal(catalog, name, "R")["is_fixed_role"] = name == "fixed"
    assert role.present(name, exact=True, settings={"members": []}, allow_remove=True)["result"] is False
    assert not catalog["writes"]


@pytest.mark.parametrize("member", ["public", "fixed", "##internal"])
def test_protected_edge_stops_whole_plan(catalog, member):
    principal(catalog, "team", "R")
    principal(catalog, member, "R")["is_fixed_role"] = member == "fixed"
    principal(catalog)
    catalog["members"].add(member)
    catalog["opts"]["test"] = False
    result = role.present("team", exact=True, settings={"members": ["app"]}, allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("rows", [
    {}, [{"name": None, "member_principal_id": 301}],
    [{"name": "app", "member_principal_id": 555}],
    [{"name": "unknown", "member_principal_id": 302}],
])
def test_incomplete_edges(catalog, rows):
    principal(catalog, "team", "R")
    principal(catalog)
    catalog["member_rows"] = rows
    result = role.present("team", exact=True, settings={"members": []}, allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


def test_preview_rejects_membership_change_during_lookup(catalog, monkeypatch):
    principal(catalog, "team", "R")
    principal(catalog)
    catalog["members"].add("app")
    query = security._query

    def read(sql, params, instance_name, database):
        rows = query(sql, params, instance_name, database)
        if params == ("app",):
            catalog["members"].clear()
        return rows

    monkeypatch.setattr(security, "_query", read)
    result = role.present("team", exact=True, settings={"members": []}, allow_remove=True)
    assert result["result"] is False and not result["changes"] and not catalog["writes"]


def test_exact_create_then_deliberately_empty(catalog):
    principal(catalog, db="Lab")
    desired = dict(database="Lab", exact=True, settings={"members": ["app"]})
    preview = dbrole.present("team", **desired)
    assert preview["changes"] == {
        "exists": {"old": False, "new": True}, "members": {"app": {"old": False, "new": True}}}
    assert not catalog["writes"]

    def apply(sql):
        if sql.startswith("CREATE"):
            principal(catalog, "team", "R", "Lab")
        elif "ADD MEMBER" in sql:
            catalog["members"].add("app")
        else:
            catalog["members"].remove("app")

    catalog["apply"] = apply
    catalog["opts"]["test"] = False
    assert dbrole.present("team", **desired)["changes"] == preview["changes"]
    assert dbrole.present("team", **desired)["result"] is True
    desired.update(settings={"members": []}, allow_remove=True)
    assert dbrole.present("team", **desired)["changes"] == {"members": {"app": {"old": True, "new": False}}}
    assert not catalog["members"]
    assert dbrole.present("team", **desired)["changes"] == {}
    assert len(catalog["writes"]) == 3


def test_no_removal_after_unexpected_addition(catalog):
    principal(catalog, "team", "R")
    for member in ("old", "new", "unexpected"):
        principal(catalog, member)
    catalog["members"].add("old")
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: catalog["members"].update(["new", "unexpected"])
    result = role.present("team", settings={"members": ["new"]}, exact=True, allow_remove=True)
    assert result["result"] is False
    assert catalog["writes"] == [("master", "ALTER SERVER ROLE [team] ADD MEMBER [new]")]


@pytest.mark.parametrize("drift", ["visibility", "identity", "edge"])
def test_recheck_refuses_before_write(catalog, monkeypatch, drift):
    principal(catalog, "team", "R")
    target = principal(catalog)
    principal(catalog, "other")
    catalog["members"].add("app")
    catalog["opts"]["test"] = False
    query = security._query
    reads = 0

    def read(sql, params, instance_name, database):
        nonlocal reads
        if "AS visible" in sql:
            reads += 1
            if reads == 2:
                if drift == "visibility":
                    catalog["visible"] = 0
                elif drift == "identity":
                    target["sid"] = "bb"
                else:
                    catalog["members"].add("other")
        return query(sql, params, instance_name, database)

    monkeypatch.setattr(security, "_query", read)
    result = role.present("team", settings={"members": []}, exact=True, allow_remove=True)
    assert reads == 2 and result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("collision", ["case", "identity"])
def test_ambiguous_names_cannot_authorize_removal(catalog, collision):
    principal(catalog, "team", "R")
    app = principal(catalog)
    other = principal(catalog, "APP" if collision == "case" else "new")
    catalog["members"].add("app")
    if collision == "case":
        catalog["members"].add("APP")
        desired = ["app"]
    else:
        other["principal_id"] = app["principal_id"]
        desired = ["new"]
    catalog["opts"]["test"] = False
    result = role.present("team", settings={"members": desired}, exact=True, allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("database", [None, "Lab"])
def test_partial_rejects_case_collision_before_first_write(catalog, database):
    for name in ("App", "app"):
        principal(catalog, name, db=database or "master")
    principal(catalog, "team", "R", database or "master")
    for preview in (True, False):
        catalog["opts"]["test"] = preview
        kwargs = {"database": database} if database else {}
        result = (dbrole if database else role).present("team", settings={"members": ["App", "app"]}, **kwargs)
        assert result["result"] is False and "Ambiguous" in result["comment"]
        assert not catalog["writes"]
