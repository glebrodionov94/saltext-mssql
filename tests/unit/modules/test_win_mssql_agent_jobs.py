"""SQL Agent lifecycle tests through the public Salt interfaces."""

import re
import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_agent_mod as agent
from saltext.mssql.states import win_mssql_agent_failsafe_mod as failsafe
from saltext.mssql.states import win_mssql_agent_job_mod as job
from saltext.mssql.states import win_mssql_agent_schedule_mod as schedule
from saltext.mssql.utils import _agent_plans as plans


def _job(**changes):
    return {
        "name": "J",
        "owner_sid": "abcd",
        "originating_server_id": 0,
        "local_target": 1,
        "remote_target": 0,
        "enabled": False,
        "description": "Check",
        **changes,
    }


def _step(**changes):
    return {
        "step_id": 2,
        "step_name": "S",
        "command": "SELECT 1",
        "subsystem": "TSQL",
        "database_name": "master",
        "retry_attempts": 0,
        **changes,
    }


def _schedule(**changes):
    return {
        "schedule_id": 19,
        "owner_sid": "abcd",
        "originating_server_id": 0,
        "freq_type": 4,
        "freq_subday_type": 1,
        "freq_interval": 1,
        "freq_recurrence_factor": 0,
        "active_start_time": 13000,
        "job_count": 0,
        "enabled": True,
        **changes,
    }


_ACCESS = {"is_admin": 1, "setter": 100}
_NONE = {"name": "", "notification_method": 0}
_DBA = {"name": "DBA", "notification_method": 1}
_OPERATOR = {"name": "DBA", "email_address": "dba@example.org"}


