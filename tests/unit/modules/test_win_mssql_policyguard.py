"""Offline safety regressions for scheduled native backups."""

import pytest

from saltext.mssql.utils import _agent_plans as plans
from tests.unit.modules.test_win_mssql_backup_policy import POLICY
from tests.unit.modules.test_win_mssql_backup_policy import WHEN
from tests.unit.modules.test_win_mssql_backup_policy import api  # noqa: F401
from tests.unit.modules.test_win_mssql_backup_policy import catalog  # noqa: F401


@pytest.mark.parametrize("owner", [None, "B"])
def test_job_requires_current_login_even_without_calendar(catalog, monkeypatch, owner):
    policy, schedule, data, opts = catalog
    query = plans.execute_query

    def as_login(conn, sql, params=()):
        if "SUSER_SID()" in sql:
            return {"rows": [{"owner_sid": "A"}]}
        return query(conn, sql, params)

    monkeypatch.setattr(plans, "execute_query", as_login)
    assert policy.managed(**POLICY)["result"] is True
    data["writes"].clear()
    data["job"]["owner_sid"] = owner
    for opts["test"] in (True, False):
        for result in (
            policy.managed(**POLICY),
            policy.managed("night", settings=dict(POLICY["settings"], enabled=True)),
            schedule.managed(**WHEN),
            policy.absent("night", allow_drop=True),
        ):
            assert result["result"] is False and not result["changes"]
        assert not data["writes"]


@pytest.mark.parametrize("count", [1, 2])
def test_calendar_removal_never_detaches_a_foreign_owner(catalog, count):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"] is True
    assert schedule.managed(**WHEN)["result"] is True
    data["schedule"].update(owner_sid="B", job_count=count)
    data["writes"].clear()
    for opts["test"] in (True, False):
        result = schedule.absent("night", allow_drop=True)
        assert result["result"] is False and not result["changes"]
        assert not data["writes"]


def test_ignored_calendar_delete_rolls_back_detach(api, catalog, monkeypatch):
    policy, schedule, data, _ = catalog
    assert policy.managed(**POLICY)["result"] is True
    assert schedule.managed(**WHEN)["result"] is True
    write = api._agent._execute
    attempts = []

    def ignore_delete(conn, proc, args):
        attempts.append(proc)
        if proc != "dbo.sp_delete_schedule":
            write(conn, proc, args)

    monkeypatch.setattr(api._agent, "_execute", ignore_delete)
    conn = api.connect.return_value
    conn.reset_mock()
    result = schedule.absent("night", allow_drop=True)
    assert attempts == ["dbo.sp_detach_schedule", "dbo.sp_delete_schedule"]
    assert result["result"] is False and not result["changes"]
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


@pytest.mark.parametrize("drift", [None, {"step_id": 2}, {"flags": 4}, {"proxy_id": 2}])
def test_calendar_requires_one_unmodified_execution_context(catalog, drift):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"] is True
    data["writes"].clear()
    if drift is None:
        del data["step"]
    else:
        data["step"].update(drift)
    for opts["test"] in (True, False):
        assert schedule.managed(**WHEN)["result"] is False
        assert policy.managed("night", settings=dict(POLICY["settings"], enabled=True))["result"] is False
        assert not data["writes"]


@pytest.mark.parametrize("drift", ["command", "database_name", "on_fail_action", "retry_attempts"])
def test_no_calendar_on_modified_backup_step(catalog, drift):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"] is True
    data["writes"].clear()
    data["step"][drift] = {
        "command": data["step"]["command"] + " SELECT 'sensitive';",
        "database_name": "other",
        "on_fail_action": 1,
        "retry_attempts": 5,
    }[drift]
    for opts["test"] in (True, False):
        result = schedule.managed(**WHEN)
        assert result["result"] is False and not result["changes"]
        assert "sensitive" not in str(result) and "BACKUP" not in str(result)
        assert not data["writes"]


@pytest.mark.parametrize("kind,copy", [("full", False), ("log", True), ("differential", False)])
@pytest.mark.parametrize("prefix", [r"D:\backup\db", "s3://host:9000/bucket/db"])
def test_calendar_accepts_generated_commands_and_noop_repeats(catalog, prefix, kind, copy):
    policy, schedule, data, opts = catalog
    assert policy.managed(
        "night", settings=dict(database="d]b's", destination=prefix, backup_type=kind, copy_only=copy)
    )["result"] is True
    assert schedule.managed(**WHEN)["result"] is True
    data["writes"].clear()
    for opts["test"] in (True, False):
        result = schedule.managed(**WHEN)
        assert result["result"] is True and not result["changes"]
        assert not data["writes"]


