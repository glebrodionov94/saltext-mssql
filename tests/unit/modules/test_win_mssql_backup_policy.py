"""Backup policy tests; never connect to a real SQL instance."""

from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _agent_plans as plans


@pytest.fixture
def api(monkeypatch):
    from saltext.mssql.modules import win_mssql_backup_policy_mod as policy

    monkeypatch.setattr(policy, "__pillar__", {}, raising=False)
    monkeypatch.setattr(policy, "connect", Mock(), raising=False)
    monkeypatch.setattr(policy, "__salt__", {
        "win_mssql_backup.capabilities": lambda instance: {
            "result": True, "s3_backup_supported": instance == "MSSQLSERVER"
        }
    }, raising=False)
    return policy


@pytest.mark.parametrize("kind,copy,expected", [
    ("full", True, "COPY_ONLY"), ("log", True, "BACKUP LOG"),
    ("differential", False, "DIFFERENTIAL"), ("full", False, "BACKUP DATABASE"),
])
def test_command(api, kind, copy, expected):
    sql = api._command("db", r"D:\backup\db", kind, copy, "FULL", "MSSQLSERVER")
    assert expected in sql and "NEWID()" in sql and "CHECKSUM" in sql
    assert "COPY_ONLY" in sql if copy else "COPY_ONLY" not in sql


@pytest.mark.parametrize("target,kind,copy,model", [
    ("relative", "full", False, "FULL"), (r"D:\a", "log", False, "SIMPLE"),
    (r"D:\a", "differential", True, "FULL"), (r"D:\a", "log", 1, "FULL"),
    ("s3://secret@host/bucket/key", "full", False, "FULL"),
    ("s3://host/bucket/key?token=secret", "full", False, "FULL"),
    (r"D:\$(JOBID)", "full", False, "FULL"),
])
def test_invalid_target(api, target, kind, copy, model):
    with pytest.raises(ValueError):
        api._command("db", target, kind, copy, model, "MSSQLSERVER")


def test_s3_length_boundary(api):
    prefix = "s3://host/bucket/folder/".ljust(218, "x")
    assert prefix in api._command("db", prefix, "log", False, "FULL", "MSSQLSERVER")
    with pytest.raises(ValueError):
        api._command("db", prefix + "x", "log", False, "FULL", "MSSQLSERVER")


def test_s3(api):
    target = "s3://host:9000/bucket/db"
    sql = api._command("db", target, "full", False, "FULL", "MSSQLSERVER")
    assert "URL" in sql and "CREDENTIAL" not in sql
    with pytest.raises(ValueError):
        api._command("db", target, "full", False, "FULL", "OLD")


@pytest.fixture
def catalog(api, monkeypatch):
    from saltext.mssql.states import win_mssql_backup_policy_mod as policy
    from saltext.mssql.states import win_mssql_backup_schedule_mod as schedule

    data = {"major": 16, "engine": 3, "agent_xps": 1, "running": 1}

    def query(conn, sql, params=()):
        assert sql.count("?") == len(params)
        if "SERVERPROPERTY" in sql and "Agent XPs" in sql:
            row = data
        elif "sys.dm_server_services" in sql:
            row = data
        elif "sys.databases" in sql:
            row = {"recovery": "FULL"}
        elif "HAS_PERMS" in sql:
            row = {"can_execute": 1, "is_admin": 1}
        elif "sysschedules" in sql:
            row = data.get("schedule")
        elif "sysjobsteps" in sql:
            row = data.get("step")
        elif "sysjobschedules" in sql:
            row = data.get("link")
        elif "sysjobs" in sql:
            row = data.get("job")
        else:
            raise AssertionError(sql)
        return {"rows": [row.copy()] if row else []}

    monkeypatch.setattr(plans, "execute_query", query)
    monkeypatch.setattr(api._agent, "execute_query", query)
    data["writes"] = []

    def write(conn, proc, args):
        data["writes"].append(proc)
        if proc == "dbo.sp_add_job":
            data["job"] = dict(name=args["job_name"], description=args["description"],
                               enabled=args["enabled"], originating_server_id=0, owner_sid="A",
                               remote_target=0, local_target=0, start_step_id=1)
        elif proc == "dbo.sp_add_jobserver":
            data["job"]["local_target"] = 1
        elif proc == "dbo.sp_add_jobstep":
            data["step"] = dict(args, step_id=1)
        elif proc == "dbo.sp_update_jobstep":
            data["step"].update(args)
        elif proc == "dbo.sp_add_schedule":
            data["schedule"] = dict(args, schedule_id=4, originating_server_id=0,
                                    owner_sid="A", job_count=0)
        elif proc == "dbo.sp_attach_schedule":
            data["link"] = {"schedule_id": 4, "job_name": args["job_name"]}
            data["schedule"]["job_count"] += 1
        elif proc == "dbo.sp_detach_schedule":
            assert args["delete_unused_schedule"] == 0
            data["schedule"]["job_count"] -= 1
            del data["link"]
        elif proc == "dbo.sp_delete_schedule":
            del data["schedule"]
        elif proc == "dbo.sp_delete_job":
            assert args["delete_unused_schedule"] == 0
            del data["job"], data["step"]
        else:
            raise AssertionError(proc)

    monkeypatch.setattr(api._agent, "_execute", write)
    opts = {"test": False}
    for module in (policy, schedule):
        monkeypatch.setattr(module, "__opts__", opts, raising=False)
        monkeypatch.setattr(module, "__salt__", {
            "win_mssql_backup_policy.manage": api.manage,
            "win_mssql_backup_policy.manage_schedule": api.manage_schedule,
        }, raising=False)
    return policy, schedule, data, opts