class AgentJobTests(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(agent, "connect"))
        self.enterContext(patch.object(agent, "__pillar__", {}, create=True))
        self.conn = self.connect.return_value
        self.cursor = self.conn.cursor.return_value
        self.cursor.nextset.return_value = False
        self.rows = []
        self.denied = None
        self.enterContext(patch.object(agent, "execute_query", self.query))
        self.enterContext(patch.object(plans, "execute_query", self.query))
        self.opts = {"test": False}
        functions = {
            "win_mssql_agent." + key: value
            for key, value in vars(agent).items()
            if key.startswith("manage_")
        }
        for state in (job, schedule, failsafe):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))

    def query(self, conn, sql, params=()):
        self.assertIs(conn, self.conn)
        self.assertEqual(sql.count("?"), len(params))
        if "SERVERPROPERTY" in sql:
            return {"rows": [{"major": 16, "engine": 3, "agent_xps": 1}]}
        if "HAS_PERMS_BY_NAME" in sql:
            return {"rows": [{"can_execute": int(params[0] != self.denied), "is_admin": 1}]}
        row = self.rows.pop(0)
        return {"rows": [] if row is None else [row.copy()]}

    def write(self, index, proc):
        sql, params = self.cursor.execute.call_args_list[index].args
        self.assertIn(f"EXEC @rc = {proc} ", sql)
        keys = re.findall(r"@([a-z_]+) = [?]", sql)
        return dict(zip(keys, params, strict=True))

    def test_explicit_opt_in(self):
        for result in (
            job.absent("J"),
            job.step_absent("S", "J"),
            schedule.detached("N", "J"),
            schedule.absent("N", allow_drop=1),
            failsafe.managed("DBA", ensure="absent"),
            agent.manage_job("J", confirm=1),
            agent.manage_schedule("N", test="true", confirm=True),
        ):
            self.assertIs(result["result"], False)
        self.connect.assert_not_called()

    def test_virtual(self):
        for module in (job, schedule, failsafe):
            self.assertEqual(module.__virtual__(), module.__virtualname__)

    def test_preview_including_pending_dependencies(self):
        self.opts["test"] = True
        self.rows = [None, None, None, None, None, _ACCESS, _NONE, None]
        for result in (
            job.present("J"),
            job.step_present("S", "J", command="SELECT 1"),
            schedule.present("N", frequency="daily", start_time="01:30:00"),
            schedule.attached("N", "J"),
            failsafe.managed("DBA", notification_method="NotifyEmail"),
        ):
            self.assertIsNone(result["result"], result)
            self.assertTrue(result["changes"])
        self.assertFalse(self.rows)
        self.cursor.execute.assert_not_called()

    def test_create_job_disabled_and_local(self):
        self.rows = [None, _job(), _job()]
        result = job.present("J", instance_name="ERP", description="Check")
        self.assertIs(result["result"], True, result)
        self.connect.assert_called_once_with("ERP", {}, 10, "msdb")
        args = self.write(0, "dbo.sp_add_job")
        self.assertEqual(args, {"job_name": "J", "description": "Check", "enabled": False})
        self.assertEqual(self.write(1, "dbo.sp_add_jobserver")["server_name"], "(LOCAL)")
        self.conn.commit.assert_called_once()
        self.assertEqual(job.present("J", description="Check")["changes"], {})
        self.assertEqual(self.cursor.execute.call_count, 2)

    def test_preflight_checks_both_procedures(self):
        self.rows = [None]
        self.denied = "dbo.sp_add_jobserver"
        self.assertIn("EXECUTE", job.present("J")["comment"])
        self.cursor.execute.assert_not_called()

    def test_partial_job_creation_rolled_back(self):
        self.rows = [None]
        self.cursor.execute.side_effect = [None, RuntimeError("local target failed")]
        result = job.present("J")
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_failed_verification_rolled_back(self):
        self.rows = [_job(), _job()]
        self.assertIn("verification", job.present("J", enabled=True)["comment"])
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_repair_local_target_only(self):
        self.rows = [_job(local_target=0), _job()]
        self.assertTrue(job.present("J")["result"])
        self.cursor.execute.assert_called_once()
        self.write(0, "dbo.sp_add_jobserver")

    def test_omitted_enabled_preserved(self):
        self.rows = [_job(enabled=True), _job(enabled=True, description="New")]
        self.assertTrue(job.present("J", description="New")["result"])
        self.assertEqual(self.write(0, "dbo.sp_update_job"), {"job_name": "J", "description": "New"})

    def test_delete_preserves_schedules_and_history(self):
        self.rows = [_job(), None]
        self.assertTrue(job.absent("J", allow_drop=True)["result"])
        args = self.write(0, "dbo.sp_delete_job")
        self.assertEqual(args["delete_unused_schedule"], 0)
        self.assertEqual(args["delete_history"], 0)

    def test_multiserver_is_rejected(self):
        self.rows = [_job(remote_target=1), _job(originating_server_id=3),
                     _schedule(originating_server_id=5)]
        self.assertIn("Multiserver", job.present("J")["comment"])
        self.assertIn("Multiserver", job.step_present("S", "J", command="SELECT 1")["comment"])
        self.assertIn("Multiserver", schedule.absent("N", allow_drop=True)["comment"])
        self.cursor.execute.assert_not_called()

    def test_step_create_uses_parameters_and_redacts_command(self):
        command = "SELECT N'O''Brien'"
        self.rows = [_job(), None, _job(), _step(command=command), _job(), _step(command=command)]
        result = job.step_present("S", "J", command=command, database_name="master")
        self.assertTrue(result["result"], result)
        self.assertNotIn(command, str(result))
        self.assertNotIn(command, self.cursor.execute.call_args.args[0])
        args = self.write(0, "dbo.sp_add_jobstep")
        self.assertEqual(args["command"], command)
        self.assertEqual(args["subsystem"], "TSQL")
        self.assertNotIn("step_id", args)
        info = agent.step_info("S", "J")
        self.assertEqual(info["step"]["step_id"], 2)
        self.assertNotIn("command", info["step"])

    def test_step_update_uses_resolved_id(self):
        self.rows = [_job(), _step(), _job(), _step(retry_attempts=2)]
        result = job.step_present("S", "J", command="SELECT 1", retry_attempts=2)
        self.assertEqual(result["changes"], {"retry_attempts": {"old": 0, "new": 2}})
        self.assertEqual(self.write(0, "dbo.sp_update_jobstep")["step_id"], 2)

    def test_step_delete_only_one(self):
        self.rows = [_job(), _step(), _job(), None]
        self.assertTrue(job.step_absent("S", "J", allow_drop=True)["result"])
        self.assertEqual(self.write(0, "dbo.sp_delete_jobstep"), {"job_name": "J", "step_id": 2})

    def test_step_rejects_zero_and_wrong_subsystem(self):
        for row in (_step(step_id=0), _step(subsystem="SSIS")):
            self.rows = [_job(), row]
            self.assertFalse(job.step_absent("S", "J", allow_drop=True)["result"])
        self.cursor.execute.assert_not_called()

    def test_step_command_omitted_from_driver_errors(self):
        self.rows = [_job(), None]
        self.cursor.execute.side_effect = RuntimeError("SELECT secret")
        result = job.step_present("S", "J", command="SELECT secret")
        self.assertIs(result["result"], False)
        self.assertNotIn("secret", str(result))
        self.conn.rollback.assert_called_once()

    def test_step_input_validation(self):
        for kwargs in ({"retry_interval": -1}, {"retry_attempts": True}, {"on_fail_action": 4}):
            self.assertFalse(job.step_present("S", "J", command="SELECT 1", **kwargs)["result"])
        self.assertFalse(job.step_present("S", "J")["result"])
        self.cursor.execute.assert_not_called()

    def test_daily_schedule(self):
        self.rows = [None, _schedule(), _schedule()]
        options = {"frequency": "daily", "start_time": "01:30:00"}
        self.assertTrue(schedule.present("N", **options)["result"])
        args = self.write(0, "dbo.sp_add_schedule")
        self.assertEqual(args["active_start_time"], 13000)
        self.assertEqual(args["freq_type"], 4)
        self.assertEqual(schedule.present("N", **options)["changes"], {})
        self.cursor.execute.assert_called_once()

    def test_weekly_mask_and_shared_schedule(self):
        self.rows = [_schedule(job_count=2), _schedule(job_count=2),
                     _schedule(job_count=2, freq_interval=35, freq_type=8, freq_recurrence_factor=2)]
        options = dict(frequency="weekly", weekdays=["FRI", "sun", "mon", "mon"],
                       start_time="01:30:00", every=2)
        self.assertIn("allow_shared_update", schedule.present("N", **options)["comment"])
        result = schedule.present("N", **options, allow_shared_update=True)
        self.assertTrue(result["result"], result)
        args = self.write(0, "dbo.sp_update_schedule")
        self.assertEqual(args["freq_interval"], 35)
        self.assertEqual(args["freq_recurrence_factor"], 2)
        self.assertEqual(args["schedule_id"], 19)

    def test_invalid_frequencies(self):
        for opts in (
            {"frequency": "weekly"}, {"weekdays": ["fri"]}, {"every": 0}, {"every": True},
            {"frequency": "weekly", "weekdays": ["friday"]}, {"start_time": "24:00:00"},
            {"start_time": 123}, {"frequency": "monthly"},
        ):
            options = {"frequency": "daily", "start_time": "01:00:00", **opts}
            self.assertIs(schedule.present("N", **options)["result"], False)
        self.cursor.execute.assert_not_called()

    def test_schedule_removal(self):
        self.rows = [_schedule(job_count=1), _schedule(freq_subday_type=4), _schedule(), None]
        self.assertIn("Detach", schedule.absent("N", allow_drop=True)["comment"])
        self.assertFalse(schedule.absent("N", allow_drop=True)["result"])
        self.assertTrue(schedule.absent("N", allow_drop=True)["result"])
        self.assertEqual(self.write(0, "dbo.sp_delete_schedule")["force_delete"], 0)

    def test_attach_detach(self):
        link = {"job_name": "J", "schedule_id": 19}
        self.rows = [_job(), _schedule(), None, _job(), _schedule(), link,
                     _job(), _schedule(), link, _job(), _schedule(), None]
        self.assertTrue(schedule.attached("N", "J")["result"])
        self.assertTrue(schedule.detached("N", "J", allow_drop=True)["result"])
        self.write(0, "dbo.sp_attach_schedule")
        self.assertEqual(self.write(1, "dbo.sp_detach_schedule")["delete_unused_schedule"], 0)

    def test_attach_requires_both_and_same_owner(self):
        self.rows = [None, _schedule(), _job(), _schedule(owner_sid="ffff"), None]
        self.assertIn("must exist", schedule.attached("N", "J")["comment"])
        self.assertIn("same owner", schedule.attached("N", "J")["comment"])
        self.cursor.execute.assert_not_called()

    def test_failsafe_create_and_repeat(self):
        self.rows = [_ACCESS, _NONE, _OPERATOR, _ACCESS, _DBA, _OPERATOR,
                     _ACCESS, _DBA, _OPERATOR]
        result = failsafe.managed("DBA", notification_method="NotifyEmail")
        self.assertTrue(result["result"], result)
        args = self.write(0, "master.dbo.sp_MSsetalertinfo")
        self.assertEqual(args["notificationmethod"], 1)
        self.assertEqual(args["failsafeemailaddress"], _OPERATOR["email_address"])
        self.assertEqual(failsafe.managed("DBA")["changes"], {})
        self.cursor.execute.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_failsafe_method_mapping(self):
        for method, expected in (("None", 0), ("Pager", 2), ("NetSend", 4), ("NotifyAll", 7)):
            self.rows = [_ACCESS, _NONE, _OPERATOR]
            result = agent.manage_failsafe("DBA", notification_method=method, test=True)
            self.assertEqual(result["changes"]["notification_method"]["new"], expected)
        self.cursor.execute.assert_not_called()

    def test_failsafe_protects_other_operator(self):
        self.rows = [_ACCESS, _DBA, _ACCESS, _DBA, {"name": "Other"}]
        result = failsafe.managed("Other", ensure="absent", allow_drop=True)
        self.assertTrue(result["result"])
        self.assertEqual(result["changes"], {})
        self.assertIn("allow_replace", failsafe.managed("Other")["comment"])
        self.cursor.execute.assert_not_called()

    def test_failsafe_replace_preserves_method(self):
        other = {"name": "Other"}
        self.rows = [_ACCESS, _DBA, other, _ACCESS, dict(_DBA, name="Other"), other]
        self.assertTrue(failsafe.managed("Other", allow_replace=True)["result"])
        self.assertEqual(self.write(0, "master.dbo.sp_MSsetalertinfo")["notificationmethod"], 1)

    def test_failsafe_clear(self):
        self.rows = [_ACCESS, _DBA, _ACCESS, _NONE]
        self.assertTrue(failsafe.managed("DBA", ensure="absent", allow_drop=True)["result"])
        args = self.write(0, "master.dbo.sp_MSsetalertinfo")
        self.assertEqual(args["failsafeoperator"], "")
        self.assertEqual(args["notificationmethod"], 0)

    def test_failsafe_checks_permissions_and_capability(self):
        self.rows = [{"is_admin": 0}, dict(_ACCESS, setter=None), _NONE, _OPERATOR,
                     _ACCESS, _NONE, None]
        self.assertIn("sysadmin", failsafe.managed("DBA")["comment"])
        self.assertIn("sp_MSsetalertinfo", failsafe.managed("DBA")["comment"])
        self.assertIn("must exist", failsafe.managed("DBA")["comment"])
        self.cursor.execute.assert_not_called()

    def test_history(self):
        rows = [dict(instance_id=i, step_id=1, job_name="J", run_status=status,
                     retries_attempted=1, run_duration=250102, started_utc="2026-01-01T00:00:00Z",
                     message="secret", command="secret") for i, status in [(9, 0), (8, 2), (7, 1)]]
        with patch.object(agent, "execute_query", side_effect=[
            {"rows": [{"major": 16, "engine": 3, "agent_xps": 1}]}, {"rows": rows}
        ]) as query:
            page = agent.job_history("UTC", job_name="J", limit=2, before_id=10,
                                     since="2025-01-01T00:00:00Z")
        self.assertEqual(page["next_before_id"], 8)
        self.assertEqual([x["outcome"] for x in page["history"]], ["failed", "retry"])
        self.assertEqual(page["history"][0]["duration_seconds"], 90062)
        self.assertNotIn("secret", str(page))
        _, sql, params = query.call_args.args
        self.assertIn("ORDER BY h.instance_id DESC", sql)
        self.assertEqual(sql.count("?"), len(params))
        self.assertIn("J", params)
        self.assertIn(10, params)
        self.rows = [None]
        self.assertEqual(agent.job_history("UTC")["history"], [])

    def test_history_guard(self):
        for opts in (dict(limit=True), dict(limit=501), dict(before_id=0), dict(until="bad")):
            self.assertFalse(agent.job_history("UTC", **opts)["result"])
        self.connect.assert_not_called()
        self.connect.side_effect = RuntimeError("secret")
        result = agent.job_history("UTC")
        self.assertFalse(result["result"])
        self.assertNotIn("secret", str(result))

    def test_calendar_schedules(self):
        for opts, expected in [
            (dict(frequency="once", start_date="2030-01-02"),
             dict(freq_type=1, active_start_date=20300102, freq_interval=0)),
            (dict(frequency="monthly", day=31, every=2),
             dict(freq_type=16, freq_interval=31, freq_recurrence_factor=2)),
            (dict(frequency="monthly_relative", day="weekday", occurrence="last"),
             dict(freq_type=32, freq_interval=9, freq_relative_interval=16,
                  freq_recurrence_factor=1)),
        ]:
            self.rows = [None, _schedule(**expected), _schedule(**expected)]
            opts.update(start_time="01:30:00")
            self.assertTrue(schedule.present("N", **opts)["result"])
            self.assertEqual(schedule.present("N", **opts)["changes"], {})
        self.assertEqual(self.cursor.execute.call_count, 3)

    def test_shared_intraday_preview_and_repeat(self):
        opts = dict(frequency="daily", start_time="01:30:00", subday="minutes",
                    subday_interval=15, end_time="18:00:00")
        old = _schedule(job_count=2, freq_subday_interval=0, active_end_time=235959)
        new = dict(old, freq_subday_type=4, freq_subday_interval=15, active_end_time=180000)
        self.rows = [old, old, old, new, new]
        self.opts["test"] = True
        self.assertFalse(schedule.present("N", **opts)["result"])
        opts.update(allow_shared_update=True)
        preview = schedule.present("N", **opts)
        self.assertIsNone(preview["result"])
        self.assertEqual(set(preview["changes"]),
                         {"freq_subday_type", "freq_subday_interval", "active_end_time"})
        self.cursor.execute.assert_not_called()
        self.opts["test"] = False
        self.assertEqual(schedule.present("N", **opts)["changes"], preview["changes"])
        self.assertEqual(schedule.present("N", **opts)["changes"], {})
        self.assertEqual(self.cursor.execute.call_count, 1)

    def test_invalid_calendar(self):
        for fields in [dict(frequency="monthly", day=32), dict(subday_interval=1),
                       dict(frequency="once", start_date="2027-02-29"),
                       dict(subday="seconds", subday_interval=9), dict(end_time="00:00:00"),
                       dict(frequency="startup"), dict(frequency="idle")]:
            opts = dict(frequency="daily", start_time="01:30:00")
            opts.update(fields)
            self.assertFalse(schedule.present("N", **opts)["result"])
        self.cursor.execute.assert_not_called()
