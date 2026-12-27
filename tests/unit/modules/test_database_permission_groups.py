"""Database permission groups: omitted, explicitly empty and exact policies."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_permission_mod as module
from saltext.mssql.states import win_mssql_database_permission_mod as database
from saltext.mssql.utils import _permissions as perms


class DatabaseGroupTests(unittest.TestCase):
    def setUp(self):
        self.opts = {"test": True}
        functions = {"win_mssql_permission.manage": module.manage}
        self.enterContext(patch.object(database, "__opts__", self.opts, create=True))
        self.enterContext(patch.object(database, "__salt__", functions, create=True))
        self.enterContext(patch.object(module, "__pillar__", {}, create=True))
        self.conn = self.enterContext(patch.object(module, "connect")).return_value
        self.cursor = self.conn.cursor.return_value
        self.cursor.nextset.return_value = False
        for name in ("check_visibility", "resolve", "check_authority"):
            self.enterContext(patch.object(perms, name))
        names = {name: name for name in ("SELECT", "UPDATE", "DELETE")}
        self.enterContext(patch.object(perms, "available", return_value=names))
        self.snapshot = self.enterContext(patch.object(perms, "snapshot"))

    def test_empty_group_blocks_other_changes_in_preview_and_apply(self):
        self.snapshot.return_value = ({"UPDATE": "grant"}, set())
        for preview in (True, False):
            self.opts["test"] = preview
            for policy in (
                {"permissions": {"grant": ["SELECT"], "deny": []}},
                {"exclude": {"grant": ["UPDATE"], "GrantWithGrant": []}},
                {"permissions": {"grant": []}, "exclude": {"grant": ["UPDATE"]}},
            ):
                with self.subTest(preview=preview, policy=policy):
                    result = database.managed("Reports", "ERP", allow_revoke=True, **policy)
                    self.assertIs(result["result"], False, result)
                    self.assertIn("empty", result["comment"])
                    self.assertEqual(result["changes"], {})
        self.cursor.execute.assert_not_called()
        self.conn.commit.assert_not_called()

    def test_omitted_deny_is_preserved_but_exact_empty_deny_revokes(self):
        before = ({"DELETE": "deny"}, set())
        included = ({"DELETE": "deny", "SELECT": "grant"}, set())
        exact = ({"SELECT": "grant"}, set())
        for policy, old, new, sql in (
            ({"permissions": {"grant": ["SELECT"]}}, before, included, "GRANT SELECT TO [Reports]"),
            (
                {
                    "permissions": {"grant": ["SELECT"], "deny": [], "grant_with_grant": []},
                    "exact": True,
                    "allow_revoke": True,
                },
                included,
                exact,
                "REVOKE DELETE FROM [Reports]",
            ),
        ):
            self.cursor.reset_mock()
            self.snapshot.side_effect = [old, old, new, new]
            self.opts["test"] = True
            preview = database.managed("Reports", "ERP", **policy)
            self.assertIsNone(preview["result"], preview)
            self.cursor.execute.assert_not_called()
            self.opts["test"] = False
            applied = database.managed("Reports", "ERP", **policy)
            self.assertIs(applied["result"], True, applied)
            self.assertEqual(applied["changes"], preview["changes"])
            repeat = database.managed("Reports", "ERP", **policy)
            self.assertIs(repeat["result"], True, repeat)
            self.assertEqual(repeat["changes"], {})
            self.cursor.execute.assert_called_once_with(sql)
