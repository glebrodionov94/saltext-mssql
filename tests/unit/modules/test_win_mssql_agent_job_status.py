"""Offline Agent activity; no job is submitted."""

from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_agent_mod as agent

JOB = "1a2b3c4d-1234-4567-89ab-000000000001"
TOKEN = f"{JOB}:8:21"
REQUEST = "2025-01-02T10:00:00"
START = "2025-01-02T10:00:01"
STOP = "2025-01-02T10:00:03"


def row(**changes):
    return {
        "job_id": JOB.upper(), "session_id": 8, "requested": REQUEST, "started": START,
        "stopped": None, "source": "4", "linked": 21, "latest": 21, "previous": 7,
        "outcome": 1, "same_start": 0, "message": "secret", **changes,
    }


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr(agent, "__pillar__", {}, raising=False)
    conn = Mock()
    monkeypatch.setattr(agent, "connect", Mock(return_value=conn))

    def setup(*results):
        query = Mock(side_effect=[{"rows": rows} for rows in results])
        monkeypatch.setattr(agent, "execute_query", query)
        return query

    return setup


def test_active_does_not_inherit_success(reader):
    query = reader([row()])
    status = agent.job_status("J's")
    assert status["result"] is True and status["status"] == "running"
    assert status["run_id"] == TOKEN and "secret" not in str(status)
    _, sql, params = query.call_args.args
    assert "J's" not in sql and params == ("J's",)
    assert "MAX(session_id)" in sql and "sys.dm_server_services" in sql
    assert "step_id = 0" in sql and "job_history_id" in sql
    agent.connect.return_value.close.assert_called_once()


def finished(**changes):
    return row(**{"stopped": STOP, "linked": 30, "latest": 30, "previous": 21,
                  "same_start": 1, **changes})


@pytest.fixture
def clock(monkeypatch):
    from saltext.mssql.utils import _job_status

    timer = Mock()
    timer.now = 0
    timer.monotonic.side_effect = lambda: timer.now
    timer.sleep.side_effect = lambda seconds: setattr(timer, "now", timer.now + seconds)
    monkeypatch.setattr(_job_status, "time", timer, raising=False)
    return timer


@pytest.mark.parametrize("code,state", [(0, "failed"), (1, "succeeded"), (3, "canceled")])
def test_follow_active(reader, clock, code, state):
    query = reader([row(started=None)], [row()], [finished(outcome=code)])
    result = agent.wait_job("J", "DEV")
    assert result["result"] is (code == 1) and result["status"] == state
    assert result["history_id"] == 30 and "secret" not in str(result)
    assert query.call_count == 3 and clock.now == 4
    assert agent.connect.return_value.close.call_count == 3


def test_token_fast_first_run(reader):
    reader([finished(previous=None)])
    assert agent.wait_job("J", run_id=f"{JOB.upper()}:8:0")["result"] is True


def test_submission_not_completion(reader, clock):
    old = finished(latest=21, linked=21, previous=7)
    reader([old], [old])
    result = agent.wait_job("J", run_id=TOKEN, timeout=3)
    assert result["result"] is False and "timeout" in result["error"].lower()
    assert clock.now == 3


@pytest.mark.parametrize("rows", [[], [row(), row()], [finished()],
                                  [row(requested=None, started=None)]])
def test_no_activity_to_follow(reader, rows):
    query = reader(rows)
    assert agent.wait_job("J")["result"] is False
    assert query.call_count == 1


@pytest.mark.parametrize("changes", [
    {"session_id": 9}, {"job_id": JOB[:-1] + "2"}, {"previous": 23},
    {"linked": 21}, {"same_start": 0}, {"source": "1"}, {"outcome": 4},
    {"outcome": True}, {"requested": None}, {"latest": 18, "linked": 18},
])
def test_ambiguous_token_completion(reader, clock, changes):
    query = reader([finished(**changes)])
    assert agent.wait_job("J", run_id=TOKEN)["result"] is False
    assert query.call_count == 1 and not clock.sleep.called


@pytest.mark.parametrize("changes", [
    {"requested": START}, {"started": STOP}, {"session_id": 9},
    {"job_id": JOB[:-1] + "2"}, {"latest": 21, "linked": 21},
])
def test_changed_activity(reader, clock, changes):
    reader([row()], [finished(**changes)])
    assert agent.wait_job("J")["result"] is False
    assert clock.now == 2


@pytest.mark.parametrize("options", [
    {"run_id": TOKEN + " "}, {"run_id": f"{JOB}:8:021"}, {"run_id": "bad:8:21"},
    {"run_id": True}, {"run_id": f"{JOB}:0:0"}, {"timeout": False}, {"interval": 0},
    {"timeout": 86401}, {"interval": 0.1}, {"instance_name": ""},
])
def test_invalid_before_connection(reader, options):
    assert agent.wait_job("J", **options)["result"] is False
    agent.connect.assert_not_called()


@pytest.mark.parametrize("changes", [{"source": "1"}, {"started": "bad"}])
def test_contradictory_completion(reader, clock, changes):
    reader([row(started=None)], [finished(**changes)])
    assert agent.wait_job("J")["result"] is False


def test_invalid_timestamp_cannot_prove_completion(reader):
    reader([finished(requested="a", started="b", stopped="c")])
    assert agent.wait_job("J", run_id=TOKEN)["result"] is False


def test_follow_scheduled_run_without_token(reader, clock):
    reader([row(source="1")], [finished(source="1")])
    assert agent.wait_job("J")["result"] is True


def test_no_history_for_active_request(reader, clock):
    reader([row(latest=None, previous=None, linked=None)], [finished(previous=None)])
    assert agent.wait_job("J", run_id=f"{JOB}:8:0")["result"] is True


def test_redacted_failure_closes_connection(reader):
    query = reader()
    query.side_effect = RuntimeError("secret")
    result = agent.job_status("J")
    assert result["result"] is False and "secret" not in str(result)
    agent.connect.return_value.close.assert_called_once()


@pytest.mark.parametrize("changes", [{"linked": None}, {"linked": 21}, {"same_start": 0}])
def test_status_rejects_reused_history(reader, changes):
    reader([finished(**changes)])
    assert agent.job_status("J")["status"] == "unknown"
