"""SQL Agent plans, SQL bindings, capability checks and Salt state returns."""

import re
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_agent_mod as agent
from saltext.mssql.states import win_mssql_agent_alert_mod as alert
from saltext.mssql.states import win_mssql_agent_notification_mod as notification
from saltext.mssql.states import win_mssql_agent_operator_mod as operator


class AgentTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.connect = stack.enter_context(patch.object(agent, "connect"))
        stack.enter_context(patch.object(agent, "__pillar__", {}, create=True))
        self.conn = self.connect.return_value
        self.cursor = self.conn.cursor.return_value
        self.cursor.nextset.return_value = False
        self.caps = {"major": 16, "engine": 3, "agent_xps": 1}
        self.perms = {"can_execute": 1, "is_admin": 1}
        self.rows = []
        stack.enter_context(patch.object(agent, "execute_query", self._query))
        self.opts = {"test": False}
        functions = {
            "win_mssql_agent.manage_operator": agent.manage_operator,
            "win_mssql_agent.manage_alert": agent.manage_alert,
            "win_mssql_agent.manage_email_notification": agent.manage_email_notification,
        }
        for state in (operator, alert, notification):
            stack.enter_context(patch.object(state, "__opts__", self.opts, create=True))
            stack.enter_context(patch.object(state, "__salt__", functions, create=True))

    def _query(self, conn, sql, params=()):
        self.assertIs(conn, self.conn)
        if "SERVERPROPERTY" in sql:
            return {"rows": [self.caps]}
        if "HAS_PERMS_BY_NAME" in sql:
            return {"rows": [self.perms]}
        self.assertEqual(sql.count("?"), len(params))
        row = self.rows.pop(0)
        return {"rows": [row] if row else []}

    def assert_write(self, proc, expected):
        self.cursor.execute.assert_called_once()
        sql, params = self.cursor.execute.call_args.args
        self.assertIn(f"EXEC @rc = dbo.sp_{proc} ", sql)
        self.assertIn("THROW", sql)
        names = re.findall(r"@([a-z_]+) = [?]", sql)
        self.assertEqual(dict(zip(names, params, strict=True)), expected)
        self.assertEqual(sql.count("?"), len(expected))
        self.cursor.close.assert_called_once()
        self.conn.close.assert_called_once()

    def test_virtual(self):
        with patch.object(agent, "is_windows", return_value=False):
            self.assertFalse(agent.__virtual__()[0])
        for state in (alert, operator, notification):
            self.assertEqual(state.__virtual__(), state.__virtualname__)

    def test_requires_confirmation(self):
        for result in (
            agent.manage_operator("DBA", confirm=1),
            agent.manage_alert("IO", severity=17),
            agent.manage_email_notification("IO", "DBA", ensure="absent"),
            agent.manage_operator("DBA", confirm=True, test="True"),
        ):
            self.assertIs(result["result"], False)
        self.connect.assert_not_called()

    def test_invalid_inputs_never_connect(self):
        for inputs in (
            {}, {"severity": True}, {"severity": 26}, {"severity": 0},
            {"message_id": 0}, {"message_id": 2**31}, {"message_id": 1.5},
            {"severity": 16, "message_id": 825}, {"severity": 1, "ensure": "absent"},
        ):
            with self.subTest(inputs=inputs):
                self.assertIs(agent.manage_alert("A", test=True, **inputs)["result"], False)
        for name in ("", " ", "D%BA", "A\x00B", "x" * 129, "😀" * 65):
            self.assertIs(operator.present(name)["result"], False)
        self.assertFalse(operator.present("DBA", email_address="x" * 101)["result"])
        self.assertFalse(operator.present("DBA", enabled=1)["result"])
        self.connect.assert_not_called()

    def test_info(self):
        self.rows = [None, dict(name="A", severity=17, message_id=0, enabled=True), {"alert_name": "A", "operator_name": "O", "notification_method": 2}]
        self.assertFalse(agent.operator_info("O")["exists"])
        self.assertEqual(agent.alert_info("A")["item"]["state"]["severity"], 17)
        info = agent.notification_info("A", "O")
        self.assertEqual(info["item"]["state"]["notification_method"], 2)
        self.cursor.execute.assert_not_called()

    def test_unsupported_version_and_edition(self):
        for major, engine in ((10, 3), (16, 4), (16, 5), (None, None)):
            self.caps.update(major=major, engine=engine)
            self.assertIn("2012", operator.present("A")["comment"])
        self.cursor.execute.assert_not_called()

    def test_disabled_xps_and_permissions(self):
        self.rows = [None, None, {"severity": 12, "message_id": 0}]
        self.caps["agent_xps"] = 0
        self.assertIn("XPs", operator.present("A")["comment"])
        self.caps["agent_xps"] = 1
        self.perms["can_execute"] = None
        self.assertIn("EXECUTE", operator.present("A")["comment"])
        self.perms.update(can_execute=1, is_admin=0)
        self.assertIn("sysadmin", alert.present("A", severity=14)["comment"])
        self.cursor.execute.assert_not_called()

    def test_preview_and_noop(self):
        self.opts["test"] = True
        self.rows = [None, {"severity": 17, "message_id": 0}, None,
                     dict(alert_name=None, operator_name=None, notification_method=None)]
        plan = alert.present("Sev17", severity=17)
        self.assertIsNone(plan["result"])
        self.assertEqual(plan["changes"]["alert"]["new"]["severity"], 17)
        same = alert.present("Sev17", severity=17)
        self.assertIs(same["result"], True)
        self.assertEqual(same["changes"], {})
        self.assertIsNone(operator.present("O")["result"])
        self.assertIsNone(notification.email_present("A", "O")["result"])
        self.cursor.execute.assert_not_called()

    def test_operator_creation_binds_values(self):
        name = "O'Brien"
        self.rows = [None, {"name": name, "email_address": "ops@example.org", "enabled": False}]
        result = operator.present(name, "ERP", email_address="ops@example.org", enabled=False)
        self.assertIs(result["result"], True, result)
        self.connect.assert_called_once_with("ERP", {}, 10, "msdb")
        self.assertNotIn(name, self.cursor.execute.call_args.args[0])
        self.assert_write(
            "add_operator", {"name": name, "email_address": "ops@example.org", "enabled": False}
        )

    def test_omitted_properties_preserved(self):
        current = {"name": "O", "email_address": "old@example.org", "enabled": False}
        updated = dict(current, email_address="ops@example.org")
        self.rows = [current, current, updated, updated]
        self.assertEqual(operator.present("O")["changes"], {})
        self.assertTrue(operator.present("O", email_address=updated["email_address"])["changes"])
        repeat = operator.present("O", email_address=updated["email_address"])
        self.assertEqual(repeat["changes"], {})
        sql, params = self.cursor.execute.call_args.args
        self.assertNotIn("@enabled", sql)
        self.assertEqual(params, ("O", "ops@example.org"))
        self.cursor.execute.assert_called_once()

    def test_message_to_severity(self):
        self.rows = [{"severity": 0, "message_id": 825}, {"severity": 25, "message_id": 0}]
        result = alert.present("A", severity=25)
        self.assertIs(result["result"], True, result)
        self.assertEqual(result["changes"]["message_id"], {"old": 825, "new": 0})
        self.assert_write("update_alert", {"name": "A", "message_id": 0, "severity": 25})

    def test_severity_to_message(self):
        self.rows = [{"severity": 16, "message_id": 0}, {"severity": 0, "message_id": 825}]
        self.assertTrue(alert.present("A", message_id=825)["result"])
        self.assert_write("update_alert", {"name": "A", "message_id": 825, "severity": 0})

    def test_create_disabled_alert(self):
        self.rows = [None, {"severity": 17, "message_id": 0, "enabled": False}]
        self.assertTrue(alert.present("A", severity=17, enabled=False)["result"])
        self.assert_write(
            "add_alert", {"name": "A", "message_id": 0, "severity": 17, "enabled": False}
        )

    def test_unmanaged_alert_type(self):
        self.rows = [{"severity": 0, "message_id": 0}]
        self.assertIs(alert.absent("WMI", allow_drop=True)["result"], False)
        self.cursor.execute.assert_not_called()

    def test_removal_requires_opt_in(self):
        self.assertFalse(operator.absent("O", allow_drop=1)["result"])
        self.assertFalse(alert.absent("A")["result"])
        self.assertFalse(notification.email_absent("A", "O")["result"])
        self.connect.assert_not_called()

    def test_remove_operator_preview(self):
        self.opts["test"] = True
        self.rows = [{"name": "O"}]
        self.assertIsNone(operator.absent("O", allow_drop=True)["result"])
        self.cursor.execute.assert_not_called()

    def test_remove_alert(self):
        self.rows = [{"severity": 16, "message_id": 0}, None]
        self.assertTrue(alert.absent("A", allow_drop=True)["result"])
        self.assert_write("delete_alert", {"name": "A"})

    def test_remove_operator(self):
        self.rows = [{"name": "O"}, None]
        self.assertTrue(operator.absent("O", allow_drop=True)["result"])
        self.assert_write("delete_operator", {"name": "O"})

    def test_missing_operator_or_alert(self):
        self.rows = [dict(alert_name=None, operator_name=None, notification_method=None)] * 2
        self.assertIs(notification.email_present("A", "O")["result"], False)
        self.assertEqual(notification.email_absent("A", "O", allow_drop=True)["changes"], {})
        self.cursor.execute.assert_not_called()

    def test_email_methods(self):
        for old, new, action in (
            (None, 1, "add"), (6, 7, "update"), (7, 6, "update"), (1, None, "delete")
        ):
            with self.subTest(old=old):
                self.conn.reset_mock()
                self.rows = [dict(alert_name="A", operator_name="O", notification_method=mask)
                             for mask in (old, new)]
                if new and new & 1:
                    result = notification.email_present("A", "O")
                else:
                    result = notification.email_absent("A", "O", allow_drop=True)
                self.assertIs(result["result"], True, result)
                args = {"alert_name": "A", "operator_name": "O"}
                if new:
                    args["notification_method"] = new
                self.assert_write(f"{action}_notification", args)

    def test_verification_catches_drift(self):
        self.rows = [None, None]
        result = operator.present("O")
        self.assertIs(result["result"], False)
        self.assertIn("verification failed", result["comment"])
        self.assertEqual(result["changes"], {})

    def test_odbc_late_error(self):
        self.rows = [None]
        self.cursor.nextset.side_effect = [True, RuntimeError("procedure failed")]
        result = operator.present("O")
        self.assertIs(result["result"], False)
        self.assertIn("procedure failed", result["comment"])
        self.cursor.close.assert_called_once()
        self.conn.close.assert_called_once()