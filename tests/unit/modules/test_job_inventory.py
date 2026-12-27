"""Offline Agent inventory checks using an in-memory msdb double."""

import json
import sqlite3
from unittest.mock import Mock
from uuid import UUID

import pytest

from saltext.mssql.modules import win_mssql_agent_mod as agent


@pytest.fixture
def catalog(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.executescript("""
        ATTACH ':memory:' AS dbo;
        CREATE TABLE dbo.sysjobs(job_id, name, enabled, start_step_id, description);
    """)
    connection = Mock(return_value=db)
    monkeypatch.setattr(agent, "__pillar__", {}, raising=False)
    monkeypatch.setattr(agent, "connect", connection)
    query = agent.execute_query
    calls = []

    def read(conn, sql, params=()):
        assert conn is db
        calls.append(sql.lower())
        if sql == agent._CAPABILITIES:
            return {"rows": [{"major": 15, "engine": 3, "agent_xps": 0}]}
        return query(conn, sql, params)

    monkeypatch.setattr(agent, "execute_query", read)
    yield db, connection, calls
    db.close()


@pytest.mark.parametrize("count", [0, 1000])
def test_summary(catalog, count):
    db, connection, calls = catalog
    ids = [str(UUID(int=i)) for i in range(count)]
    db.executemany("INSERT INTO dbo.sysjobs VALUES (?, ?, 1, 1, 'secret')", [(i, i) for i in ids])
    result = agent.job_list()
    connection.assert_called_once_with("MSSQLSERVER", {}, 10, "msdb")
    assert result == {"result": True, "jobs": {
        i: {"job_id": i, "name": i, "enabled": True, "start_step_id": 1} for i in ids
    }}
    assert len(calls) == 2
    assert "sysjobhistory" not in calls[-1]


@pytest.mark.parametrize("count", [3, 1000])
def test_bulk_details(catalog, count):
    db, connection, calls = catalog
    ids = [str(UUID(int=i + 10)) for i in range(count)]
    db.executemany("INSERT INTO dbo.sysjobs VALUES (?, ?, 0, 1, 'secret')", [
        (i.upper(), i) for i in ids
    ])
    db.executescript("""
        CREATE TABLE dbo.sysjobsteps(job_id, step_id, step_name, subsystem, database_name, command);
        CREATE TABLE dbo.sysjobschedules(job_id, schedule_id);
        CREATE TABLE dbo.sysschedules(schedule_id, name, enabled, freq_type, freq_interval);
        INSERT INTO dbo.sysschedules VALUES (1, 'Daily', 1, 4, 1), (2, 'Weekly', 0, 8, 2);
        CREATE TABLE dbo.sysjobhistory(job_id, instance_id, step_id, run_status,
                                       run_date, run_time, run_duration, message);
    """)
    for i, job in enumerate(ids[:2]):
        for n in (2, 1):
            db.execute("INSERT INTO dbo.sysjobsteps VALUES (?, ?, 's', 'CmdExec', NULL, 'secret')",
                       (job, n))
            db.execute("INSERT INTO dbo.sysjobschedules VALUES (?, ?)", (job, n))
        for n in range(4):
            db.execute("INSERT INTO dbo.sysjobhistory VALUES (?, ?, ?, 1, 20260101, 0, 12, 'secret')",
                       (job, i * 10 + n, int(n == 3)))
    result = agent.job_list("LAB", True, True, True, 2)
    connection.assert_called_once_with("LAB", {}, 10, "msdb")
    assert result["result"], result
    assert len(calls) == 5
    assert all(sql.strip().startswith("select") for sql in calls)
    for field in ("*", "command", "message", "credential", "argument", "output", "proxy"):
        assert field not in " ".join(calls)
    assert "secret" not in json.dumps(result)
    jobs = result["jobs"]
    for i, key in enumerate(ids[:2]):
        assert [r["step_id"] for r in jobs[key]["steps"]] == [1, 2]
        assert [r["schedule_id"] for r in jobs[key]["schedules"]] == [1, 2]
        assert [r["instance_id"] for r in jobs[key]["history"]] == [i * 10 + 2, i * 10 + 1]
    for field in ("steps", "schedules", "history"):
        assert jobs[ids[-1]][field] == []


@pytest.mark.parametrize("options", [
    {"include_steps": 1}, {"include_history": "false"}, {"include_schedules": None},
    {"history_limit": False}, {"history_limit": 0}, {"history_limit": 501}, {"instance_name": ""},
])
def test_invalid_options(catalog, options):
    _, connection, _ = catalog
    assert agent.job_list(**options)["result"] is False
    connection.assert_not_called()


def test_denied_detail_is_not_empty(catalog, monkeypatch):
    _, _, calls = catalog
    read = agent.execute_query

    def denied(conn, sql, params=()):
        if "sysjobsteps" in sql:
            raise PermissionError("secret")
        return read(conn, sql, params)

    monkeypatch.setattr(agent, "execute_query", denied)
    result = agent.job_list(include_steps=True)
    assert result["result"] is False and "jobs" not in result
    assert "permissions" in result["error"] and "secret" not in str(result)
    assert len(calls) == 2
