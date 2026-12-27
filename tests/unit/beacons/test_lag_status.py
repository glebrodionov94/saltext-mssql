"""Distribution Agent history must establish health before clearing a lag alert."""
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _health, _monitoring


@pytest.mark.parametrize("seconds,expected", [(300.4, "unavailable"), (-0.4, "unavailable"), (300, "recovery"), (0, "recovery")])
def test_replication_elapsed_seconds_preserve_fraction(seconds, expected):
    opts = _monitoring._options("replication", [{"target": 55}])
    cursor = Mock()
    now = datetime(2026, 1, 1, 12, 0, 0, 500000)
    observed = now - timedelta(seconds=seconds)
    cursor.fetchone.side_effect = [("ready",), (0, observed, 3, now)]
    state = {}
    assert _health.events("replication", opts, state, (40000, 0, 3))[0]["condition"] == "lag"
    sample = _health.read(cursor, "replication", opts)
    assert _health.events("replication", opts, state, sample)[0]["status"] == expected
    assert "DATEDIFF" not in cursor.execute.call_args.args[0].upper()


def test_read_status_from_the_same_latest_history_row_as_latency():
    opts = _monitoring._options("replication", [{"target": 55}])
    cursor = Mock()
    now = datetime(2026, 1, 1)
    cursor.fetchone.side_effect = [("ready",), (12, now - timedelta(seconds=1), 6, now)]
    assert _health.read(cursor, "replication", opts) == (12, 1, 6)
    sql, agent = cursor.execute.call_args.args
    assert agent == 55
    projection, history = sql.split("OUTER APPLY")
    assert "h.current_delivery_latency" in projection and "h.runstatus" in projection
    assert "runstatus" in history.split("FROM")[0]
    assert "WHERE agent_id=a.id ORDER BY [time] DESC, [timestamp] DESC" in " ".join(history.split())


@pytest.mark.parametrize("status,condition", [(5, "retry"), (6, "failed")])
@pytest.mark.parametrize("latency", [0, None, 30000])
def test_agent_problem_takes_precedence_over_latency(status, condition, latency):
    opts = _monitoring._options("replication", [{"target": 55}])
    state = {}

    def poll(row):
        return _health.events("replication", opts, state, row)

    assert poll((30000, 0, 3))[0]["condition"] == "lag"
    bad = (latency, 300, status)
    assert poll(bad) == [{
        "tag": "replication/MSSQLSERVER/incident",
        "status": "incident",
        "instance_name": "MSSQLSERVER",
        "resource": "replication",
        "metric": "replication",
        "condition": condition,
    }]
    assert poll(bad) == []
    assert poll((0, 301, status))[0]["status"] == "unavailable"
    assert poll(bad) == []
    assert poll((0, 0, 2))[0]["status"] == "recovery"
    assert poll((0, 0, 4)) == []
