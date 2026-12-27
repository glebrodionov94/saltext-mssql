"""SQL Agent ownership, destructive operation and verification regressions."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_agent_mod as agent
from saltext.mssql.states import win_mssql_agent_job_mod as job
from saltext.mssql.states import win_mssql_agent_operator_mod as operator
from saltext.mssql.states import win_mssql_agent_schedule_mod as schedule
from saltext.mssql.utils import _agent_plans as plans
from saltext.mssql.utils import _odbc


class AgentGuardTests(unittest.TestCase):
    def setUp(self):
        connect = self.enterContext(patch.object(agent, "connect"))
        self.conn = connect.return_value
        self.conn.autocommit = True
        self.cursor = self.conn.cursor.return_value
        self.cursor.nextset.return_value = False
        self.enterContext(patch.object(agent, "__pillar__", {}, create=True))
        self.enterContext(patch.object(agent, "execute_query", self.query))
        self.enterContext(patch.object(plans, "execute_query", self.query))
        self.opts = {"test": False}
        functions = {
            "win_mssql_agent." + k: v for k, v in vars(agent).items() if k.startswith("manage_")
        }
        for state in (job, operator, schedule):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))
        self.reads = []
        self.parent = dict(
            name="J",
            originating_server_id=0,
            remote_target=0,
            local_target=1,
            enabled=False,
            owner_sid="abcd",
        )
        self.target = dict(name="N", originating_server_id=0, schedule_id=10, owner_sid="abcd")
        self.link = dict(job_name="J", schedule_id=10)

    def query(self, conn, sql, params=()):
        if "SERVERPROPERTY" in sql:
            return {"rows": [dict(major=16, engine=3, agent_xps=1)]}
        if "HAS_PERMS_BY_NAME" in sql:
            return {"rows": [dict(can_execute=1, is_admin=1)]}
        self.reads.append((sql, conn.autocommit))
        row = self.rows.pop(0)
        return {"rows": [row.copy()] if row else []}

    def test_statement_denial_and_failed_rollback(self):
        self.rows = [None]
        self.cursor.execute.side_effect = RuntimeError(
            "42000",
            "[42000] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]"
            "private statement (229) (SQLExecDirectW)",
        )
        self.conn.rollback.side_effect = RuntimeError("private rollback")
        with patch.object(agent, "connect", return_value=_odbc._Connection(self.conn)) as connect:
            result = agent.manage_operator("Ops", confirm=True)
        connect.assert_called_once()
        self.cursor.execute.assert_called_once()
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.assertNotIn("private", str(result))
        self.assertIn("ODBC statement failed", result["error"])
        self.assertIn("permission_denied", result["error"])
        self.assertIn("rollback outcome uncertain", result["error"])

    def test_verification_and_failed_rollback(self):
        self.rows = [None, dict(self.parent, enabled=True)]
        self.conn.rollback.side_effect = RuntimeError("private rollback")
        result = job.present("J")
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.assertEqual(
            result["comment"], "SQL Agent verification failed; rollback outcome uncertain"
        )
        self.assertEqual(self.cursor.execute.call_count, 2)
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_job_commit_and_failed_rollback(self):
        self.rows = [None, self.parent]
        self.conn.commit.side_effect = RuntimeError("private commit")
        self.conn.rollback.side_effect = RuntimeError("private rollback")
        with patch.object(agent, "connect", return_value=_odbc._Connection(self.conn)) as connect:
            result = job.present("J")
        connect.assert_called_once()
        self.assertEqual(self.cursor.execute.call_count, 2)
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_called_once()
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.assertNotIn("private", str(result))
        self.assertIn("ODBC commit failed", result["comment"])
        self.assertIn("rollback outcome uncertain", result["comment"])

    def test_owner_drift_on_existing_link(self):
        for preview in (True, False):
            self.opts["test"] = preview
            for state, options in (
                (schedule.attached, {}),
                (schedule.detached, {"allow_drop": True}),
            ):
                with self.subTest(preview=preview, state=state.__name__):
                    self.rows = [self.parent, dict(self.target, owner_sid="eeff"), self.link]
                    result = state("N", "J", **options)
                    self.assertIs(result["result"], False, result)
                    self.assertIn("same owner", result["comment"])
                    self.cursor.execute.assert_not_called()

    def test_missing_owners_are_not_a_match(self):
        self.rows = [dict(self.parent, owner_sid=None), dict(self.target, owner_sid=None), None]
        result = schedule.attached("N", "J")
        self.assertIn("same owner", result["comment"])
        self.cursor.execute.assert_not_called()

    def test_link_verification_checks_owners(self):
        self.rows = [
            self.parent,
            self.target,
            None,
            self.parent,
            dict(self.target, owner_sid="eeff"),
            self.link,
        ]
        result = schedule.attached("N", "J")
        self.assertIs(result["result"], False, result)
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_shared_update_consent_does_not_override_owner_drift(self):
        current = dict(
            self.target,
            job_count=2,
            owner_sid=None,
            freq_type=4,
            freq_subday_type=1,
            freq_recurrence_factor=0,
            freq_interval=1,
            active_start_time=10000,
        )
        opts = dict(frequency="daily", start_time="02:00:00", allow_shared_update=True)
        for preview in (True, False):
            self.opts["test"] = preview
            self.rows = [current, dict(current, active_start_time=20000)]
            result = schedule.present("N", **opts)
            self.assertIs(result["result"], False, result)
            self.assertIn("owner", result["comment"])
            self.cursor.execute.assert_not_called()
        sql, autocommit = self.reads[-1]
        self.assertIn("dbo.sysjobs j WITH (HOLDLOCK)", sql)
        self.assertIn("j.owner_sid <> s.owner_sid", sql)
        self.assertFalse(autocommit)

    def test_create_verifies_disabled_default_but_repeat_preserves_enabled(self):
        enabled = dict(self.parent, enabled=True)
        self.rows = [None, enabled, enabled]
        result = job.present("J")
        self.assertIs(result["result"], False, result)
        self.assertIn("verification", result["comment"])
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()
        self.assertEqual(self.cursor.execute.call_count, 2)
        result = job.present("J")
        self.assertIs(result["result"], True, result)
        self.assertEqual(result["changes"], {})
        self.assertEqual(self.cursor.execute.call_count, 2)

    def test_operator_delete_keeps_lock_through_verification(self):
        self.rows = [{"name": "Ops"}, None, None]
        result = operator.absent("Ops", allow_drop=True)
        self.assertIs(result["result"], True, result)
        self.assertEqual(len(self.reads), 2)
        for sql, autocommit in self.reads:
            self.assertFalse(autocommit)
            self.assertIn("sysoperators WITH (HOLDLOCK)", sql)
        self.conn.commit.assert_called_once()
        self.assertEqual(operator.absent("Ops", allow_drop=True)["changes"], {})
        self.cursor.execute.assert_called_once()
        self.conn.commit.assert_called_once()

    def test_operator_unverified_delete_rolls_back(self):
        self.rows = [{"name": "Ops"}, {"name": "Ops"}]
        result = operator.absent("Ops", allow_drop=True)
        self.assertIs(result["result"], False, result)
        self.assertIn("verification failed", result["comment"])
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_notification_mask_and_both_parents_locked_before_write(self):
        self.rows = [{"notification_method": 6}, {"notification_method": 7}]
        result = agent.manage_email_notification("IO", "Ops", confirm=True)
        self.assertIs(result["result"], True, result)
        sql, autocommit = self.reads[0]
        self.assertFalse(autocommit)
        for table in ("sysalerts AS a", "sysoperators AS o", "sysnotifications AS n"):
            self.assertIn(table + " WITH (HOLDLOCK)", sql)
        self.assertEqual(self.cursor.execute.call_args.args[1], ("IO", "Ops", 7))
        self.conn.commit.assert_called_once()

    def test_detach_must_retain_original_schedule(self):
        for after in (None, dict(self.target, schedule_id=11)):
            with self.subTest(after=after):
                self.conn.reset_mock()
                self.rows = [self.parent, self.target, self.link, self.parent, after, None]
                result = schedule.detached("N", "J", allow_drop=True)
                self.assertIs(result["result"], False, result)
                self.assertIn("verification", result["comment"])
                self.conn.rollback.assert_called_once()
                self.conn.commit.assert_not_called()

    def test_detached_repeat_without_parents_is_noop(self):
        self.rows = [None, None]
        result = schedule.detached("N", "J", allow_drop=True)
        self.assertIs(result["result"], True, result)
        self.assertEqual(result["changes"], {})
        self.cursor.execute.assert_not_called()

    def test_owner_drift_does_not_hide_inventory_or_block_absent_noop(self):
        target = dict(self.target, owner_sid=None)
        self.rows = [self.parent, target, self.link, self.parent, target, None]
        self.assertTrue(agent.attachment_info("N", "J")["exists"])
        result = schedule.detached("N", "J", allow_drop=True)
        self.assertIs(result["result"], True, result)
        self.assertEqual(result["changes"], {})
        self.cursor.execute.assert_not_called()

    def test_shared_schedule_preview_apply_repeat(self):
        current = dict(
            self.target,
            job_count=2,
            freq_type=4,
            freq_subday_type=1,
            freq_recurrence_factor=0,
            freq_interval=1,
            active_start_time=10000,
        )
        updated = dict(current, active_start_time=20000)
        opts = dict(frequency="daily", start_time="02:00:00")
        self.rows = [current, current, current, updated, updated]
        self.opts["test"] = True
        refused = schedule.present("N", allow_shared_update=1, **opts)
        self.assertIs(refused["result"], False, refused)
        self.assertIn("allow_shared_update", refused["comment"])
        preview = schedule.present("N", allow_shared_update=True, **opts)
        self.assertIsNone(preview["result"], preview)
        self.assertNotIn("owner_sid", str(preview))
        self.cursor.execute.assert_not_called()
        self.opts["test"] = False
        result = schedule.present("N", allow_shared_update=True, **opts)
        self.assertIs(result["result"], True, result)
        self.assertEqual(result["changes"], preview["changes"])
        repeat = schedule.present("N", **opts)
        self.assertIs(repeat["result"], True, repeat)
        self.assertEqual(repeat["changes"], {})
        self.cursor.execute.assert_called_once()
        self.conn.commit.assert_called_once()