@pytest.mark.parametrize("database", [None, {"recovery": "SIMPLE"}])
def test_calendar_rechecks_log_eligibility(catalog, monkeypatch, database):
    policy, schedule, data, opts = catalog
    assert policy.managed("night", settings=dict(POLICY["settings"], backup_type="log"))["result"] is True
    data["writes"].clear()
    query = plans.execute_query

    def stale(conn, sql, params=()):
        if "sys.databases" in sql:
            return {"rows": [database] if database else []}
        return query(conn, sql, params)

    monkeypatch.setattr(plans, "execute_query", stale)
    for opts["test"] in (True, False):
        assert schedule.managed(**WHEN)["result"] is False
        assert not data["writes"]


@pytest.mark.parametrize("count", [0, None, True, 2])
def test_shared_or_inconsistent_trigger_cannot_enable_policy(catalog, count):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"] is True
    assert schedule.managed(**WHEN)["result"] is True
    data["schedule"]["job_count"] = count
    data["writes"].clear()
    for opts["test"] in (True, False):
        assert policy.managed("night", settings=dict(POLICY["settings"], enabled=True))["result"] is False
        assert schedule.managed(**WHEN)["result"] is False
        if count != 2:
            assert schedule.absent("night", allow_drop=True)["result"] is False
        assert not data["writes"]


@pytest.mark.parametrize("drift", [{"name": "Salt backup: NIGHT"}, {"delete_level": 3}])
def test_calendar_rejects_collation_alias_or_auto_delete_job(catalog, drift):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"] is True
    data["job"].update(drift)
    data["writes"].clear()
    for opts["test"] in (True, False):
        assert schedule.managed(**WHEN)["result"] is False
        assert policy.managed("night", settings=dict(POLICY["settings"], enabled=True))["result"] is False
        assert not data["writes"]


@pytest.mark.parametrize("drift", ["missing", "identity", "attachment_count"])
def test_verify_shared_calendar_survived_detach(api, catalog, monkeypatch, drift):
    policy, schedule, data, _ = catalog
    assert policy.managed(**POLICY)["result"] is True
    assert schedule.managed(**WHEN)["result"] is True
    data["schedule"]["job_count"] = 2
    data["writes"].clear()
    write = api._agent._execute

    def lose_calendar(conn, proc, args):
        write(conn, proc, args)
        if drift == "missing":
            del data["schedule"]
        elif drift == "identity":
            data["schedule"]["schedule_id"] += 1
        else:
            data["schedule"]["job_count"] = 0

    monkeypatch.setattr(api._agent, "_execute", lose_calendar)
    conn = api.connect.return_value
    conn.reset_mock()
    result = schedule.absent("night", allow_drop=True)
    assert data["writes"] == ["dbo.sp_detach_schedule"]
    assert result["result"] is False and not result["changes"]
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_job_referenced_by_foreign_agent_alert(catalog, monkeypatch):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"] is True
    data["writes"].clear()
    query = plans.execute_query

    def linked(conn, sql, params=()):
        result = query(conn, sql, params)
        if "sysalerts" in sql:
            result["rows"][0]["alert_trigger"] = 1
        return result

    monkeypatch.setattr(plans, "execute_query", linked)
    for opts["test"] in (True, False):
        assert policy.managed("night", settings=dict(POLICY["settings"], enabled=True))["result"] is False
        assert schedule.managed(**WHEN)["result"] is False
        assert policy.absent("night", allow_drop=True)["result"] is False
        assert not data["writes"]


@pytest.mark.parametrize("status", ["False", 1])
def test_s3_requires_literal_success(api, catalog, status):
    policy, _, data, opts = catalog
    api.__salt__["win_mssql_backup.capabilities"] = lambda instance: {
        "result": status, "s3_backup_supported": True
    }
    for opts["test"] in (True, False):
        result = policy.managed("night", settings=dict(database="db", destination="s3://host/bucket/key"))
        assert result["result"] is False and not result["changes"]
        assert not data["writes"]


def test_null_enabled_cannot_fall_back_to_agent_default(catalog):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"] is True
    data["writes"].clear()
    for opts["test"] in (True, False):
        result = schedule.managed("night", settings=dict(WHEN["settings"], enabled=None))
        assert result["result"] is False and not result["changes"]
        assert not data["writes"]


def test_calendar_name_collision_is_not_ownership(catalog):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"] is True
    assert schedule.managed(**WHEN)["result"] is True
    data["schedule"]["name"] = "Salt backup: NIGHT calendar"
    data["writes"].clear()
    for opts["test"] in (True, False):
        assert schedule.absent("night", allow_drop=True)["result"] is False
        assert policy.managed("night", settings=dict(POLICY["settings"], enabled=True))["result"] is False
        assert not data["writes"]
