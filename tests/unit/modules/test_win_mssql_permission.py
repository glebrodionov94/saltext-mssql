"""Direct permission planning through the public execution and state interfaces."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_permission_mod as module
from saltext.mssql.states import win_mssql_database_object_permission_mod as objects
from saltext.mssql.states import win_mssql_database_permission_mod as database
from saltext.mssql.states import win_mssql_endpoint_permission_mod as endpoint
from saltext.mssql.states import win_mssql_permission_mod as server
from saltext.mssql.utils import _permissions as perms


def _entry(name, state="G", column=0, grantor=1):
    return {
        "permission_name": name,
        "state": state,
        "minor_id": column,
        "grantor_principal_id": grantor,
    }


class PermissionTests(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(module, "connect"))
        self.enterContext(patch.object(module, "__pillar__", {}, create=True))
        self.conn = self.connect.return_value
        self.cursor = self.conn.cursor.return_value
        self.cursor.nextset.return_value = False
        self.enterContext(patch.object(perms, "execute_query", self.query))
        self.opts = {"test": False}
        functions = {"win_mssql_permission.manage": module.manage}
        for state in (server, database, objects, endpoint):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))
        self.engine = {"major": 16, "engine": 3}
        self.visible = 1
        self.allowed = 1
        self.delegated = []
        self.principals = [{"principal_id": 45}]
        self.overrides = {}
        self.object_type = "U"
        self.snapshots = []
        self.reads = []

    def query(self, conn, sql, params=()):
        self.assertIs(conn, self.conn)
        self.assertEqual(sql.count("?"), len(params))
        self.reads.append((sql, params))
        if "SERVERPROPERTY" in sql:
            rows = [self.engine]
        elif "AS visible" in sql:
            rows = [{"visible": self.visible}]
        elif "AS allowed" in sql:
            rows = [{"allowed": self.allowed}]
        elif "SELECT principal_id" in sql:
            rows = [{"name": params[0], "type": "S", "sid": "aabb",
                     "create_date": "2025-01-01T00:00:00", **row} for row in self.principals]
            if "sys.database_principals" in sql:
                for row in rows:
                    row.update(database_name="ERP", database_id=5)
        elif "FROM sys.objects" in sql:
            rows = [{"object_id": 82, "type": self.object_type, "name": params[1],
                     "schema_name": params[0], "schema_id": 6}]
        elif "FROM sys.schemas" in sql:
            rows = [{"schema_id": 6, "name": params[0]}]
        elif "FROM sys.endpoints" in sql:
            rows = [{"endpoint_id": 7, "name": params[0]}]
        elif "fn_builtin_permissions" in sql:
            names = {
                "SERVER": ["VIEW SERVER STATE", "ALTER ANY AVAILABILITY GROUP", "CONNECT SQL"],
                "DATABASE": ["SELECT", "UPDATE", "CONNECT", "CREATE TABLE", "DELETE"],
                "SCHEMA": ["SELECT", "EXECUTE"],
                "OBJECT": ["SELECT", "INSERT", "DELETE", "UPDATE", "EXECUTE", "RECEIVE"],
                "ENDPOINT": ["CONNECT", "ALTER"],
            }
            rows = [{"permission_name": key} for key in names[params[0]]]
        elif "AND state = 'W'" in sql:
            rows = [{"permission_name": name} for name in self.delegated]
        elif "grantee_principal_id = ?" in sql:
            rows = [
                {**row, "class": params[0], "major_id": params[1], "grantee_principal_id": params[2]}
                for row in self.snapshots.pop(0)
            ]
        else:
            self.fail(f"Unexpected query: {sql}")
        for pattern, override in self.overrides.items():
            if pattern in sql:
                for row in rows:
                    row.update(override)
        return {"rows": rows}

    def statements(self):
        return [call.args[0] for call in self.cursor.execute.call_args_list]

    def test_permission_identity_pin(self):
        for change in ({"sid": "ccdd"}, {"type": "U"}, {"create_date": "2025-02-01"}):
            self.overrides.clear()
            self.snapshots = [[], [_entry("SELECT")]]
            with patch.object(perms, "check_authority") as authority:
                authority.side_effect = lambda *_: self.overrides.update({"database_principals": change})
                result = database.managed("app", "ERP", {"grant": ["SELECT"]})
            self.assertIs(result["result"], False)
            self.cursor.execute.assert_not_called()
            self.conn.commit.assert_not_called()

    def test_permission_invalid_test(self):
        for flag in (0, 1, None, "false"):
            self.opts["test"] = flag
            self.assertIs(server.managed("R", {"grant": ["ConnectSQL"]})["result"], False)
            self.connect.assert_not_called()

    def test_permission_empty_group(self):
        for scope, args in (("server", {}), ("database", {"database": "ERP"}),
                            ("schema", {"database": "ERP", "schema_name": "dbo"}),
                            ("object", {"database": "ERP", "schema_name": "dbo", "object_name": "T"}),
                            ("endpoint", {"endpoint": "E"})):
            for field in ("settings", "exclude"):
                result = module.manage("R", scope, test=True, **args,
                                       **{field: {"grant": ["SELECT"], "deny": []}})
                self.assertIn("empty", result["error"]["message"])
        self.connect.assert_not_called()

    def test_strict_settings_and_preview(self):
        for malformed in (None, {"Grant": ["SELECT"]}, {"unknown": ["SELECT"]}, {"grant": None}):
            reply = module.manage("R", "database", database="ERP", settings=malformed, test=True)
            self.assertEqual(reply["status"], "failed")
            self.assertEqual(reply["error"]["stage"], "validate")
        self.connect.assert_not_called()
        self.snapshots = [[]]
        reply = module.manage("R", "database", database="ERP", settings={"grant": ["SELECT"]}, test=True)
        self.assertIs(reply["result"], True)
        self.assertEqual(reply["plan"], {"SELECT": {"old": None, "new": "grant"}})
        self.assertEqual(reply["changes"], {})
        self.cursor.execute.assert_not_called()

    def test_settings_projection(self):
        self.snapshots = [[_entry("CONNECT"), _entry("ALTER", "D")]] * 2 + [[]]
        row = module.info("R", "endpoint", endpoint="E", include_settings=True)["item"]
        self.assertEqual(row["settings"], {"grant": ["CONNECT"]})
        self.assertEqual(row["state"]["unmanaged"], {"ALTER": "deny"})
        self.assertEqual(row["id"]["endpoint"], "E")
        repeat = module.manage(test=True, **row["id"], **row["scope"], settings=row["settings"])
        self.assertEqual(repeat["status"], "noop")
        self.assertEqual(repeat["changes"], {})
        self.assertIsNone(module.info("R", "server", include_settings=True)["item"]["settings"])
        self.cursor.execute.assert_not_called()

    def test_settings_selectors_round_trip(self):
        for scope, args, permission in (
            ("server", {}, "CONNECT SQL"),
            ("database", {"database": "ERP"}, "SELECT"),
            ("schema", {"database": "ERP", "schema_name": "dbo"}, "SELECT"),
            ("object", {"database": "ERP", "schema_name": "dbo", "object_name": "T"}, "SELECT"),
        ):
            self.snapshots = [[_entry(permission, "W")]] * 2
            row = module.info("R", scope, instance_name="LAB", include_settings=True, **args)["item"]
            self.assertEqual(row["scope"]["instance_name"], "LAB")
            if scope == "object":
                self.assertEqual(row["id"]["object_type"], "Table")
            self.assertEqual(row["settings"], {"grant_with_grant": [permission]})
            result = module.manage(test=True, **row["id"], **row["scope"], settings=row["settings"])
            self.assertEqual(result["status"], "noop")
        self.cursor.execute.assert_not_called()

    def test_cleanup_after_commit_preserves_confirmed_changes(self):
        self.snapshots = [[], [_entry("SELECT")]]
        self.conn.close.side_effect = RuntimeError("credential-sentinel")
        result = database.managed("R", "ERP", settings={"grant": ["SELECT"]})
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {"SELECT": {"old": None, "new": "grant"}})
        self.assertNotIn("credential-sentinel", str(result))
        self.conn.commit.assert_called_once()
        self.cursor.execute.assert_called_once()

    def test_commit_uncertain(self):
        self.snapshots = [[], [_entry("SELECT")]]
        self.conn.commit.side_effect = RuntimeError("credential-sentinel")
        result = module.manage("R", "database", database="ERP", settings={"grant": ["SELECT"]},
                               confirm=True)
        self.assertIs(result["result"], False)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["error"]["stage"], "commit")
        self.assertEqual(result["changes"], {})
        self.assertNotIn("plan", result)
        self.assertNotIn("credential-sentinel", str(result))
        self.cursor.execute.assert_called_once()

    def test_virtual(self):
        with patch.object(module, "is_windows", return_value=False):
            self.assertFalse(module.__virtual__()[0])
        for state in (server, database, objects, endpoint):
            self.assertEqual(state.__virtual__(), state.__virtualname__)

    def test_require_confirmation(self):
        for kwargs in ({}, {"confirm": 1}, {"test": "True", "confirm": True}):
            self.assertFalse(module.manage("A", "server", {"grant": ["ConnectSQL"]}, **kwargs)["result"])
        self.connect.assert_not_called()

    def test_invalid_targets_never_connect(self):
        for scope, args in (
            ("schema", {"database": "ERP"}),
            ("database", {}),
            ("server", {"database": "ERP"}),
            ("object", {"database": "ERP", "schema_name": "dbo"}),
            ("endpoint", {"endpoint": "x\x00y"}),
            ("endpoint", {"endpoint": "😀" * 65}),
            ("unsupported", {}),
        ):
            with self.subTest(scope=scope):
                self.assertFalse(module.info("P", scope, **args)["result"])
        self.assertFalse(module.info(" ", "server")["result"])
        self.connect.assert_not_called()

    def test_server_state_preview_uses_catalog_spelling(self):
        self.opts["test"] = True
        self.snapshots = [[_entry("CONNECT SQL")]]
        result = server.managed("OPS", {"grant": ["ViewServerState", "AlterAnyAvailabilityGroup"]})
        self.assertIsNone(result["result"], result)
        self.assertEqual(set(result["changes"]), {"VIEW SERVER STATE", "ALTER ANY AVAILABILITY GROUP"})
        self.assertIn(("VIEW ANY SECURITY DEFINITION",), [args for _, args in self.reads])
        self.assertIn((100, 0, 45), [args for _, args in self.reads])
        self.cursor.execute.assert_not_called()
        self.conn.commit.assert_not_called()

    def test_direct_snapshot_does_not_count_columns(self):
        self.snapshots = [[_entry("INSERT", "W"), _entry("SELECT", "R", column=5)]]
        info = module.info("U", "object", database="ERP", schema_name="dbo", object_name="T")
        self.assertEqual(info["item"]["state"]["permissions"], {"INSERT": "grant_with_grant"})
        self.assertEqual(info["item"]["state"]["column_exceptions"], ["SELECT"])
        self.assertIn((1, 82, 45), [args for _, args in self.reads])

    def test_visibility_2019_and_missing_permission(self):
        self.visible = None
        self.engine["major"] = 15
        result = database.managed("U", "ERP", {"grant": ["Select"]})
        self.assertIs(result["result"], False)
        self.assertIn("VIEW DEFINITION", result["comment"])
        self.assertIn(("VIEW DEFINITION", "ERP"), [args for _, args in self.reads])
        self.cursor.execute.assert_not_called()

    def test_null_principal_never_sends_grant(self):
        self.principals = [{"principal_id": None}]
        self.snapshots = [[], []]
        result = database.managed("app", "ERP", {"grant": ["SELECT"]})
        self.assertEqual(self.statements(), [])
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_incomplete_or_inexact_identity_stops_states_before_snapshot(self):
        grant = {"grant": ["SELECT"]}
        for state, args, catalog, fields in (
            (server.managed, ("app", {"deny": ["ConnectSQL"]}),
             "server_principals", ("principal_id", "name")),
            (database.managed, ("app", "ERP", grant), "database_principals",
             ("principal_id", "name", "database_id", "database_name")),
            (objects.managed, ("app", "ERP", "dbo", "Schema", grant),
             "FROM sys.schemas", ("schema_id", "name")),
            (objects.managed, ("app", "ERP", "dbo", "Table", grant, "Orders"),
             "FROM sys.objects", ("schema_id", "schema_name", "object_id", "name", "type")),
            (endpoint.present, ("Mirror", "app"), "sys.endpoints", ("endpoint_id", "name")),
            (endpoint.absent, ("Mirror", "app", "MSSQLSERVER", True), "sys.endpoints", ("endpoint_id", "name")),
        ):
            for field in fields:
                invalid = (None, True, 0, -1, 1.0, "1", 2**31) if field.endswith("_id") else (
                    None, "APP", "other", "app ",
                )
                for value in invalid:
                    for preview in (True, False):
                        with self.subTest(catalog=catalog, field=field, value=value, test=preview):
                            self.opts["test"] = preview
                            self.overrides = {catalog: {field: value}}
                            self.snapshots = [[_entry("CONNECT")], []]
                            self.reads.clear()
                            result = state(*args)
                            self.assertIs(result["result"], False, result)
                            self.assertEqual(result["changes"], {})
                            self.assertFalse(any("grantee_principal_id" in q for q, _ in self.reads))
        self.cursor.execute.assert_not_called()
        self.conn.commit.assert_not_called()

    def test_info_requires_exact_principal_and_allows_database_public_zero(self):
        self.principals = [{"principal_id": 0, "type": "R", "sid": None}]
        self.snapshots = [[]]
        self.assertTrue(module.info("public", "database", database="ERP")["result"])
        self.assertIn((0, 0, 0), [args for _, args in self.reads])
        self.principals = [{"principal_id": 45}]
        self.overrides = {"server_principals": {"name": "APP"}}
        self.snapshots = [[]]
        self.assertIs(module.info("app", "server")["result"], False)
        self.assertEqual(self.snapshots, [[]])

    def test_identity_drift_after_authority_stops_first_statement(self):
        self.snapshots = [[], [_entry("SELECT")]]
        with patch.object(perms, "check_authority") as authority:
            authority.side_effect = lambda *_: self.overrides.update(
                {"database_principals": {"database_id": 9}}
            )
            result = database.managed("app", "ERP", {"grant": ["SELECT"]})
        self.assertEqual(self.statements(), [])
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_schema_replacement_stops_second_statement(self):
        self.snapshots = [[], [_entry("SELECT"), _entry("UPDATE")]]
        self.cursor.execute.side_effect = lambda _: self.overrides.update(
            {"FROM sys.objects": {"schema_id": 99}}
        )
        result = objects.managed(
            "app", "ERP", "dbo", "Table", {"grant": ["SELECT", "UPDATE"]}, "T"
        )
        self.assertEqual(self.statements(), ["GRANT SELECT ON OBJECT::[dbo].[T] TO [app]"])
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_incomplete_identity_on_readback_rolls_back(self):
        self.snapshots = [[], [_entry("SELECT")]]
        self.cursor.execute.side_effect = lambda _: self.overrides.update(
            {"database_principals": {"principal_id": None}}
        )
        result = database.managed("app", "ERP", {"grant": ["SELECT"]})
        self.assertEqual(self.statements(), ["GRANT SELECT TO [app]"])
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_incomplete_or_cross_scope_permission_row_blocks_revoke(self):
        for field, value in (
            ("class", 100), ("class", False), ("major_id", 7), ("major_id", 0.0),
            ("grantee_principal_id", 46), ("grantee_principal_id", None),
            ("grantor_principal_id", None), ("grantor_principal_id", True),
            ("minor_id", False), ("minor_id", None),
        ):
            with self.subTest(field=field, value=value):
                self.overrides = {"grantee_principal_id = ?": {field: value}}
                self.snapshots = [[_entry("SELECT")], []]
                result = database.managed("app", "ERP", {"revoke": ["SELECT"]}, allow_revoke=True)
                self.assertIs(result["result"], False, result)
                self.assertEqual(result["changes"], {})
        self.cursor.execute.assert_not_called()
        self.conn.commit.assert_not_called()

    def test_incomplete_permission_name_cannot_be_treated_as_missing_grant(self):
        self.snapshots = [[_entry(None)], [_entry("SELECT")]]
        result = database.managed("app", "ERP", {"grant": ["SELECT"]})
        self.assertEqual(self.statements(), [])
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.conn.commit.assert_not_called()

    def test_missing_and_duplicate_principal_ids_do_not_plan_or_apply(self):
        for self.principals in ([{}], [{"principal_id": 45}, {"principal_id": 46}]):
            for preview in (True, False):
                self.opts["test"] = preview
                self.snapshots = [[], [_entry("SELECT")]]
                result = database.managed("app", "ERP", {"grant": ["SELECT"]})
                self.assertIs(result["result"], False)
                self.assertEqual(result["changes"], {})
                self.assertEqual(len(self.snapshots), 2)
        self.cursor.execute.assert_not_called()
        self.conn.commit.assert_not_called()

    def test_missing_principal(self):
        self.principals = []
        result = server.managed("U", {"deny": ["VIEW SERVER STATE"]})
        self.assertIn("does not exist", result["comment"])
        self.cursor.execute.assert_not_called()

    def test_unsupported_engine(self):
        for version, engine in ((10, 3), (16, 5), (None, None)):
            self.engine.update(major=version, engine=engine)
            self.assertIn("2012", module.info("U", "server")["error"])

    def test_database_changes_are_atomic_and_idempotent(self):
        old = [_entry("CONNECT"), _entry("UPDATE")]
        new = [_entry("CONNECT"), _entry("UPDATE", "D"), _entry("SELECT")]
        self.snapshots = [old, new, new]
        args = {"grant": ["Select"], "deny": ["update"]}
        result = database.managed("R", "ERP", args, instance_name="SQL01")
        self.assertIs(result["result"], True, result)
        self.connect.assert_called_once_with("SQL01", {}, 15, "ERP")
        self.assertFalse(self.conn.autocommit)
        self.assertEqual(self.statements(), ["GRANT SELECT TO [R]", "DENY UPDATE TO [R]"])
        self.assertEqual(result["changes"]["UPDATE"], {"old": "grant", "new": "deny"})
        self.assertEqual(database.managed("R", "ERP", args)["changes"], {})
        self.assertEqual(len(self.statements()), 2)
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()
        self.assertIn((0, 0, 45), [args for _, args in self.reads])

    def test_schema_name_quoted_as_one_identifier(self):
        self.snapshots = [[], [_entry("EXECUTE")]]
        result = objects.managed("R]", "ERP", "s.a]", "Schema", {"grant": ["Execute"]})
        self.assertTrue(result["result"], result)
        self.assertEqual(self.statements(), ["GRANT EXECUTE ON SCHEMA::[s.a]]] TO [R]]]"])
        self.assertIn((3, 6, 45), [args for _, args in self.reads])

    def test_object_quotes_names_and_adds_delegation(self):
        self.snapshots = [[], [_entry("SELECT", "W")]]
        result = objects.managed(
            "X]Y", "ERP", "sales", "Table", {"grant_with_grant": ["Select"]}, "order.items]"
        )
        self.assertTrue(result["result"], result)
        self.assertEqual(
            self.statements(),
            ["GRANT SELECT ON OBJECT::[sales].[order.items]]] TO [X]]Y] WITH GRANT OPTION"],
        )
        self.assertIn(("sales", "order.items]"), [args for _, args in self.reads])

    def test_mismatched_type_and_invalid_object_permission(self):
        self.object_type = "P "
        self.snapshots = [[]]
        for kind in ("Table", "StoredProcedure", "Unknown"):
            result = objects.managed("U", "ERP", "dbo", kind, {"grant": ["SELECT"]}, "T")
            self.assertIs(result["result"], False)
        self.cursor.execute.assert_not_called()

    def test_no_permission_tokens_from_user_sql(self):
        for data in (
            {"grant": ["SELECT; DROP TABLE X"]}, {"grant": ["ALL"]},
            {"grant": ["ViewServerState"]}, {"grant": ["SELECT", "Select"]},
            {"grant": ["Select"], "deny": ["SELECT"]}, {"deny": "DELETE"},
            {"grant": []}, {"drop": ["SELECT"]}, "GRANT SELECT",
        ):
            self.snapshots = [[]]
            with self.subTest(data=data):
                result = database.managed("R", "ERP", data)
                self.assertIs(result["result"], False)
        self.cursor.execute.assert_not_called()

    def test_exact_requires_all_groups_and_opt_in(self):
        self.snapshots = [[], [], []]
        full = {"grant": [], "deny": [], "grant_with_grant": []}
        for permissions, flag in (({"grant": []}, True), (full, False), (full, 1)):
            result = database.managed("R", "ERP", permissions, exact=True, allow_revoke=flag)
            self.assertFalse(result["result"])
        self.cursor.execute.assert_not_called()

    def test_exact_removes_unlisted_grants_and_denies(self):
        self.snapshots = [[_entry("UPDATE", "D"), _entry("DELETE"), _entry("CONNECT")],
                          [_entry("CONNECT")]]
        result = database.managed(
            "R", "ERP", {"grant": ["Connect"], "deny": [], "grant_with_grant": []},
            exact=True, allow_revoke=True,
        )
        self.assertTrue(result["result"], result)
        self.assertEqual(self.statements(), ["REVOKE DELETE FROM [R]", "REVOKE UPDATE FROM [R]"])

    def test_exclude_is_state_specific(self):
        before = [_entry("DELETE", "D"), _entry("UPDATE")]
        self.snapshots = [before, before[:1]]
        result = database.managed(
            "R", "ERP", exclude={"grant": ["DELETE", "UPDATE"]}, allow_revoke=True
        )
        self.assertTrue(result["result"], result)
        self.assertEqual(self.statements(), ["REVOKE UPDATE FROM [R]"])

    def test_reject_ambiguous_grantors_or_column_conflict(self):
        for rows in (
            [_entry("SELECT"), _entry("SELECT", grantor=2)],
            [_entry("SELECT", "R", column=1)],
        ):
            self.snapshots = [rows]
            result = database.managed("R", "ERP", {"grant": ["SELECT"]})
            self.assertFalse(result["result"])
        self.cursor.execute.assert_not_called()

    def test_cascade_requires_strict_opt_in(self):
        for flag in (False, 1, "true"):
            self.snapshots = [[_entry("SELECT", "W")]]
            result = database.managed("R", "ERP", {"grant": ["SELECT"]}, allow_cascade=flag)
            self.assertIs(result["result"], False)
        self.cursor.execute.assert_not_called()

    def test_downgrade_preserves_base_grant(self):
        self.snapshots = [[_entry("SELECT", "W")], [_entry("SELECT")]]
        result = database.managed("R", "ERP", {"grant": ["SELECT"]}, allow_cascade=True)
        self.assertTrue(result["result"], result)
        self.assertEqual(self.statements(), ["REVOKE GRANT OPTION FOR SELECT FROM [R] CASCADE"])

    def test_delegation_to_deny(self):
        self.snapshots = [[_entry("VIEW SERVER STATE", "W")], [_entry("VIEW SERVER STATE", "D")]]
        result = server.managed("R", {"deny": ["ViewServerState"]}, allow_cascade=True)
        self.assertTrue(result["result"], result)
        self.assertEqual(
            self.statements(),
            ["REVOKE VIEW SERVER STATE FROM [R] CASCADE", "DENY VIEW SERVER STATE TO [R]"],
        )

    def test_endpoint_connect_lifecycle(self):
        grant = [_entry("CONNECT")]
        self.snapshots = [[], grant, grant, grant, []]
        self.assertTrue(endpoint.present("Mirror", "A")["result"])
        self.assertFalse(endpoint.absent("Mirror", "A")["result"])
        self.assertTrue(endpoint.absent("Mirror", "A", allow_revoke=True)["result"])
        self.assertEqual(
            self.statements(),
            ["GRANT CONNECT ON ENDPOINT::[Mirror] TO [A]",
             "REVOKE CONNECT ON ENDPOINT::[Mirror] FROM [A]"],
        )
        self.assertIn((105, 7, 45), [args for _, args in self.reads])

    def test_endpoint_preserves_deny_and_stronger_grant(self):
        self.snapshots = [[_entry("CONNECT", "D")], [_entry("CONNECT", "W")]]
        self.assertEqual(endpoint.absent("E", "A", allow_revoke=True)["changes"], {})
        self.assertEqual(endpoint.present("E", "A")["changes"], {})
        self.cursor.execute.assert_not_called()

    def test_delegated_grant_only(self):
        self.allowed = 0
        self.delegated = ["SELECT"]
        self.snapshots = [[], [], [_entry("SELECT")]]
        self.assertFalse(database.managed("R", "ERP", {"deny": ["SELECT"]})["result"])
        self.assertTrue(database.managed("R", "ERP", {"grant": ["SELECT"]})["result"])
        self.assertEqual(self.statements(), ["GRANT SELECT TO [R]"])

    def test_failure_after_first_write_rolls_back(self):
        self.snapshots = [[]]
        self.cursor.execute.side_effect = [None, RuntimeError("SQL rejected second statement")]
        result = database.managed("R", "ERP", {"grant": ["SELECT", "UPDATE"]})
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {})
        self.assertEqual(len(self.statements()), 2)
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.conn.close.assert_called_once()

    def test_unrelated_permission_drift_rolls_back(self):
        self.snapshots = [[_entry("CONNECT")], [_entry("SELECT")]]
        result = database.managed("R", "ERP", {"grant": ["SELECT"]})
        self.assertIn("verification", result["comment"])
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_exact_empty_groups_require_explicit_revoke_and_preserve_column_rows(self):
        col = _entry("SELECT", "G", column=5)
        self.snapshots = [[_entry("UPDATE"), col], [col]]
        result = objects.managed(
            "R",
            "ERP",
            "dbo",
            "Table",
            {"grant": [], "deny": [], "grant_with_grant": []},
            "T",
            exact=True,
            allow_revoke=True,
        )
        self.assertIs(result["result"], True, result)
        self.assertEqual(self.statements(), ["REVOKE UPDATE ON OBJECT::[dbo].[T] FROM [R]"])

    def test_column_permission_drift_rolls_back(self):
        self.object_type = "V "
        self.snapshots = [[_entry("SELECT", "D", column=1)], [_entry("UPDATE")]]
        result = objects.managed("R", "ERP", "dbo", "View", {"grant": ["UPDATE"]}, "V")
        self.assertIs(result["result"], False)
        self.assertIn("verification", result["comment"])
        self.conn.rollback.assert_called_once()

    def test_endpoint_only_accepts_connect(self):
        self.snapshots = [[]]
        result = module.manage("R", "endpoint", {"grant": ["ALTER"]}, endpoint="E", test=True)
        self.assertIn("Unsupported permission", result["error"]["message"])
        self.cursor.execute.assert_not_called()

    def test_noop_does_not_require_write_authority(self):
        self.allowed = 0
        self.opts["test"] = True
        self.snapshots = [[_entry("SELECT")]]
        result = database.managed("R", "ERP", {"grant": ["SELECT"]})
        self.assertIs(result["result"], True, result)
        self.assertEqual(result["changes"], {})
        self.assertFalse(any("AS allowed" in sql for sql, _ in self.reads))