POLICY = dict(name="night", settings=dict(database="db", destination=r"D:\backup\db", backup_type="full", copy_only=False))
WHEN = dict(name="night", settings=dict(frequency="daily", start_time="02:00:00"))


def test_lifecycle(catalog):
    policy, schedule, data, opts = catalog
    opts["test"] = True
    assert policy.managed(**POLICY)["result"] is None
    assert schedule.managed(**WHEN)["result"] is None
    assert not data["writes"]
    opts["test"] = False
    assert policy.managed(**POLICY)["result"] is True
    assert schedule.managed(**WHEN)["result"] is True
    data["writes"].clear()
    for result in (policy.managed(**POLICY), schedule.managed(**WHEN)):
        assert result["result"] is True and not result["changes"]
    assert not data["writes"]
    data["step"]["command"] = "secret"
    result = policy.managed(**POLICY)
    assert result["result"] and "secret" not in str(result) and "BACKUP DATABASE" not in str(result)
    assert data["writes"] == ["dbo.sp_update_jobstep"]
    assert not policy.absent("night", allow_drop=True)["result"]
    assert not schedule.absent("night")["result"]
    assert schedule.absent("night", allow_drop=True)["result"]
    assert "schedule" not in data
    assert policy.absent("night", allow_drop=True)["result"]
    assert policy.absent("night", allow_drop=True)["changes"] == {}


def test_ownership(catalog):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"]
    assert schedule.managed(**WHEN)["result"]
    data["schedule"]["job_count"] = 2
    data["writes"].clear()
    assert not schedule.managed(**dict(WHEN, settings=dict(WHEN["settings"], start_time="03:00:00")))["result"]
    assert not data["writes"]
    assert schedule.absent("night", allow_drop=True)["result"]
    assert data["schedule"]["job_count"] == 1
    data["job"]["description"] = "foreign"
    assert not policy.absent("night", allow_drop=True)["result"]
    assert data["writes"] == ["dbo.sp_detach_schedule"]


@pytest.mark.parametrize("field,value", [("running", 0), ("agent_xps", 0), ("engine", 4)])
def test_unavailable(catalog, field, value):
    policy, schedule, data, opts = catalog
    data[field] = value
    for result in (policy.managed(**POLICY), schedule.managed(**WHEN)):
        assert not result["result"] and "unsupported" in result["comment"].lower()
    assert not data["writes"]


def test_refuse_foreign_trigger(catalog):
    policy, schedule, data, opts = catalog
    assert policy.managed(**POLICY)["result"]
    data["writes"].clear()
    data["link"] = {"schedule_id": 76}
    assert not policy.managed("night", settings=dict(POLICY["settings"], enabled=True))["result"]
    assert not schedule.managed(**WHEN)["result"]
    assert not data["writes"]


def test_disabled_agent_on_connect(api):
    api.connect.side_effect = RuntimeError("secret")
    result = api.manage(**POLICY, test=True)
    assert "unsupported" in result["error"]["message"].lower()
    assert "secret" not in str(result)


def test_post_write_rollback(api, catalog, monkeypatch):
    policy, _, data, _ = catalog
    monkeypatch.setattr(api._agent, "_execute", Mock())
    assert not policy.managed(**POLICY)["result"]
    api.connect.return_value.rollback.assert_called_once()
    api.connect.return_value.commit.assert_not_called()

