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

    def test_projection(self):
        self.data["items"] = [self.item]
        item, = api.inventory()["items"]
        self.assertEqual(item["scope"], {"instance_name": "MSSQLSERVER"})
        result = api.manage(**item["id"], **item["scope"], settings=item["settings"], test=True)
        self.assertEqual(result["status"], "noop")
        self.assertEqual(result["changes"], {})
        self.write.assert_not_called()

    def test_omission_preserves_disabled_and_invalid_settings_never_read(self):
        for bad in (None, {"enabled": None}, {"unknown": True}, {"actions": None}, {"target": None}):
            self.assertEqual(api.manage("Trail", settings=bad, test=True)["status"], "failed")
        self.read.assert_not_called()
        self.data["items"] = [dict(self.item, enabled=False, runtime=None)]
        result = api.manage("Trail", settings={"target": "C:/Logs"}, test=True)
        self.assertEqual(result["status"], "noop")
        self.write.assert_not_called()

    def test_present_shape(self):
        spec = dict(name="Spec", scope="server", database=None, actions=["FAILED_LOGIN_GROUP"],
                    enabled=True, target="Trail", guid="guid", individual=False)
        self.data["items"] = [self.item, spec]
        for args in (dict(actions=[]), dict(target=7), dict(actions=["INVALID"])):
            self.assertFalse(state.present("Spec", scope="server", settings=args)["result"])
        self.assertFalse(state.present("Trail", settings=dict(target="relative"))["result"])
        self.assertTrue(state.present("Spec", scope="server")["result"])
        self.write.assert_not_called()

    def test_progress(self):
        self.data["items"] = [self.item]
        result = api.manage("Trail", settings=dict(target="D:/New"), allow_change=True, test=True)
        self.assertEqual(result["progress"]["planned"], ["disable", "alter", "enable"])
        self.assertEqual(result["progress"]["attempted"], [])
        self.assertEqual(result["progress"]["delta"]["target"]["old"], self.item["target"])

    def test_preview_and_apply(self):
        self.assertIsNone(state.present("Trail", settings=dict(target="C:/Logs"))["result"])
        self.write.assert_not_called()
        self.opts["test"] = False
        final = dict(self.data, items=[self.item])
        disabled = dict(self.item, enabled=False, runtime=None)
        self.read.side_effect = [self.data, dict(self.data, items=[disabled]), final, final]
        applied = state.managed("Trail", settings=dict(target="C:/Logs"))
        self.assertTrue(applied["result"], applied)
        self.assertTrue(applied["changes"]["enabled"]["new"])
        self.assertEqual(state.managed("Trail", settings=dict(target="c:/logs/"))["changes"], {})
        self.assertEqual(self.write.call_count, 2)
        self.assertIn("CREATE SERVER AUDIT [Trail]", self.write.call_args_list[0].args[1])
        self.assertIn("STATE = ON", self.write.call_args_list[1].args[1])

    def test_scoped_specifications(self):
        for scope, db, action in [("server", None, "FAILED_LOGIN_GROUP"),
                                  ("database", "Sales", "DATABASE_OBJECT_CHANGE_GROUP")]:
            args = dict(scope=scope, database=db, settings=dict(target="Trail", actions=[action.lower(), action]))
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
            created = dict(self.data, items=[self.item, dict(spec, enabled=False)])
            self.read.side_effect = [self.data, self.data, created, final, final]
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
        args = dict(scope="server", settings=dict(target="Trail", actions=["SUCCESSFUL_LOGIN_GROUP"]))
        self.assertFalse(state.managed("Spec", **args)["result"])
        self.assertEqual(state.present("Spec", **args)["changes"], {})
        result = state.managed("Spec", allow_change=True, **args)
        self.assertEqual(result["progress"]["planned"], ["disable", "actions", "enable"])
        self.write.assert_not_called()
        self.opts["test"] = False
        self.write.side_effect = [None, RuntimeError("private")]
        disabled = dict(self.data, items=[self.item, dict(spec, enabled=False)])
        self.read.side_effect = [self.data, self.data, disabled, disabled]
        result = state.managed("Spec", allow_change=True, **args)
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {"enabled": {"old": True, "new": False}})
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
        disabled = dict(self.data, items=[self.item, dict(spec, enabled=False)])
        self.read.side_effect = [self.data, self.data, disabled, final, final]
        self.assertTrue(state.absent("Spec", allow_drop=True, **args)["result"])
        self.assertEqual(state.absent("Spec", **args)["changes"], {})
        self.assertEqual(self.write.call_count, 2)
        self.assertIn("DROP DATABASE AUDIT SPECIFICATION", self.write.call_args.args[1])

    def test_guardrails(self):
        self.opts["test"] = False
        for change in (dict(major=13), dict(engine=4), dict(is_admin=0)):
            self.read.return_value = dict(self.data, **change)
            self.assertFalse(state.managed("Trail", settings=dict(target="C:/Logs"))["result"])
        self.read.return_value = self.data
        for path in ("APPLICATION_LOG", "//host/share", "C:/../etc", "C:/a'bad"):
            self.assertFalse(state.managed("Trail", settings=dict(target=path))["result"])
        self.data["items"] = [self.item]
        for action in ("FAILED_LOGIN_GROUP); DROP", "UNKNOWN", "SELECT"):
            self.assertFalse(state.managed("Spec", scope="server", settings=dict(target="Trail", actions=[action]))["result"])
        self.assertFalse(state.absent("Trail")["result"])
        self.write.assert_not_called()

    def test_failed_runtime_is_not_verified(self):
        self.opts["test"] = False
        failed = dict(self.item, runtime="TARGET_CREATION_FAILED")
        created = dict(self.data, items=[dict(self.item, enabled=False, runtime=None)])
        self.read.side_effect = [self.data, created, dict(self.data, items=[failed])]
        result = state.managed("Trail", settings=dict(target="C:/Logs"))
        self.assertFalse(result["result"])
        self.assertEqual(result["runtime"], "TARGET_CREATION_FAILED")
        self.assertTrue(result["enabled"])

    def test_incomplete_dependency_inventory(self):
        self.opts["test"] = False
        self.read.side_effect = RuntimeError("private")
        result = state.absent("Trail", allow_drop=True)
        self.assertFalse(result["result"])
        self.assertNotIn("private", str(result))
        self.write.assert_not_called()

    def test_target_and_preservation(self):
        self.data["items"] = [self.item]
        self.assertFalse(state.managed("Trail", settings=dict(target="D:/Logs"))["result"])
        result = state.managed("Trail", settings=dict(target="D:/Logs"), allow_change=True)
        self.assertEqual(result["progress"]["planned"], ["disable", "alter", "enable"])
        self.assertEqual(state.absent("Trail", allow_drop=True)["progress"]["planned"],
                         ["disable", "drop"])
        self.assertFalse(state.managed("Trail", settings=dict(target="C:/Logs", enabled=False))["result"])
        self.data["items"].append(dict(name="Another", scope="server", database=None,
                                       guid="guid", enabled=True))
        result = state.managed("Spec", settings=dict(target="Trail", actions=["LOGOUT_GROUP"]), scope="server")
        self.assertFalse(result["result"])
        self.write.assert_not_called()

    def test_drop_stops_if_disabled_audit_was_replaced(self):
        self.opts["test"] = False
        self.data["items"] = [self.item]
        replaced = dict(self.item, enabled=False, runtime=None, guid="other")
        self.read.side_effect = [self.data, self.data, dict(self.data, items=[replaced]),
                                 dict(self.data, items=[])]
        result = state.absent("Trail", allow_drop=True)
        self.assertEqual([call.args[1] for call in self.write.call_args_list],
                         ["ALTER SERVER AUDIT [Trail] WITH (STATE = OFF)"])
        self.assertIs(result["result"], False)
        self.assertEqual(result["progress"]["completed"], ["disable"])

    def test_intermediate_read_failure_or_ignored_disable_stops_before_alter(self):
        self.opts["test"] = False
        self.data["items"] = [self.item]
        for observation in (self.data, RuntimeError("private")):
            self.write.reset_mock()
            self.read.side_effect = [self.data, self.data, observation]
            result = state.managed("Trail", settings=dict(target="D:/Logs"), allow_change=True)
            self.assertIs(result["result"], False)
            self.assertNotIn("private", str(result))
            self.assertEqual(result["progress"]["completed"], ["disable"])
            self.write.assert_called_once()

    def test_activation_cannot_verify_a_replacement(self):
        self.opts["test"] = False
        disabled = dict(self.item, enabled=False, runtime=None)
        for drift in (dict(guid="other"), dict(audit_id=19)):
            self.write.reset_mock()
            initial = dict(self.data, items=[dict(disabled, audit_id=17)])
            self.read.side_effect = [initial, initial,
                                     dict(self.data, items=[{**self.item, "audit_id": 17, **drift}])]
            result = state.managed("Trail", settings=dict(target="C:/Logs", enabled=True))
            self.assertIs(result["result"], False)
            self.write.assert_called_once()

    def test_retarget_and_edit_must_keep_specification_identity(self):
        self.opts["test"] = False
        before = dict(scope="server", database=None, name="Spec", enabled=True, spec_id=11,
                      guid="old", target="Old", actions=["LOGOUT_GROUP"], individual=False)
        off = dict(before, enabled=False)
        bound = dict(off, guid="guid", target="Trail")
        edited = dict(bound, actions=["FAILED_LOGIN_GROUP"])
        old = dict(self.item, name="Old", guid="old")
        for spec_id in (11, 12):
            self.write.reset_mock()
            sequence = [before, before, off, dict(bound, spec_id=spec_id), edited,
                        dict(edited, enabled=True)]
            self.read.side_effect = [dict(self.data, items=[old, self.item, spec])
                                     for spec in sequence]
            result = state.managed("Spec", settings=dict(target="Trail", actions=edited["actions"]), scope="server", allow_change=True)
            self.assertIs(result["result"], spec_id == 11, result)
            expected = ["disable", "retarget", "actions", "enable"]
            self.assertEqual(result["progress"]["completed"],
                             expected if spec_id == 11 else expected[:2])
            self.assertEqual(self.write.call_count, 4 if spec_id == 11 else 2)

    def test_close_failure_after_drop_preserves_progress(self):
        self.opts["test"] = False
        self.data["items"] = [dict(self.item, enabled=False, runtime=None)]
        self.read.side_effect = [self.data, self.data, dict(self.data, items=[])]
        api.connect.return_value.close.side_effect = RuntimeError("private")
        result = state.absent("Trail", allow_drop=True)
        self.assertIs(result["result"], False)
        self.assertNotIn("private", str(result))
        self.write.assert_called_once()
        self.assertEqual(result["progress"]["completed"], ["drop"])
        self.assertIsNone(result["changes"]["enabled"]["new"])

    def test_existing_audit_changed_before_first_write(self):
        self.opts["test"] = False
        self.data["items"] = [dict(self.item, enabled=False, runtime=None)]
        other = dict(self.data["items"][0], guid="other")
        self.read.side_effect = [self.data, dict(self.data, items=[other])]
        result = state.absent("Trail", allow_drop=True)
        self.assertIs(result["result"], False)
        self.write.assert_not_called()


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.enterContext(patch.object(api, "connect"))
        self.write = self.enterContext(patch.object(audit, "execute"))
        self.enterContext(patch.object(audit.os.path, "isdir", return_value=True))
        self.enterContext(patch.object(audit, "execute_query", side_effect=self.query))
        self.item = dict(name="Trail", audit_id=17, target="C:/Logs",
                         guid="dae45032-9914-43aa-839f-f4a6d051baff",
                         enabled=False, runtime=None, destination="FILE")
        self.policy = dict(queue_delay=2000, predicate="private")

    def query(self, conn, sql):
        if "SERVERPROPERTY" in sql:
            rows = [dict(major=15, engine=2, edition="Standard", is_admin=1)]
        elif "sys.databases" in sql:
            rows = [dict(name="Sales", state_desc="ONLINE")]
        elif "sys.server_audits" in sql:
            row = self.item.copy()
            row.update({key: value for key, value in self.policy.items() if f"a.{key}" in sql})
            rows = [row]
        else:
            rows = []
        return dict(columns=list(rows[0]) if rows else ["name"], rows=rows)

    def test_move_checks_unmanaged_options_without_exposing_predicate(self):
        def move(conn, sql):
            self.item.update(target="D:/Logs")
            self.policy.update(drift)

        self.write.side_effect = move
        for drift in ({}, dict(queue_delay=3000), dict(predicate=None)):
            self.write.reset_mock()
            self.item.update(target="C:/Logs")
            self.policy.update(queue_delay=2000, predicate="private")
            inventory = api.inventory()
            self.assertIs(inventory["result"], True)
            self.assertNotIn("private", str(inventory))
            result = api.manage("Trail", settings=dict(target="D:/Logs", enabled=False),
                                confirm=True, allow_change=True)
            self.write.assert_called_once()
            self.assertNotIn("private", str(result))
            self.assertIs(result["result"], not drift, drift)

    def test_missing_dependency_result_set_is_not_an_empty_result(self):
        def incomplete(conn, sql):
            if "database_audit_specifications" in sql:
                return dict(columns=[], rows=[])
            return self.query(conn, sql)

        with patch.object(audit, "execute_query", side_effect=incomplete):
            result = api.manage("Trail", ensure="absent", confirm=True, allow_drop=True)
            self.write.assert_not_called()
            self.assertIs(result["result"], False)
            self.assertIs(api.inventory()["result"], False)

    def test_explicit_individual_spec_drop_verifies_disable(self):
        def query(conn, sql):
            if "database_audit_specifications" not in sql:
                return self.query(conn, sql)
            row = dict(name="Spec", spec_id=11, guid=self.item["guid"],
                       enabled=not self.write.call_count,
                       action_name="SELECT", is_group=False, major_id=1, minor_id=0,
                       class_desc="OBJECT_OR_COLUMN", audited_principal_id=2)
            return dict(columns=list(row), rows=[row] if self.write.call_count < 2 else [])

        with patch.object(audit, "execute_query", side_effect=query):
            result = api.manage("Spec", scope="database", database="Sales", ensure="absent",
                                confirm=True, allow_drop=True)
            self.assertIs(result["result"], True, result)
            self.assertEqual(result["progress"]["completed"], ["disable", "drop"])
            self.assertEqual(self.write.call_count, 2)

    def test_incomplete_identity_or_state_cannot_authorize_drop(self):
        for field in ("guid", "audit_id", "enabled"):
            with self.subTest(field=field), patch.dict(self.item, {field: None}):
                self.write.reset_mock()
                result = api.manage("Trail", ensure="absent", confirm=True, allow_drop=True)
                self.assertIs(result["result"], False)
                self.write.assert_not_called()
