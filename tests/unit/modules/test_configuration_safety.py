"""Instance-wide configuration safety using a recording ODBC boundary."""

import pytest

from saltext.mssql.modules import win_mssql_configuration_mod as cfg
from saltext.mssql.states import win_mssql_configuration_mod as state

FLAG = "show advanced options"
TARGET = "cost threshold for parallelism"
OTHER = "xp_cmdshell"


def option(name, value, active, dynamic=True, advanced=False):
    return dict(name=name, value=value, value_in_use=active, minimum=0, maximum=100,
                is_dynamic=dynamic, is_advanced=advanced)


class Server:
    def __init__(self):
        self.rows = {FLAG: option(FLAG, 0, 0), TARGET: option(TARGET, 5, 5, advanced=True),
                     OTHER: option(OTHER, 0, 0)}
        self.calls = []

    def query(self, conn, sql, params=()):
        assert conn is self and "FROM sys.configurations" in sql
        return {"rows": [r.copy() for r in self.rows.values()
                         if not params or r["name"] == params[0] or
                         (" OR " in sql and r["value"] != r["value_in_use"])]}

    def nextset(self):
        return False

    def cursor(self):
        return self

    def close(self):
        pass

    def execute(self, sql, args=None):
        self.calls.append(args or sql)
        if args:
            self.rows[args[0]]["value"] = args[1]
        else:
            assert sql == "RECONFIGURE"
            for row in self.rows.values():
                if row["is_dynamic"]:
                    row["value_in_use"] = row["value"]


@pytest.fixture
def db(monkeypatch):
    server = Server()
    monkeypatch.setattr(cfg, "__pillar__", {}, raising=False)
    monkeypatch.setattr(cfg, "connect", lambda *_: server)
    monkeypatch.setattr(cfg, "execute_query", server.query)
    monkeypatch.setattr(state, "__opts__", {"test": True}, raising=False)
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_configuration.option_info": cfg.option_info,
        "win_mssql_configuration.set_option": cfg.set_option,
    }, raising=False)
    return server


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("dynamic", [False, True])
def test_pending_unrelated_option(db, preview, dynamic):
    db.rows[OTHER].update(value=1, is_dynamic=dynamic)
    result = state.managed(TARGET, 6) if preview else cfg.set_option(TARGET, 6, confirm=True)
    assert result["result"] is False, db.calls
    assert OTHER in str(result) and not db.calls
    assert db.rows[OTHER]["value_in_use"] == 0


@pytest.mark.parametrize("step", [1, 2, 3, 4, 5])
def test_pending_appears_during_write(db, step, monkeypatch):
    execute = db.execute

    def drift(sql, args=None):
        execute(sql, args)
        if len(db.calls) == step:
            db.rows[OTHER]["value"] = 1

    monkeypatch.setattr(db, "execute", drift)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert db.rows[OTHER]["value_in_use"] == 0, db.calls
    assert not result["result"] and OTHER in result["error"]["message"]
    assert len(db.calls) == step and result["manual_intervention_required"]


def test_restore_does_not_retry_failed_reconfigure(db, monkeypatch):
    execute = db.execute

    def refuse(sql, args=None):
        if len(db.calls) == 3:
            db.calls.append(sql)
            raise RuntimeError("reconfigure refused")
        execute(sql, args)

    monkeypatch.setattr(db, "execute", refuse)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert db.rows[TARGET]["value_in_use"] == 5, db.calls
    assert result["manual_intervention_required"] and "RECONFIGURE failed" in result["error"]["message"] and "reconfigure refused" not in str(result)
    assert TARGET in result["cleanup_error"]


def test_restore_after_successful_static_change(db):
    db.rows[TARGET]["is_dynamic"] = False
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert result["result"] and result["pending_restart"]
    assert db.rows[FLAG]["value"] == db.rows[FLAG]["value_in_use"] == 0
    assert len(db.calls) == 6


def test_known_memory_default_does_not_block(db):
    name = "min server memory (MB)"
    db.rows[name] = option(name, 0, 16)
    assert cfg.set_option(TARGET, 6, confirm=True)["result"]
    assert len(db.calls) == 6


