"""Incremental SQL Audit group changes with a recording DDL executor."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_audit_mod as api
from saltext.mssql.states import win_mssql_audit_mod as state
from saltext.mssql.utils import _audit as audit


class AuditGroupTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.enterContext(patch.object(api, "connect"))
        self.enterContext(patch.object(state, "__salt__", {"win_mssql_audit.manage": api.manage},
                                       create=True))
        self.opts = {"test": False}
        self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
        self.read = self.enterContext(patch.object(audit, "snapshot"))
        self.write = self.enterContext(patch.object(audit, "execute"))
        self.parent = dict(scope="audit", name="Trail", database=None, guid="id",
                           destination="FILE", enabled=False, runtime=None)
        self.spec = dict(scope="server", database=None, name="Spec", guid="id", target="Trail",
                         enabled=False, individual=False, actions=["FAILED_LOGIN_GROUP"])
        self.args = dict(scope="server", settings=dict(target="Trail", enabled=False), add_groups=["LOGOUT_GROUP"])
        self.read.return_value = self.catalog()

    def catalog(self, **kw):
        return dict(items=[self.parent, dict(self.spec, **kw)], databases=["Sales"],
                    is_admin=1, major=15, engine=2, edition="Standard")

    def test_incremental_add(self):
        self.opts["test"] = True
        self.args["add_groups"] += ["logout_group", "FAILED_LOGIN_GROUP"]
        result = state.managed("Spec", **self.args)
        self.assertIsNone(result["result"], result)
        self.assertEqual(result["progress"]["planned"], ["actions"])
        self.assertEqual(result["group_edits"], {"add_groups": ["LOGOUT_GROUP"],
                                              "remove_groups": []})
        self.write.assert_not_called()
        self.opts["test"] = False
        final = self.catalog(actions=["FAILED_LOGIN_GROUP", "LOGOUT_GROUP"])
        self.read.side_effect = [self.catalog(), self.catalog(), final, final]
        applied = state.managed("Spec", **self.args)
        self.assertTrue(applied["result"], applied)
        self.assertEqual(applied["group_edits"]["add_groups"], ["LOGOUT_GROUP"])
        self.assertIs(applied["enabled"], False)
        repeat = state.managed("Spec", **self.args)
        self.assertTrue(repeat["result"], repeat)
        self.assertEqual(repeat["changes"], {})
        self.write.assert_called_once()
        self.assertEqual(self.write.call_args.args[1],
                         "ALTER SERVER AUDIT SPECIFICATION [Spec] ADD (LOGOUT_GROUP)")

    def test_database_group_swap(self):
        keep = "DATABASE_ROLE_MEMBER_CHANGE_GROUP"
        old, new = "SCHEMA_OBJECT_CHANGE_GROUP", "DATABASE_OBJECT_ACCESS_GROUP"
        self.spec.update(scope="database", database="Sales", actions=[old, keep])
        args = dict(self.args, scope="database", database="Sales", add_groups=[new],
                    remove_groups=[old.lower(), old])
        self.read.return_value = self.catalog()
        for consent in (False, 1, "True", None):
            refused = state.managed("Spec", allow_change=True, allow_remove=consent, **args)
            self.assertIs(refused["result"], False, refused)
            self.assertIn("allow_remove=True", refused["comment"])
        self.write.assert_not_called()
        final = self.catalog(actions=[keep, new])
        self.read.side_effect = [self.catalog(), self.catalog(), final, final]
        applied = state.managed("Spec", allow_remove=True, **args)
        self.assertTrue(applied["result"], applied)
        self.assertEqual(applied["group_edits"]["remove_groups"], [old])
        repeat = state.managed("Spec", allow_remove=True, **args)
        self.assertTrue(repeat["result"], repeat)
        self.assertEqual(repeat["changes"], {})
        self.write.assert_called_once()
        self.assertEqual(self.write.call_args.args[1],
                         "EXEC [Sales].sys.sp_executesql N'ALTER DATABASE AUDIT SPECIFICATION "
                         f"[Spec] ADD ({new}), DROP ({old})'")

    def test_refusals_do_not_edit(self):
        for extra in (dict(enabled=True), dict(target="Else"), dict(actions=["LOGOUT_GROUP"]),
                      dict(add_groups="LOGOUT_GROUP"), dict(add_groups=[None]), dict(add_groups=[]),
                      dict(add_groups=["UNKNOWN"]), dict(add_groups=["LOGOUT_GROUP); --"]),
                      dict(remove_groups=["logout_group"], allow_remove=True),
                      dict(remove_groups=["FAILED_LOGIN_GROUP"], add_groups=None, allow_remove=True),
                      dict(remove_groups=["FAILED_LOGIN_GROUP"]), dict(allow_remove=True)):
            args = dict(self.args, settings=self.args["settings"].copy())
            for key, value in extra.items():
                (args["settings"] if key in ("target", "actions", "enabled") else args)[key] = value
            with self.subTest(extra=extra):
                result = state.managed("Spec", allow_change=True, **args)
                self.assertIs(result["result"], False, result)
        for overrides in (dict(enabled=True), dict(enabled=None), dict(guid="else"),
                          dict(individual=True), dict(name="Other")):
            self.read.return_value = self.catalog(**overrides)
            result = state.managed("Spec", allow_change=True, **self.args)
            self.assertIs(result["result"], False, result)
        self.write.assert_not_called()

    def test_verify_entire_group_set_and_binding_without_replay(self):
        expected = ["FAILED_LOGIN_GROUP", "LOGOUT_GROUP"]
        for final in (self.catalog(), self.catalog(actions=["LOGOUT_GROUP"]),
                      self.catalog(actions=expected + ["AUDIT_CHANGE_GROUP"]),
                      self.catalog(actions=expected, enabled=True),
                      self.catalog(actions=expected, guid="other"),
                      self.catalog(actions=expected, individual=True), RuntimeError("private")):
            self.read.side_effect = [self.catalog(), self.catalog(), final]
            self.write.reset_mock()
            result = state.managed("Spec", **self.args)
            self.assertIs(result["result"], False, result)
            self.assertIn("verification", result["comment"])
            self.assertNotIn("private", str(result))
            self.write.assert_called_once()
        self.write.reset_mock()
        self.write.side_effect = RuntimeError("private")
        self.read.side_effect = [self.catalog(), self.catalog(), self.catalog(actions=expected)]
        result = state.managed("Spec", **self.args)
        self.assertIs(result["result"], False, result)
        self.assertNotIn("private", str(result))
        self.write.assert_called_once()

    def test_execution_removal_only(self):
        self.spec["actions"].append("LOGOUT_GROUP")
        args = dict(self.args, add_groups=None, remove_groups=["LOGOUT_GROUP"])
        for extra in (dict(confirm=True), dict(test=True), dict(confirm=1, allow_remove=True),
                      dict(confirm=True, allow_remove=True, ensure="absent", allow_drop=True)):
            self.assertIs(api.manage("Spec", **args, **extra)["result"], False)
        preview = api.manage("Spec", test=True, allow_remove=True, **args)
        self.assertTrue(preview["result"], preview)
        self.assertEqual(preview["status"], "planned")
        self.assertEqual(preview["plan"]["actions"]["new"], ["FAILED_LOGIN_GROUP"])
        self.assertEqual(preview["group_edits"]["remove_groups"], ["LOGOUT_GROUP"])
        self.write.assert_not_called()
        final = self.catalog(actions=["FAILED_LOGIN_GROUP"])
        self.read.side_effect = [self.catalog(), self.catalog(), final, final]
        applied = api.manage("Spec", confirm=True, allow_remove=True, **args)
        self.assertTrue(applied["result"], applied)
        repeat = api.manage("Spec", test=True, allow_remove=True, **args)
        self.assertIs(repeat["result"], True)
        self.assertEqual(repeat["changes"], {})
        self.write.assert_called_once()
        self.assertEqual(self.write.call_args.args[1],
                         "ALTER SERVER AUDIT SPECIFICATION [Spec] DROP (LOGOUT_GROUP)")
