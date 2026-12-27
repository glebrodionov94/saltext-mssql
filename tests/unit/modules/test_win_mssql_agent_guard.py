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
        self.assertIn("ODBC statement failed", result["error"])
        self.assertIn("permission_denied", result["error"])
        self.assertIn("rollback outcome uncertain", result["error"])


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
