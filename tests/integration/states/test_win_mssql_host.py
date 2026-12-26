"""Opt-in Windows host checks. No account or certificate writes and no service restarts."""

import os
import subprocess
import unittest
from unittest.mock import patch
from uuid import uuid4

from saltext.mssql.modules import win_mssql_host_mod as api
from saltext.mssql.states import win_mssql_firewall_mod as firewall
from saltext.mssql.states import win_mssql_secure_connection_mod as tls
from saltext.mssql.states import win_mssql_service_account_mod as account
from saltext.mssql.utils import _windows_provider as provider

_INSTANCE = os.environ.get("SALTEXT_MSSQL_HOST_TEST_INSTANCE")
_HASH = os.environ.get("SALTEXT_MSSQL_HOST_TEST_CERT")
_PORT = os.environ.get("SALTEXT_MSSQL_HOST_TEST_FIREWALL_PORT")


@unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
class ScriptSyntaxTests(unittest.TestCase):
    def test_parser(self):
        executable = os.path.join(
            os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
        )
        parser = (
            "$errors=$null; $tokens=$null; "
            "[void][System.Management.Automation.Language.Parser]::ParseInput("
            "[Console]::In.ReadToEnd(),[ref]$tokens,[ref]$errors); "
            "if ($errors.Count) { $errors | Out-String; exit 1 }"
        )
        for name, script in provider._SCRIPTS.items():
            with self.subTest(script=name):
                result = subprocess.run(
                    [executable, "-NoProfile", "-NonInteractive", "-Command", parser],
                    input=(provider._COMMON + script).encode("ascii"),
                    capture_output=True, timeout=30, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


@unittest.skipUnless(os.name == "nt" and _INSTANCE, "Requires a local Windows SQL test instance")
class WindowsHostIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.opts = {"test": True}
        functions = {
            "win_mssql_host.manage_secure_connection": api.manage_secure_connection,
            "win_mssql_host.manage_service_account": api.manage_service_account,
            "win_mssql_host.manage_firewall": api.manage_firewall,
        }
        for state in (tls, account, firewall):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))

    def test_inspect_binding_and_identity(self):
        identity = api.service_account_info(instance_name=_INSTANCE)
        binding = api.secure_connection_info(_INSTANCE)
        self.assertTrue(identity["result"], identity)
        self.assertTrue(binding["result"], binding)
        self.assertEqual(identity["account"], binding["account"])

    def test_virtual_account_preview(self):
        before = api.service_account_info(instance_name=_INSTANCE)
        self.assertTrue(before["result"], before)
        result = account.managed("DatabaseEngine", "NT SERVICE\\" + before["service"], _INSTANCE)
        self.assertIsNot(result["result"], False, result)
        self.assertEqual(api.service_account_info(instance_name=_INSTANCE), before)

    @unittest.skipUnless(_HASH, "Requires a SQL-compatible test certificate")
    def test_certificate_preview(self):
        before = api.secure_connection_info(_INSTANCE)
        self.assertTrue(before["result"], before)
        result = tls.managed(_INSTANCE, _HASH, grant_key_read=True)
        self.assertIsNot(result["result"], False, result)
        self.assertEqual(api.secure_connection_info(_INSTANCE), before)

    def _cleanup(self, name):
        self.opts["test"] = False
        result = firewall.absent(name, allow_drop=True)
        self.assertTrue(result["result"], result)
        self.assertIsNone(api.firewall_info(name)["rule"])

    @unittest.skipUnless(_PORT, "Requires explicit opt-in and an unused TCP test port")
    def test_temporary_scoped_rule(self):
        name = "test-" + uuid4().hex
        options = dict(remote_addresses=["192.0.2.1"], instance_name=_INSTANCE, port=int(_PORT))
        self.assertIsNone(api.firewall_info(name)["rule"])
        preview = firewall.present(name, **options)
        self.assertIsNone(preview["result"], preview)
        self.assertIsNone(api.firewall_info(name)["rule"])
        self.addCleanup(self._cleanup, name)
        self.opts["test"] = False
        result = firewall.present(name, **options)
        self.assertTrue(result["result"], result)
        self.assertEqual(result["changes"], preview["changes"])
        repeat = firewall.present(name, **options)
        self.assertTrue(repeat["result"], repeat)
        self.assertEqual(repeat["changes"], {})
        updated = firewall.present(name, profiles=["Domain", "Private"], **options)
        self.assertTrue(updated["result"], updated)
        self.assertTrue(updated["changes"])
