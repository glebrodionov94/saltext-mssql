"""One-shot local Agent control without a live provider."""

from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_agent_mod as agent

JOB = "01234567-ABCD-4321-8765-123456789012"
NAME = "Backup 'weekly'"


@pytest.fixture
def catalog(monkeypatch):
    connect = Mock()
    conn = connect.return_value
    conn.cursor.return_value.nextset.return_value = False
    monkeypatch.setattr(agent, "connect", connect)
    monkeypatch.setattr(agent, "__pillar__", {}, raising=False)
    row = dict(
        name=NAME,
        job_id=JOB,
        enabled=1,
        version_number=2,
        session_id=3,
        history_id=42,
        process_id=17, check_pid=0,
        active=0,
        requested=None,
        started=None,
    )
    auth = dict(can_execute=1, is_admin=1)
    caps = dict(major=16, engine=3, agent_xps=1)
    rows = [row]

    def query(connection, sql, params=()):
        if sql == agent._CAPABILITIES:
            return {"rows": [caps]}
        if "HAS_PERMS_BY_NAME" in sql:
            return {"rows": [auth]}
        assert params == (NAME,)
        assert NAME not in sql and "EXEC " not in sql
        return {"rows": rows}

    monkeypatch.setattr(agent, "execute_query", query)
    return connect, rows, auth, caps


@pytest.mark.parametrize("action", ["start_job", "stop_job"])
def test_preview_and_authorization(catalog, action):
    connect, rows, _, _ = catalog
    rows[0]["active"] = int(action == "stop_job")
    control = getattr(agent, action)
    for options in ({}, {"confirm": 1}, {"test": "False"}, {"confirm": 0, "test": True}):
        assert control(NAME, **options)["result"] is False
    for name in (None, " ", "x\0", "x" * 129):
        assert control(name, confirm=True)["result"] is False
    assert control(NAME, "host\\SQL", confirm=True)["result"] is False
    connect.assert_not_called()
    preview = control(NAME, test=True)
    assert preview["result"] is None and preview["accepted"] is False
    assert "run_id" not in preview
    connect.assert_called_once_with("MSSQLSERVER", {}, 10, "msdb")
    connect.return_value.cursor.assert_not_called()


@pytest.mark.parametrize("action,history", [("start_job", 0), ("start_job", 42), ("stop_job", 8)])
def test_guarded_submission(catalog, action, history):
    connect, rows, _, _ = catalog
    row = rows[0]
    row["history_id"] = history
    if action == "stop_job":
        row.update(
            active=1,
            enabled=0,
            requested="2026-01-01 10:00:00.000",
            started="2026-01-01 10:00:02.000",
        )
    result = getattr(agent, action)(NAME, confirm=True)
    assert result["result"] is True and result["accepted"] is True
    assert "completed" not in result
    if action == "start_job":
        assert result["run_id"] == f"{JOB.lower()}:3:{history}"
    else:
        assert "run_id" not in result
    cursor = connect.return_value.cursor.return_value
    cursor.execute.assert_called_once()
    sql, args = cursor.execute.call_args.args
    assert sql.count("?") == len(args)
    assert NAME not in sql and JOB not in sql and NAME in args and JOB.lower() in args
    assert args == (
        JOB.lower(),
        NAME,
        2,
        row["enabled"],
        17,
        3,
        history,
        row["active"],
        row["requested"] or "",
        row["started"] or "",
    )
    guard, dispatch = sql.split("EXEC @rc = ")
    for term in (
        "MAX(session_id)",
        "version_number",
        "process_id",
        "step_id = 0",
        "originating_server_id = 0",
        "server_id <> 0",
        "server_id = 0",
        "last_startup_time",
        "svc.status = 4",
        "IF NOT EXISTS",
        "version_number = ? AND enabled = ? AND process_id = ? AND session_id = ?",
        "history_id = ? AND active = ?",
        "ISNULL(requested, '') = ? AND ISNULL(started, '') = ?",
        "active",
        "THROW",
        "varbinary",
        "history_id",
    ):
        assert term in guard
    assert dispatch.startswith(f"dbo.sp_{action} @job_id = @id;")
    assert "ISNULL(@rc, 1) <> 0" in dispatch
    assert "@job_name" not in sql and "@step_name" not in sql
    cursor.nextset.assert_called_once()


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", NAME.lower()),
        ("enabled", 0),
        ("active", 1),
        ("active", 2),
        ("job_id", "invalid"),
        ("job_id", JOB.replace("-", "")),
        ("session_id", 0),
        ("process_id", None),
        ("history_id", -1),
        ("history_id", True),
        ("version_number", None),
        ("is_admin", None),
        ("can_execute", 0),
        ("agent_xps", 0),
        ("engine", 4),
    ],
)
def test_refusal_before_dispatch(catalog, field, value):
    connect, rows, auth, caps = catalog
    for source in (rows[0], auth, caps):
        if field in source:
            source[field] = value
    assert agent.start_job(NAME, confirm=True)["result"] is False
    connect.return_value.cursor.assert_not_called()


def test_idle_missing_or_ambiguous(catalog):
    connect, rows, _, _ = catalog
    assert agent.stop_job(NAME, confirm=True)["result"] is False
    rows.append(rows[0])
    assert agent.start_job(NAME, confirm=True)["result"] is False
    rows.clear()
    assert agent.start_job(NAME, confirm=True)["result"] is False
    connect.return_value.cursor.assert_not_called()


@pytest.mark.parametrize("failure", ["execute", "nextset", "close"])
def test_no_replay_or_provider_detail(catalog, failure):
    connect, _, _, _ = catalog
    conn = connect.return_value
    cursor = conn.cursor.return_value
    target = conn.close if failure == "close" else getattr(cursor, failure)
    target.side_effect = RuntimeError("private")
    result = agent.start_job(NAME, confirm=True)
    assert result["result"] is False and "uncertain" in result["error"]
    assert "private" not in str(result) and "run_id" not in result
    connect.assert_called_once()
    cursor.execute.assert_called_once()
