"""Database preflight, plan and verified progress."""

import pytest

from saltext.mssql.states import win_mssql_database_mod as state


IDENTITY = {"name": "Lab", "database_id": 5, "database_guid": "11111111-2222-3333-4444-555555555555", "create_date": "2025-01-01T00:00:00"}


@pytest.fixture
def lab(monkeypatch):
    db, calls = {}, []

    def read(*args, **kwargs):
        return {"result": True, "exists": bool(db), "database": db.copy()}

    def write(sql, **kwargs):
        calls.append(sql.split("-- verified target\n")[-1].split(";\nEXEC sys.sp_releaseapplock")[0])
        if sql.startswith("CREATE"):
            db.update(IDENTITY, owner="old", recovery_model="FULL", compatibility_level=150, collation_name="CI")
        elif "SET RECOVERY" in sql:
            db["recovery_model"] = "SIMPLE"
        elif "AUTHORIZATION" in sql:
            return {"result": False, "error": "private diagnostic"}
        return {"result": True}

    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql.database_info": read, "win_mssql.execute": write,
        "win_mssql.server_info": lambda **kw: {"result": True, "server": {"product_version": "15.0.2000.5"}},
    }, raising=False)
    return db, calls


@pytest.mark.parametrize("level", ["150", 105, 149, 160, 170, 150.1, True])
@pytest.mark.parametrize("exists", [True, False])
def test_invalid_level(lab, level, exists):
    db, calls = lab
    if exists:
        db.update(IDENTITY, compatibility_level=140)
    assert state.present("Lab", settings=dict(compatibility_level=level))["result"] is False
    assert not calls


def test_unavailable_version(lab):
    state.__salt__["win_mssql.server_info"] = lambda **kw: {"result": False, "error": "offline"}
    assert not state.present("Lab", settings=dict(compatibility_level=150))["result"] and not lab[1]


def test_plan_and_partial_failure(lab):
    opts = dict(recovery_model="simple", compatibility_level=150, owner="new", collation="CI")
    state.__opts__["test"] = True
    preview = state.present("Lab", settings=opts)
    assert preview["result"] is None and not lab[1]
    assert set(preview["changes"]) == {"database", *opts}
    state.__opts__["test"] = False
    result = state.present("Lab", settings=opts)
    assert result["result"] is False and "private" not in str(result)
    assert result["changes"]["database"] == {"old": None, "new": "Lab"}
    assert result["changes"]["recovery_model"]["new"] == "SIMPLE"
    assert "owner" not in result["changes"]


def test_ignored_alter(lab):
    lab[0].update(IDENTITY, compatibility_level=150)
    result = state.present("Lab", settings=dict(compatibility_level=140))
    assert not result["result"] and "compatibility_level" in result["comment"]
    assert not result["changes"]


def test_preserve_and_repeat(lab):
    db, calls = lab
    assert state.present("Lab", settings=dict(recovery_model="simple"))["result"]
    calls.clear()
    result = state.present("Lab", settings=dict(recovery_model="simple"))
    assert result["result"] and not result["changes"] and not calls
    assert db["owner"] == "old"
    assert not state.present("Lab", settings=dict(recovery_model="FULL", collation="Other"))["result"]
    assert not calls



@pytest.mark.parametrize("flag", [0, 1, None, "false"])
def test_invalid_preview_never_writes(lab, flag):
    state.__opts__["test"] = flag
    assert state.managed("Lab")["result"] is False
    assert not lab[1]


@pytest.mark.parametrize("name", ["MASTER", "model", "tempdb", "msdb", "mssqlsystemresource", "Lab "])
def test_protected_names_never_created(lab, name):
    assert state.present(name)["result"] is False
    assert not lab[1]


@pytest.mark.parametrize("mode", ["create", "alter"])
def test_modes(lab, mode):
    from saltext.mssql.utils._database import reconcile

    db, calls = lab
    opts = dict(mode=mode, settings={"recovery_model": "simple"})
    preview = reconcile(state.__salt__, "Lab", test=True, **opts)
    assert preview["result"] is (mode == "create")
    assert not calls
    if mode == "alter":
        assert reconcile(state.__salt__, "Lab", **opts)["result"] is False
        assert not calls
        db.update(IDENTITY, recovery_model="FULL")
    result = reconcile(state.__salt__, "Lab", **opts)
    assert result["result"] is True
    expected = ["CREATE DATABASE [Lab]"] if mode == "create" else []
    assert calls == expected + ["ALTER DATABASE [Lab] SET RECOVERY SIMPLE"]
    calls.clear()
    repeat = reconcile(state.__salt__, "Lab", **opts)
    assert repeat["result"] is True and not repeat["changes"] and not calls
    db.update(recovery_model="FULL")
    assert reconcile(state.__salt__, "Lab", mode="create", settings={"recovery_model": "simple"})["result"] is False
    assert not calls


@pytest.mark.parametrize("field,value", [("name", "lab"), ("database_id", 6), ("create_date", "later")])
def test_replacement_stops_plan(lab, field, value):
    db, calls = lab
    db.update(IDENTITY, recovery_model="FULL", owner="old")
    write = state.__salt__["win_mssql.execute"]

    def replace(*args, **kwargs):
        result = write(*args, **kwargs)
        db[field] = value
        return result

    state.__salt__["win_mssql.execute"] = replace
    result = state.present("Lab", settings=dict(recovery_model="simple", owner="new"))
    assert result["result"] is False and not result["changes"]
    assert calls == ["ALTER DATABASE [Lab] SET RECOVERY SIMPLE"]


def test_provider_error_not_exposed(lab):
    def fail(*args, **kwargs):
        raise ValueError("private diagnostic")

    state.__salt__["win_mssql.database_info"] = fail
    result = state.present("Lab")
    assert result["result"] is False and "private" not in str(result) and not lab[1]


@pytest.mark.parametrize("bad", [dict(database_id=3), dict(database_id=None), dict(name="LAB"),
                                 dict(create_date=""), dict(recovery_model=None)])
def test_unsafe_inventory_blocks_alter(lab, bad):
    db, calls = lab
    db.update(IDENTITY, recovery_model="FULL")
    db.update(bad)
    result = state.present("Lab", settings=dict(recovery_model="SIMPLE"))
    assert result["result"] is False and not calls


def test_skip_second_write_if_already_satisfied(lab):
    db, calls = lab
    db.update(IDENTITY, recovery_model="FULL", owner="old")
    write = state.__salt__["win_mssql.execute"]

    def update(*args, **kwargs):
        db["owner"] = "new"
        return write(*args, **kwargs)

    state.__salt__["win_mssql.execute"] = update
    result = state.present("Lab", settings=dict(recovery_model="simple", owner="new"))
    assert result["result"] is True and set(result["changes"]) == {"recovery_model"}
    assert calls == ["ALTER DATABASE [Lab] SET RECOVERY SIMPLE"]
