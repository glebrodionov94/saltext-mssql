"""SQL Agent ownership, destructive operation and verification regressions."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_agent_mod as agent
from saltext.mssql.states import win_mssql_agent_operator_mod as operator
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
        self.opts = {"test": False}
        functions = {
            "win_mssql_agent." + k: v for k, v in vars(agent).items() if k.startswith("manage_")
        }
        for state in (operator,):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))
        self.reads = []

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
        self.assertIn("ODBC statement failed", result["error"]["message"])
        self.assertIn("permission_denied", result["error"]["message"])
        self.assertIn("rollback outcome uncertain", result["error"]["message"])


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
        self.rows = [dict(alert_name="IO", operator_name="Ops", notification_method=mask)
                     for mask in (6, 7)]
        result = agent.manage_email_notification("IO", "Ops", confirm=True)
        self.assertIs(result["result"], True, result)
        sql, autocommit = self.reads[0]
        self.assertFalse(autocommit)
        for table in ("sysalerts AS a", "sysoperators AS o", "sysnotifications AS n"):
            self.assertIn(table + " WITH (HOLDLOCK)", sql)
        self.assertEqual(self.cursor.execute.call_args.args[1], ("IO", "Ops", 7))
        self.conn.commit.assert_called_once()

    def test_redact_provider_and_loader_errors(self):
        with patch.object(agent, "connect", side_effect=ValueError("synthetic-secret")):
            self.assertNotIn("synthetic-secret", str(agent.manage_operator("Ops", test=True)))
        with patch.dict(operator.__salt__, {"win_mssql_agent.manage_operator":
                                           unittest.mock.Mock(side_effect=RuntimeError("synthetic-secret"))}):
            result = operator.present("Ops")
            self.assertIs(result["result"], False)
            self.assertNotIn("synthetic-secret", str(result))

    def test_strict_test_and_mutation_ensure(self):
        self.opts["test"] = "false"
        with patch.object(agent, "connect") as connect:
            self.assertIs(operator.present("Ops")["result"], False)
            for function, args in ((agent.manage_operator, ("Ops",)), (agent.manage_alert, ("IO",)),
                                   (agent.manage_email_notification, ("IO", "Ops")),
                                   (agent.manage_failsafe, ("Ops",))):
                self.assertIs(function(*args, ensure="info")["result"], False)
            connect.assert_not_called()

    def test_parent_flags_and_pending(self):
        missing = dict(alert_name="IO", operator_name=None, notification_method=None)
        self.rows = [missing, missing, dict(missing, operator_name="Ops", notification_method=2)]
        info = agent.notification_info("IO", "Ops")
        self.assertTrue(info["alert_exists"])
        self.assertFalse(info["operator_exists"] or info["email_enabled"] or info["exists"])
        preview = agent.manage_email_notification("IO", "Ops", test=True)
        self.assertEqual(preview["pending"], ["operator"])
        info = agent.notification_info("IO", "Ops")
        self.assertTrue(info["exists"] and info["operator_exists"])
        self.assertFalse(info["email_enabled"])
        self.cursor.execute.assert_not_called()

    def test_alert_settings_roundtrip(self):
        row = dict(name="IO", enabled=False, severity=0, message_id=825)
        self.rows = [row, row, dict(row, message_id=0)]
        settings = agent.alert_info("IO")["item"]["settings"]
        self.assertEqual(settings, dict(enabled=False, message_id=825))
        self.assertEqual(agent.manage_alert("IO", **settings, test=True)["status"], "noop")
        self.assertIsNone(agent.alert_info("IO")["item"]["settings"])
        self.cursor.execute.assert_not_called()

    def test_ambiguous_alert_is_not_managed(self):
        self.rows = [dict(name="IO", severity=17, message_id=825, enabled=True)]
        result = agent.manage_alert("IO", severity=17, test=True)
        self.assertIs(result["result"], False)
        self.cursor.execute.assert_not_called()

    def test_pending_on_apply_refusal(self):
        self.rows = [dict(alert_name=None, operator_name="Ops", notification_method=None)]
        result = agent.manage_email_notification("IO", "Ops", confirm=True)
        self.assertIs(result["result"], False)
        self.assertEqual(result["pending"], ["alert"])
        self.cursor.execute.assert_not_called()