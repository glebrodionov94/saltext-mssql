"""SQL Agent lifecycle tests through the public Salt interfaces."""

import re
import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_agent_mod as agent
from saltext.mssql.states import win_mssql_agent_failsafe_mod as failsafe
from saltext.mssql.utils import _agent_plans as plans


_ACCESS = {"is_admin": 1, "setter": 100}
_NONE = {"name": "", "notification_method": 0}
_DBA = {"name": "DBA", "notification_method": 1}
_OPERATOR = {"name": "DBA", "email_address": "dba@example.org"}


class AgentFailsafeTests(unittest.TestCase):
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
        for state in (failsafe,):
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
            failsafe.managed("DBA", ensure="absent"),
        ):
            self.assertIs(result["result"], False)
        self.connect.assert_not_called()

    def test_virtual(self):
        for module in (failsafe,):
            self.assertEqual(module.__virtual__(), module.__virtualname__)

    def test_failsafe_preview(self):
        self.opts["test"] = True
        self.rows = [_ACCESS, _NONE, None]
        for result in (
            failsafe.managed("DBA", notification_method="NotifyEmail"),
        ):
            self.assertIsNone(result["result"], result)
            self.assertTrue(result["changes"])
        self.assertFalse(self.rows)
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
            self.assertEqual(result["plan"]["notification_method"]["new"], expected)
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

    def test_failsafe_settings_roundtrip(self):
        self.rows = [_ACCESS, _DBA, _ACCESS, _DBA, _OPERATOR, _ACCESS,
                     dict(_DBA, notification_method=3)]
        settings = agent.failsafe_info()["item"]["settings"]
        self.assertEqual(settings, {"notification_method": "NotifyEmail"})
        self.assertEqual(agent.manage_failsafe("DBA", **settings, test=True)["status"], "noop")
        self.assertIsNone(agent.failsafe_info()["item"]["settings"])
        self.cursor.execute.assert_not_called()

    def test_validate_method_before_connect(self):
        for args in (dict(notification_method=3), dict(notification_method="unknown"),
                     dict(allow_replace=1), dict(ensure="absent", notification_method="Pager")):
            self.assertIs(agent.manage_failsafe("DBA", test=True, **args)["result"], False)
        self.connect.assert_not_called()

    def test_missing_operator_without_diff_is_not_a_valid_plan(self):
        self.rows = [_ACCESS, _DBA, None]
        result = agent.manage_failsafe("DBA", test=True)
        self.assertIs(result["result"], False)
        self.assertEqual(result["pending"], ["operator"])
        self.cursor.execute.assert_not_called()

    def test_replacement_checks_preserved_mask_and_reports_only_verified_name(self):
        other = {"name": "Other"}
        self.rows = [_ACCESS, _DBA, other, _ACCESS, dict(other, notification_method=2), other]
        reply = agent.manage_failsafe("Other", allow_replace=True, confirm=True)
        self.assertIs(reply["result"], False)
        self.assertEqual(reply["status"], "partial")
        self.assertEqual(reply["changes"], {"name": {"old": "DBA", "new": "Other"}})
        self.cursor.execute.assert_called_once()
