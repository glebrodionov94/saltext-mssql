"""Offline SQL Agent schedule inventory contracts."""

import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from saltext.mssql.modules import win_mssql_agent_mod as agent


CAPS = {"rows": [{"major": 16, "engine": 3, "agent_xps": 0}]}
ROW = {
    "schedule_id": 1,
    "name": "Nightly",
    "enabled": False,
    "freq_type": 4,
    "freq_interval": 1,
    "freq_subday_type": 1,
    "freq_subday_interval": 0,
    "freq_relative_interval": 0,
    "freq_recurrence_factor": 0,
    "active_start_time": 13000,
    "active_end_time": 235959,
    "active_start_date": 20200101,
    "active_end_date": 99991231,
    "job_count": 0,
}


@pytest.fixture
def inventory(monkeypatch):
    connect, query = Mock(), Mock()
    monkeypatch.setattr(agent, "__pillar__", {}, raising=False)
    monkeypatch.setattr(agent, "connect", connect)
    monkeypatch.setattr(agent, "execute_query", query)
    return connect, query


def test_default_matches_schedule_info(inventory, monkeypatch):
    connect, query = inventory
    single = dict(ROW, owner_sid=b"private", originating_server_id=0)
    monkeypatch.setattr(agent._plans, "execute_query", Mock(return_value={"rows": [single]}))
    query.side_effect = [CAPS, {"rows": [dict(single, command="private")]}, CAPS]
    result = agent.schedule_list()
    connect.assert_called_once_with("MSSQLSERVER", {}, 10, "msdb")
    connect.return_value.close.assert_called_once_with()
    sql = " ".join(query.call_args.args[1].lower().split())
    assert "from dbo.sysschedules" in sql and "dbo.sysjobschedules" in sql
    assert "dbo.sysjobs " not in sql and "where" not in sql
    assert "order by s.name, s.schedule_id" in sql
    assert json.loads(json.dumps(result)) == {"result": True, "schedules": [ROW]}
    assert result["schedules"] == [agent.schedule_info("Nightly")["schedule"]]


@pytest.mark.parametrize("count", [0, 1, 120])
def test_bulk_jobs_by_id_even_for_equal_schedule_names(inventory, count):
    connect, query = inventory
    rows = [dict(ROW, schedule_id=i, enabled=True, job_count=2) for i in range(2, count + 2)]
    jobs = [
        {"job_id": str(UUID(int=i)), "name": f"Job{i}", "enabled": i == 10} for i in (10, 11)
    ]
    links = [
        dict(job, schedule_id=row["schedule_id"], job_id=job["job_id"].upper(), command="private")
        for row in rows for job in jobs
    ]
    query.side_effect = [CAPS, {"rows": [ROW, *rows]}, {"rows": links}]
    result = agent.schedule_list("OPS", include_jobs=True)
    connect.assert_called_once_with("OPS", {}, 10, "msdb")
    assert query.call_count == 3
    assert json.loads(json.dumps(result)) == {
        "result": True,
        "schedules": [dict(ROW, jobs=[]), *(dict(row, jobs=jobs) for row in rows)],
    }
    for call in query.call_args_list:
        sql = " ".join(call.args[1].lower().split())
        assert sql.startswith("select ")
        assert not any(key in sql for key in ("command", "owner_sid", "sysjobsteps", "select *"))
    assert "join dbo.sysjobs " in sql and "order by" in sql


@pytest.mark.parametrize("args", [("",), ("X" * 17,), ("OPS", 1), ("OPS", "false")])
def test_invalid_options(inventory, args):
    connect, _ = inventory
    assert agent.schedule_list(*args)["result"] is False
    connect.assert_not_called()


@pytest.mark.parametrize("links", [PermissionError("private"), {"rows": []}])
def test_incomplete_attachments_fail_closed(inventory, links):
    _, query = inventory
    query.side_effect = [CAPS, {"rows": [dict(ROW, job_count=1)]}, links]
    result = agent.schedule_list(include_jobs=True)
    assert result["result"] is False and "schedules" not in result
    assert "SELECT" in result["error"] and "private" not in json.dumps(result)


def test_empty_inventory(inventory):
    _, query = inventory
    query.side_effect = [CAPS, {"rows": []}]
    assert agent.schedule_list() == {"result": True, "schedules": []}
    assert query.call_count == 2
