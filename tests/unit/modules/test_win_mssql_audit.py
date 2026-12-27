"""SQL Audit boundaries: never execute DDL against a real instance."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_audit_mod as api
from saltext.mssql.states import win_mssql_audit_mod as state
from saltext.mssql.utils import _audit as audit


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.enterContext(patch.object(api, "connect"))
        self.enterContext(patch.object(state, "__salt__", {"win_mssql_audit.manage": api.manage},
                                       create=True))
        self.opts = {"test": True}
        self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
        self.read = self.enterContext(patch.object(audit, "snapshot"))
        self.write = self.enterContext(patch.object(audit, "execute"))
        self.enterContext(patch.object(audit.os.path, "isdir", return_value=True))
        self.item = dict(scope="audit", name="Trail", database=None, target="C:\\Logs\\",
                         enabled=True, guid="guid", destination="FILE", runtime="STARTED")
        self.data = dict(items=[], databases=["Sales"], major=15, engine=2, edition="Standard",
                         is_admin=1)
        self.read.return_value = self.data

    def test_preview_and_apply(self):
        self.assertIsNone(state.present("Trail", target="C:/Logs")["result"])
        self.write.assert_not_called()
        self.opts["test"] = False
        final = dict(self.data, items=[self.item])
        self.read.side_effect = [self.data, final, final]
        applied = state.managed("Trail", target="C:/Logs")
        self.assertTrue(applied["result"], applied)
        self.assertTrue(applied["changes"]["enabled"])
        self.assertEqual(state.managed("Trail", target="c:/logs/")["changes"], {})
        self.assertEqual(self.write.call_count, 2)
        self.assertIn("CREATE SERVER AUDIT [Trail]", self.write.call_args_list[0].args[1])
        self.assertIn("STATE = ON", self.write.call_args_list[1].args[1])

    def test_scoped_specifications(self):
        for scope, db, action in [("server", None, "FAILED_LOGIN_GROUP"),
                                  ("database", "Sales", "DATABASE_OBJECT_CHANGE_GROUP")]:
            args = dict(scope=scope, database=db, target="Trail", actions=[action.lower(), action])
            self.read.side_effect = None
            self.data["items"] = []
            self.assertFalse(state.managed("Spec", **args)["result"])
            self.data["items"] = [self.item]
            self.assertIsNone(state.managed("Spec", **args)["result"])
            self.write.assert_not_called()
            self.opts["test"] = False
            spec = dict(name="Spec", scope=scope, database=db, actions=[action], enabled=True,
                        target="Trail", guid="guid", individual=False)
            final = dict(self.data, items=[self.item, spec])
            self.read.side_effect = [self.data, final, final]
            result = state.managed("Spec", **args)
            self.assertTrue(result["result"], result)
            self.assertEqual(state.managed("Spec", **args)["changes"], {})
            sql = self.write.call_args_list[0].args[1]
            self.assertIn(f"CREATE {scope.upper()} AUDIT SPECIFICATION [Spec]", sql)
            self.assertEqual(sql.count(action), 1)
            if db:
                self.assertIn("[Sales].sys.sp_executesql", sql)
            self.write.reset_mock()
            self.opts["test"] = True

    def test_action_drift_and_partial(self):
        spec = dict(name="Spec", scope="server", database=None, actions=["FAILED_LOGIN_GROUP"],
                    enabled=True, target="Trail", guid="guid", individual=False)
        self.data["items"] = [self.item, spec]
        args = dict(scope="server", target="Trail", actions=["SUCCESSFUL_LOGIN_GROUP"])
        self.assertFalse(state.managed("Spec", **args)["result"])
        self.assertEqual(state.present("Spec", **args)["changes"], {})
        result = state.managed("Spec", allow_change=True, **args)
        self.assertEqual(result["changes"]["planned"], ["disable", "actions", "enable"])
        self.write.assert_not_called()
        self.opts["test"] = False
        self.write.side_effect = [None, RuntimeError("private")]
        self.read.side_effect = [self.data, dict(self.data, items=[self.item, dict(spec, enabled=False)])]
        result = state.managed("Spec", allow_change=True, **args)
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {"completed": ["disable"], "enabled": False})
        self.assertNotIn("private", str(result))
        self.assertEqual(self.write.call_count, 2)

    def test_cleanup(self):
        spec = dict(name="Spec", scope="database", database="Sales", guid="guid", enabled=True,
                    target="Trail", individual=False, actions=["DATABASE_OBJECT_CHANGE_GROUP"])
        self.data["items"] = [self.item, spec]
        self.assertFalse(state.absent("Trail", allow_drop=True)["result"])
        args = dict(scope="database", database="Sales")
        self.assertFalse(state.absent("Spec", allow_drop=1, **args)["result"])
        self.write.assert_not_called()
        self.opts["test"] = False
        final = dict(self.data, items=[self.item])
        self.read.side_effect = [self.data, final, final]
        self.assertTrue(state.absent("Spec", allow_drop=True, **args)["result"])
        self.assertEqual(state.absent("Spec", **args)["changes"], {})
        self.assertEqual(self.write.call_count, 2)
        self.assertIn("DROP DATABASE AUDIT SPECIFICATION", self.write.call_args.args[1])

    def test_guardrails(self):
        self.opts["test"] = False
        for change in (dict(major=13), dict(engine=4), dict(is_admin=0)):
            self.read.return_value = dict(self.data, **change)
            self.assertFalse(state.managed("Trail", target="C:/Logs")["result"])
        self.read.return_value = self.data
        for path in ("APPLICATION_LOG", "//host/share", "C:/../etc", "C:/a'bad"):
            self.assertFalse(state.managed("Trail", target=path)["result"])
        self.data["items"] = [self.item]
        for action in ("FAILED_LOGIN_GROUP); DROP", "UNKNOWN", "SELECT"):
            self.assertFalse(state.managed("Spec", scope="server", target="Trail",
                                           actions=[action])["result"])
        self.assertFalse(state.absent("Trail")["result"])
        self.write.assert_not_called()

    def test_failed_runtime_is_not_verified(self):
        self.opts["test"] = False
        failed = dict(self.item, runtime="TARGET_CREATION_FAILED")
        self.read.side_effect = [self.data, dict(self.data, items=[failed])]
        result = state.managed("Trail", target="C:/Logs")
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"]["runtime"], "TARGET_CREATION_FAILED")
        self.assertTrue(result["changes"]["enabled"])

    def test_incomplete_dependency_inventory(self):
        self.opts["test"] = False
        self.read.side_effect = RuntimeError("private")
        result = state.absent("Trail", allow_drop=True)
        self.assertFalse(result["result"])
        self.assertNotIn("private", str(result))
        self.write.assert_not_called()

    def test_target_and_preservation(self):
        self.data["items"] = [self.item]
        self.assertFalse(state.managed("Trail", target="D:/Logs")["result"])
        result = state.managed("Trail", target="D:/Logs", allow_change=True)
        self.assertEqual(result["changes"]["planned"], ["disable", "alter", "enable"])
        self.assertEqual(state.absent("Trail", allow_drop=True)["changes"]["planned"],
                         ["disable", "drop"])
        self.assertFalse(state.managed("Trail", target="C:/Logs", enabled=False)["result"])
        self.data["items"].append(dict(name="Another", scope="server", database=None,
                                       guid="guid", enabled=True))
        result = state.managed("Spec", target="Trail", scope="server", actions=["LOGOUT_GROUP"])
        self.assertFalse(result["result"])
        self.write.assert_not_called()
