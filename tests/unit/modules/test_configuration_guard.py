"""Configuration lifecycle and ODBC compatibility."""

import pytest

from saltext.mssql.modules import win_mssql_configuration_mod as cfg

FLAG = "show advanced options"
TARGET = "cost threshold for parallelism"


class Server:
    def __init__(self):
        self.values = {FLAG: 0, TARGET: 5}
        self.active = self.values.copy()
        self.calls = []
        self.fail = set()
        self.ignore = set()

    def info(self, name, instance):
        return {"result": True, "exists": True, "option": {
            "name": name, "value": self.values[name], "value_in_use": self.active[name],
            "minimum": 0, "maximum": 100, "is_dynamic": True, "is_advanced": name == TARGET,
        }}

    def query(self, conn, sql, params=()):
        return {"rows": [self.info(name, None)["option"] for name in self.values
                         if not params or name == params[0] or self.values[name] != self.active[name]]}

    def nextset(self):
        return False

    def cursor(self):
        return self

    def close(self):
        pass

    def execute(self, sql, args=None):
        self.calls.append(args or sql)
        step = len(self.calls)
        if step in self.fail:
            raise RuntimeError(f"failure {step}")
        if step in self.ignore:
            return
        if args:
            self.values[args[0]] = args[1]
        else:
            assert sql == "RECONFIGURE"
            self.active.update(self.values)


@pytest.fixture
def server(monkeypatch):
    db = Server()
    monkeypatch.setattr(cfg, "__pillar__", {}, raising=False)
    monkeypatch.setattr(cfg, "connect", lambda *_: db)
    return db


@pytest.mark.parametrize("args", [(), (TARGET,)])
def test_numeric_projection(server, monkeypatch, args):
    def query(conn, sql, params=()):
        for field in ("value", "value_in_use", "minimum", "maximum"):
            assert f"CONVERT(bigint, {field}) AS {field}" in sql
        assert not params and "WHERE name" not in sql
        return {"rows": [server.info(TARGET, None)["option"]]}

    monkeypatch.setattr(cfg, "execute_query", query)
    fn = cfg.option_info if args else cfg.options
    assert fn(*args)["result"]


@pytest.fixture
def db(server, monkeypatch):
    monkeypatch.setattr(cfg, "_read_option", server.info)
    monkeypatch.setattr(cfg, "execute_query", server.query)
    return server


def apply():
    return cfg.set_option(TARGET, 6, confirm=True)


@pytest.mark.parametrize("step", [2, 3, 4])
def test_restore_after_failure(db, step):
    db.fail = {step}
    result = apply()
    assert not result["result"] and f"failure {step}" not in str(result)
    assert ("sp_configure failed" if step == 3 else "RECONFIGURE failed") in result["error"]["message"]
    if step == 4:
        # Restoring via RECONFIGURE would also retry the failed target activation.
        assert db.active[TARGET] == 5 and len(db.calls) == 4
        assert result["manual_intervention_required"] and TARGET in result["cleanup_error"]
        return
    assert db.values[FLAG] == db.active[FLAG] == 0
    assert not result["manual_intervention_required"]


def test_both_errors(db):
    db.fail = {3, 4}
    result = apply()
    assert not result["result"] and result["manual_intervention_required"]
    assert "Configuration failed: sp_configure failed" in result["error"]["message"]
    assert "Restore failed: sp_configure failed" in result["cleanup_error"]
    assert "failure 3" not in str(result) and "failure 4" not in str(result)


@pytest.mark.parametrize("step", [5, 6])
def test_unverified_cleanup(db, step):
    db.ignore = {step}
    result = apply()
    assert not result["result"] and result["manual_intervention_required"]


@pytest.mark.parametrize("original", [(0, 1), (1, 0), (None, None), (2, 2)])
def test_ambiguous(db, original):
    db.values[FLAG], db.active[FLAG] = original
    assert not apply()["result"] and not db.calls


def test_unreadable(db, monkeypatch):
    monkeypatch.setattr(cfg, "_read_option", lambda n, i: (
        {"result": False, "error": "unavailable"} if n == FLAG else db.info(n, i)
    ))
    assert not apply()["result"] and not db.calls


def test_enabled_and_direct(db):
    assert cfg.set_option(FLAG, 1, confirm=True)["result"]
    assert apply()["result"]
    assert db.calls == [(FLAG, 1), "RECONFIGURE", (TARGET, 6), "RECONFIGURE"]
    assert db.active[FLAG] == 1


def test_success_and_repeat(db):
    assert apply()["result"]
    assert db.active == db.values == {FLAG: 0, TARGET: 6}
    db.calls.clear()
    assert apply()["result"] and not db.calls


def test_target_not_applied(db):
    db.ignore = {3}
    assert not apply()["result"] and db.active[FLAG] == 0
