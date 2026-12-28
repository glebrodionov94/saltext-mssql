"""Opt-in Windows tests. Startup settings and default paths are only previewed."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from saltext.mssql.modules import win_mssql_database_mail_mod as mail_api
from saltext.mssql.modules import win_mssql_instance_mod as api
from saltext.mssql.states import win_mssql_alias_mod as alias
from saltext.mssql.states import win_mssql_database_default_location_mod as location
from saltext.mssql.states import win_mssql_database_mail_mod as mail
from saltext.mssql.states import win_mssql_trace_flag_mod as trace

_INSTANCE = os.environ.get("SALTEXT_MSSQL_INSTANCE_TEST")
_MAIL = os.environ.get("SALTEXT_MSSQL_INSTANCE_TEST_MAIL") == "1"
_ALIAS = os.environ.get("SALTEXT_MSSQL_INSTANCE_TEST_ALIAS") == "1"


@unittest.skipUnless(os.name == "nt" and _INSTANCE, "Requires a local Windows test instance")
class InstanceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.opts = {"test": False}
        functions = {
            "win_mssql_instance.manage_location": api.manage_location,
            "win_mssql_instance.manage_trace_flags": api.manage_trace_flags,
            "win_mssql_instance.manage_alias": api.manage_alias,
            "win_mssql_database_mail.manage": mail_api.manage,
        }
        for module in (api, mail_api):
            self.enterContext(patch.object(module, "__pillar__", {}, create=True))
        for state in (location, alias, mail, trace):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))
        self.name = "SaltTest_" + uuid4().hex

    def _apply(self, function, **kwargs):
        self.opts["test"] = True
        preview = function(self.name, **kwargs)
        self.assertIsNone(preview["result"], preview)
        self.opts["test"] = False
        result = function(self.name, **kwargs)
        self.assertIs(result["result"], True, result)
        self.assertEqual(preview["changes"], result["changes"])
        repeat = function(self.name, **kwargs)
        self.assertIs(repeat["result"], True, repeat)
        self.assertEqual(repeat["changes"], {})

    def _cleanup(self, state, **kwargs):
        self.opts["test"] = False
        result = state.absent(self.name, allow_drop=True, **kwargs)
        self.assertIs(result["result"], True, result)

    def test_trace_preview_only(self):
        before = api.trace_flags(_INSTANCE)
        self.assertTrue(before["result"], before)
        self.opts["test"] = True
        preview = trace.managed(self.name, settings={"include": [3226]}, instance_name=_INSTANCE)
        self.assertIs(preview["result"], True if 3226 in before["item"]["state"]["flags"] else None, preview)
        self.assertEqual(before, api.trace_flags(_INSTANCE))

    def test_directory_preview_only(self):
        self.opts["test"] = True
        for kind in ("Data", "Log", "Backup"):
            before = api.location_info(kind, _INSTANCE)
            self.assertTrue(before["result"], before)
            result = location.managed(kind, os.environ["SystemRoot"], _INSTANCE)
            self.assertIsNot(result["result"], False, result)
            self.assertEqual(before, api.location_info(kind, _INSTANCE))

    @unittest.skipUnless(_ALIAS, "Allow temporary local alias creation")
    def test_alias_lifecycle(self):
        before = api.alias_info(self.name)
        self.assertTrue(before["result"], before)
        self.assertIs(before["exists"], False)
        self.assertIsNone(before["item"])
        self.addCleanup(self._cleanup, alias)
        self._apply(alias.present, settings={"server_name": "sql-test.invalid", "tcp_port": 1433})
        self._apply(alias.present, settings={"server_name": "sql-test.invalid", "protocol": "NP"})

    @unittest.skipUnless(_MAIL, "Allow temporary private Database Mail objects")
    def test_mail_lifecycle(self):
        options = dict(profile_name=self.name + "Profile", instance_name=_INSTANCE)
        before = mail_api.info(self.name, **options)
        self.assertTrue(before["result"], before)
        self.assertIsNone(before["account"])
        self.assertIsNone(before["profile"])
        self.addCleanup(self._cleanup, mail, **options)
        self._apply(mail.managed, email_address="test@example.invalid",
                    mail_server_name="smtp.example.invalid", **options)
        self._apply(mail.managed, email_address="test@example.invalid",
                    mail_server_name="smtp.example.invalid", display_name="Test", **options)
