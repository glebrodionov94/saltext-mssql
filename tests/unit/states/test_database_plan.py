"""Database preflight, plan and verified progress."""

import pytest

from saltext.mssql.states import win_mssql_database_mod as state


@pytest.fixture
def lab(monkeypatch):
    db, calls = {}, []

    def read(*args, **kwargs):
        return {"result": True, "exists": bool(db), "database": db.copy()}

    def write(sql, **kwargs):
        calls.append(sql)
        if sql.startswith("CREATE"):
            db.update(owner="old", recovery_model="FULL", compatibility_level=150, collation_name="CI")
        elif "SET RECOVERY" in sql:
            db["recovery_model"] = "SIMPLE"
        elif "AUTHORIZATION" in sql:
            return {"result": False, "error": "denied"}
        return {"result": True}

    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql.database_info": read, "win_mssql.execute": write,
        "win_mssql.server_info": lambda **kw: {"result": True, "server": {"product_version": "15.0.2000.5"}},
    }, raising=False)
    return db, calls


@pytest.mark.parametrize("level", [105, 149, 160, 170, 150.1, True])
@pytest.mark.parametrize("exists", [True, False])
def test_invalid_level(lab, level, exists):
    db, calls = lab
    if exists:
        db.update(compatibility_level=140)
    assert state.present("Lab", compatibility_level=level)["result"] is False
    assert not calls


def test_unavailable_version(lab):
    state.__salt__["win_mssql.server_info"] = lambda **kw: {"result": False, "error": "offline"}
    assert not state.present("Lab", compatibility_level=150)["result"] and not lab[1]


def test_plan_and_partial_failure(lab):
    opts = dict(recovery_model="simple", compatibility_level=150, owner="new", collation="CI")
    state.__opts__["test"] = True
    preview = state.present("Lab", **opts)
    assert preview["result"] is None and not lab[1]
    assert set(preview["changes"]) == {"created", *opts}
    state.__opts__["test"] = False
    result = state.present("Lab", **opts)
    assert result["result"] is False and "denied" in result["comment"]
    assert result["changes"]["created"] == "Lab"
    assert result["changes"]["recovery_model"]["new"] == "SIMPLE"
    assert "owner" not in result["changes"]


def test_ignored_alter(lab):
    lab[0].update(compatibility_level=150)
    result = state.present("Lab", compatibility_level=140)
    assert not result["result"] and "compatibility_level" in result["comment"]
    assert not result["changes"]


def test_preserve_and_repeat(lab):
    db, calls = lab
    assert state.present("Lab", recovery_model="simple")["result"]
    calls.clear()
    result = state.present("Lab", recovery_model="simple")
    assert result["result"] and not result["changes"] and not calls
    assert db["owner"] == "old"
    assert not state.present("Lab", recovery_model="FULL", collation="Other")["result"]
    assert not calls