@pytest.mark.parametrize("step", [1, 2, 3, 4, 5, 6])
def test_deferred_odbc_errors(db, step, monkeypatch):
    def nextset():
        if len(db.calls) == step:
            raise RuntimeError("late ODBC error")
        return False

    monkeypatch.setattr(db, "nextset", nextset, raising=False)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert result["result"] is False and "late ODBC error" not in str(result)
    assert ("sp_configure failed" if step % 2 else "RECONFIGURE failed") in result["error"]["message"]
    if step == 3:
        assert db.rows[TARGET]["value_in_use"] == 5
        assert result["manual_intervention_required"]
    if step in (1, 2, 4, 6):
        assert db.rows[FLAG]["value"] == db.rows[FLAG]["value_in_use"] == 0


@pytest.mark.parametrize("value", [True, False, 6.7, "1_0", 101, -1])
@pytest.mark.parametrize("mode", ["execution", "preview", "apply"])
def test_reject_invalid_values(db, value, mode):
    state.__opts__["test"] = mode == "preview"
    result = (cfg.set_option(TARGET, value, confirm=True) if mode == "execution"
              else state.managed(TARGET, value))
    assert result["result"] is False and not db.calls, result


@pytest.mark.parametrize("confirm", [1, 0, False, None, "true", "false"])
def test_strict_execution_consent(db, confirm):
    result = cfg.set_option(TARGET, 6, confirm=confirm)
    assert not result["result"] and "confirm=True" in result["error"]["message"] and not db.calls


def test_integer_string(db):
    assert cfg.set_option(TARGET, "6", confirm=True)["result"]
    assert db.rows[TARGET]["value"] == 6


@pytest.mark.parametrize(
    "value,expected,restart", [(5, True, True), (6, None, True), (4, None, False)]
)
def test_static_restart_preview_and_noop(db, value, expected, restart):
    db.rows[TARGET].update(is_dynamic=False, value_in_use=4)
    db.rows[FLAG].update(value=1, value_in_use=1)
    result = state.managed(TARGET, value)
    assert result["result"] is expected and not db.calls
    assert ("restart required" in result["comment"]) is restart
    if expected:
        assert not result["changes"]


def test_explicit_flag_activation_is_not_a_noop(db):
    db.rows[FLAG]["value"] = 1
    preview = state.managed(FLAG, 1)
    assert preview["result"] is None and not db.calls
    assert preview["changes"] == {"value_in_use": {"old": 0, "new": 1}}
    state.__opts__["test"] = False
    applied = state.managed(FLAG, 1)
    assert applied["result"] and applied["changes"] == preview["changes"]
    assert db.calls == [(FLAG, 1), "RECONFIGURE"]
    db.calls.clear()
    assert not state.managed(FLAG, 1)["changes"] and not db.calls


def test_noop_safe_with_unrelated_pending(db):
    db.rows[OTHER]["value"] = 1
    assert cfg.set_option(TARGET, 5, confirm=True)["result"]
    assert state.managed(TARGET, 5)["result"] and not db.calls


def test_dynamic_target_waiting_for_activation(db):
    db.rows[TARGET]["value"] = 6
    assert state.managed(TARGET, 6)["result"] is False
    assert not cfg.set_option(TARGET, 6, confirm=True)["result"]
    assert not db.calls


def test_dynamic_target_not_activated(db, monkeypatch):
    db.rows[TARGET]["is_advanced"] = False
    execute = db.execute

    def ignore_activation(sql, args=None):
        if args:
            execute(sql, args)
        else:
            db.calls.append(sql)

    monkeypatch.setattr(db, "execute", ignore_activation)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert not result["result"] and db.calls == [(TARGET, 6), "RECONFIGURE"]


@pytest.mark.parametrize("step", [1, 3])
def test_own_pending_value_replaced_before_reconfigure(db, monkeypatch, step):
    execute = db.execute

    def replace(sql, args=None):
        execute(sql, args)
        if len(db.calls) == step:
            db.rows[args[0]]["value"] = 7

    monkeypatch.setattr(db, "execute", replace)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert not result["result"]
    assert len(db.calls) == step and result["manual_intervention_required"], db.calls
    assert db.rows[TARGET]["value_in_use"] == 5