@pytest.mark.parametrize("phase", ["commit", "rollback", "close"])
def test_transaction_failure(api, catalog, monkeypatch, phase):
    conn = api.connect.return_value
    getattr(conn, phase).side_effect = RuntimeError("Sentinel")
    if phase == "rollback":
        monkeypatch.setattr(api._agent, "_execute", Mock(side_effect=RuntimeError("Sentinel")))
    result = api.manage(**POLICY, confirm=True)
    assert result["result"] is False and result["phase"] == phase
    assert result["status"] == ("partial" if phase == "close" else "uncertain")
    assert result["outcome_unknown"] is (phase != "close")
    assert result["committed"] is (phase == "close")
    assert bool(result["changes"]) is (phase == "close")
    assert "Sentinel" not in str(result)


@pytest.mark.parametrize("target", ["s3://host/a..b/file", "s3://host:99999/bucket/db",
                                    "s3://bad-.host/bucket/file", "s3://host/bucket/".ljust(219, "x")])
def test_invalid_s3_prefix(api, target):
    with pytest.raises(ValueError):
        api._command("db", target, "full", False, "FULL", "MSSQLSERVER")


@pytest.mark.parametrize("options", [
    {"frequency": "weekly", "weekdays": ["sun", "fri"], "every": 2},
    {"frequency": "once", "start_date": "2031-12-01"},
    {"frequency": "monthly", "day": 5},
    {"frequency": "monthly_relative", "day": "weekday", "occurrence": "last"},
    {"subday": "minutes", "subday_interval": 10, "end_time": "11:00:00"},
])
def test_owned_projection(api, catalog, options):
    policy, schedule, data, _ = catalog
    assert api.manage_schedule(**WHEN, test=True)["parent_missing"] is True
    assert policy.managed(**POLICY)["result"]
    assert schedule.managed(**dict(WHEN, settings=dict(WHEN["settings"], **options)))["result"]
    data["writes"].clear()
    observed = api.info("night")
    assert observed["result"] and observed["exists"] and "BACKUP" not in repr(observed)
    assert api.manage("night", settings=observed["item"]["settings"], test=True)["status"] == "noop"
    assert api.manage_schedule("night", settings=observed["item"]["relationships"]["schedule"]["settings"], test=True)["status"] == "noop"
    changed = api.manage("night", settings=dict(POLICY["settings"], destination=r"D:\other"), test=True)
    assert changed["plan"]["step"]["destination"] == {"old": POLICY["settings"]["destination"], "new": r"D:\other"}
    data["step"]["command"] += "Sentinel"
    refused = api.info("night")
    assert not refused["result"] and "Sentinel" not in repr(refused)
    assert not data["writes"]

@pytest.mark.parametrize("bad", [None, {}, {"unknown": True}, {"enabled": 1}, {"enabled": None}])
def test_invalid_settings(api, bad):
    for manage in (api.manage, api.manage_schedule):
        reply = manage("night", settings=bad, confirm=True)
        assert reply["status"] == "failed" and reply["error"]["stage"] == "input"
    api.connect.assert_not_called()


def test_plan_contract(api, catalog):
    assert api.info("night") == dict(result=True, exists=False, item=None)
    planned = api.manage(**POLICY, test=True)
    assert planned["status"] == "planned" and planned["result"] is True and not planned["changes"]
    applied = api.manage(**POLICY, confirm=True)
    assert applied["status"] == "applied" and planned["plan"] == applied["changes"]
    assert api.info("night")["item"]["id"] == {"name": "night"}
    assert api.manage(**POLICY, confirm=True)["status"] == "noop"


def test_calendar_public_delta_and_repeat(api, catalog):
    _, _, data, _ = catalog
    assert api.manage(**POLICY, confirm=True)["status"] == "applied"
    planned = api.manage_schedule(**WHEN, test=True)
    assert planned["plan"]["schedule"]["start_time"] == {"old": None, "new": "02:00:00"}
    applied = api.manage_schedule(**WHEN, confirm=True)
    assert applied["changes"] == planned["plan"]
    data["writes"].clear()
    revised = dict(WHEN["settings"], start_time="03:00:00")
    change = api.manage_schedule("night", settings=revised, test=True)
    assert change["plan"] == {"schedule": {"start_time": {"old": "02:00:00", "new": "03:00:00"}}}
    assert not data["writes"]


def test_omitted_enabled_is_pinned_through_readback(api, catalog, monkeypatch):
    _, _, data, _ = catalog
    write = api._agent._execute

    def corrupt(conn, proc, args):
        write(conn, proc, args)
        data["job"]["enabled"] = True

    monkeypatch.setattr(api._agent, "_execute", corrupt)
    result = api.manage(**POLICY, confirm=True)
    assert result["status"] == "failed" and result["phase"] == "verification"
    api.connect.return_value.rollback.assert_called_once()
    api.connect.return_value.commit.assert_not_called()