def test_flag_changed_before_enable_is_not_owned(db, monkeypatch):
    query = db.query
    reads = []

    def concurrent_enable(conn, sql, params=()):
        reads.append(params)
        if len(reads) == 3:
            db.rows[FLAG].update(value=1, value_in_use=1)
        return query(conn, sql, params)

    monkeypatch.setattr(cfg, "execute_query", concurrent_enable)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert not result["result"] and not db.calls, db.calls
    assert db.rows[FLAG]["value_in_use"] == 1


@pytest.mark.parametrize("ambiguous", [False, True])
def test_preview_checks_temporary_flag(db, ambiguous):
    if ambiguous:
        db.rows[FLAG].update(value=2, value_in_use=2)
    else:
        del db.rows[FLAG]
    result = state.managed(TARGET, 6)
    assert result["result"] is False and not db.calls


def test_no_reconfigure_when_enable_refused_before_staging(db, monkeypatch):
    execute = db.execute

    def refuse(sql, args=None):
        if not db.calls:
            db.calls.append(args)
            raise RuntimeError("flag refused")
        execute(sql, args)

    monkeypatch.setattr(db, "execute", refuse)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert not result["result"] and not result["manual_intervention_required"]
    assert db.calls == [(FLAG, 1)]


def test_ignored_sp_configure_cannot_trigger_reconfigure(db, monkeypatch):
    db.rows[TARGET]["is_advanced"] = False
    monkeypatch.setattr(db, "execute", lambda sql, args=None: db.calls.append(args or sql))
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert not result["result"] and db.calls == [(TARGET, 6)]


def test_recheck_target_after_cleanup(db, monkeypatch):
    execute = db.execute

    def drift(sql, args=None):
        execute(sql, args)
        if len(db.calls) == 6:
            db.rows[TARGET].update(value=7, value_in_use=7)

    monkeypatch.setattr(db, "execute", drift)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert not result["result"] and TARGET in result["error"]["message"]
    assert db.rows[FLAG]["value"] == db.rows[FLAG]["value_in_use"] == 0


def test_target_changes_while_enabling_advanced_options(db, monkeypatch):
    execute = db.execute

    def drift(sql, args=None):
        execute(sql, args)
        if len(db.calls) == 2:
            db.rows[TARGET].update(value=8, value_in_use=8)

    monkeypatch.setattr(db, "execute", drift)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert not result["result"] and TARGET in result["error"]["message"]
    assert db.rows[TARGET]["value"] == 8
    assert db.calls == [(FLAG, 1), "RECONFIGURE", (FLAG, 0), "RECONFIGURE"]


def test_no_change_claim_when_already_correct_at_apply(db, monkeypatch):
    state.__opts__["test"] = False

    def concurrent_change(*args, **kwargs):
        db.rows[TARGET].update(value=6, value_in_use=6)
        return cfg.set_option(*args, **kwargs)

    monkeypatch.setitem(state.__salt__, "win_mssql_configuration.set_option", concurrent_change)
    result = state.managed(TARGET, 6)
    assert result["result"] and not result["changes"] and not db.calls


def test_state_preserves_verified_progress_after_restore_refusal(db, monkeypatch):
    state.__opts__["test"] = False
    execute = db.execute

    def refuse_restore(sql, args=None):
        if args == (FLAG, 0):
            raise RuntimeError("restore refused")
        execute(sql, args)

    monkeypatch.setattr(db, "execute", refuse_restore)
    result = state.managed(TARGET, 6)
    assert result["result"] is False and "manual intervention" in result["comment"]
    assert db.rows[TARGET]["value"] == db.rows[TARGET]["value_in_use"] == 6
    assert result["changes"] == {"value": {"old": 5, "new": 6}}


@pytest.mark.parametrize("test", [None, 0, "False", ""])
def test_managed_strict_mode(db, test, monkeypatch):
    monkeypatch.setitem(state.__opts__, "test", test)
    monkeypatch.setitem(state.__salt__, "win_mssql_configuration.option_info", lambda *_: pytest.fail("read"))
    assert state.managed(TARGET, 6)["result"] is False
    assert not db.calls


def test_catalog_case_and_bits(db):
    db.rows[TARGET].update(is_dynamic=1, is_advanced=0)
    observed = cfg.option_info(TARGET.upper())
    assert observed["exists"] and observed["item"]["state"]["is_dynamic"] is True
    assert cfg.diff(observed["item"]["settings"])["compliant"] is True
    state.__salt__["win_mssql_configuration.settings"] = cfg.settings
    assert state.settings("label", observed["item"]["settings"])["result"] is True
    result = cfg.set_option(TARGET.upper(), 6, confirm=True)
    assert result["result"] is True and db.calls == [(TARGET, 6), "RECONFIGURE"]


@pytest.mark.parametrize("raises", [False, True])
def test_private_setter(db, monkeypatch, raises):
    def fail(*args, **kwargs):
        if raises:
            raise ValueError("SECRET")
        return {"result": False, "error": "SECRET", "changes": {"value": "SECRET"}}
    monkeypatch.setitem(state.__opts__, "test", False)
    monkeypatch.setitem(state.__salt__, "win_mssql_configuration.set_option", fail)
    result = state.managed(TARGET, 6)
    assert result["result"] is False and "SECRET" not in str(result) and not result["changes"]


def test_advanced_flag_catalog_case(db):
    name = FLAG.upper()
    db.rows[name] = dict(db.rows.pop(FLAG), name=name)
    assert cfg.set_option(TARGET.upper(), 6, confirm=True)["result"] is True
    assert db.calls == [(name, 1), "RECONFIGURE", (TARGET, 6), "RECONFIGURE", (name, 0), "RECONFIGURE"]


def test_pending_flag_has_no_replayable_settings(db):
    db.rows[FLAG]["value"] = 1
    assert not cfg.option_info(FLAG)["item"]["settings"]


def test_invalid_bit_cannot_hide_unknown_memory_activation(db):
    name = "min server memory (MB)"
    db.rows[name] = option(name, 0, 16, dynamic="false")
    assert name in cfg.pending()["unknown"]
    assert cfg.set_option(TARGET, 6, confirm=True)["result"] is False
    assert not db.calls


def test_execution_batch_and_single(db):
    row = cfg.options()["items"][0]
    assert row == cfg.option_info(**row["id"], **row["scope"])["item"]
    assert cfg.settings(row["settings"], test=True)["status"] == "noop"
    assert cfg.settings({TARGET: 6})["status"] == "failed"
    for result in (cfg.set_option(TARGET, 6, test=True), cfg.settings({TARGET: 6}, test=True)):
        assert result["status"] == "planned" and result["result"] is True
        assert result["changes"] == {} and result["plan"]
    assert not db.calls
    assert cfg.settings({TARGET: 6}, confirm=True)["status"] == "applied"
    count = len(db.calls)
    assert cfg.settings({TARGET: 6}, confirm=True)["status"] == "noop"
    assert len(db.calls) == count > 0



def test_partial_batch_cleanup_progress(db, monkeypatch):
    execute = db.execute

    def refuse_restore(sql, args=None):
        if args == (FLAG, 0):
            raise RuntimeError("SECRET")
        execute(sql, args)

    monkeypatch.setattr(db, "execute", refuse_restore)
    result = cfg.settings({TARGET: 6, OTHER: 1}, confirm=True)
    assert result["status"] == "partial" and result["result"] is False
    assert result["changes"] == {TARGET: {"old": 5, "new": 6}}
    assert result["manual_intervention_required"] is True
    assert "SECRET" not in repr(result) and (OTHER, 1) not in db.calls


def test_no_write_when_preflight_target_changed(db, monkeypatch):
    db.rows[TARGET]["is_advanced"] = False
    original = db.query

    def drift(*args):
        result = original(*args)
        db.rows[TARGET].update(value=8, value_in_use=8)
        return result

    monkeypatch.setattr(cfg, "execute_query", drift)
    result = cfg.set_option(TARGET, 6, confirm=True)
    assert result["status"] == "failed" and result["error"]["stage"] == "preflight"
    assert not db.calls and not result["changes"]
