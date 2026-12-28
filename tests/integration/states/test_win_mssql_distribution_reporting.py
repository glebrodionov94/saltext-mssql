"""Read-only Windows integration checks. These tests never launch an installer or write SQL."""

import os
import subprocess
import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_replication_mod as replication
from saltext.mssql.modules import win_mssql_reporting_mod as reporting
from saltext.mssql.states import win_mssql_replication_mod as dist
from saltext.mssql.states import win_mssql_reporting_mod as rs
from saltext.mssql.utils import _reporting_provider as provider

_ENGINE = os.environ.get("SALTEXT_MSSQL_DIST_TEST_INSTANCE")
_FOLDER = os.environ.get("SALTEXT_MSSQL_DIST_TEST_FOLDER")
_PRODUCT = os.environ.get("SALTEXT_MSSQL_RS_TEST_PRODUCT")
_MEDIA = os.environ.get("SALTEXT_MSSQL_RS_TEST_MEDIA")
_HASH = os.environ.get("SALTEXT_MSSQL_RS_TEST_SHA256")
_CATALOG = os.environ.get("SALTEXT_MSSQL_RS_TEST_FRESH_ENGINE")


@unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
class ReportAndDistributionTests(unittest.TestCase):
    def setUp(self):
        for module in (reporting, replication):
            self.enterContext(patch.object(module, "__pillar__", {}, create=True))
        functions = {
            "win_mssql_replication.manage": replication.manage,
            "win_mssql_reporting.manage": reporting.manage,
            "win_mssql_reporting.install": reporting.install,
            "win_mssql_reporting.create_catalog": reporting.create_catalog,
        }
        for state in (dist, rs):
            self.enterContext(patch.object(state, "__opts__", {"test": True}, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))

    def test_powershell_syntax(self):
        executable = os.path.join(
            os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
        )
        parser = (
            "$errors=$null; $tokens=$null; "
            "[void][System.Management.Automation.Language.Parser]::ParseInput("
            "[Console]::In.ReadToEnd(),[ref]$tokens,[ref]$errors); "
            "if ($errors.Count) { $errors | Out-String; exit 1 }"
        )
        result = subprocess.run(
            [executable, "-NoProfile", "-NonInteractive", "-Command", parser],
            input=provider._SCRIPT.encode("ascii"), capture_output=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(_ENGINE and _FOLDER, "Requires local replication components and a snapshot folder")
    def test_distribution_preview(self):
        before = replication.info(_ENGINE)
        self.assertTrue(before["result"], before)
        result = dist.present("distribution", _FOLDER, instance_name=_ENGINE,
                              database=(before["item"]["state"]["database"] if before["exists"] else None)
                              or "distribution")
        self.assertIsNot(result["result"], False, result)
        self.assertEqual(replication.info(_ENGINE), before)

    @unittest.skipUnless(_PRODUCT, "Requires a running native report server")
    def test_reporting_configuration(self):
        before = reporting.info(_PRODUCT, configuration=True)
        self.assertTrue(before.get("exists"), before)
        config = before["item"]["state"]["configuration"]
        result = rs.managed(_PRODUCT, settings={"reports_directory": config["reports_directory"] or "Reports"})
        self.assertIsNot(result["result"], False, result)
        self.assertEqual(reporting.info(_PRODUCT, configuration=True), before)

    @unittest.skipUnless(_MEDIA and _HASH, "Requires signed SSRS setup media on a clean Windows host")
    def test_setup_preview(self):
        before = reporting.info("SSRS")
        self.assertFalse(before["exists"])
        result = rs.installed("SSRS", _MEDIA, _HASH, "Developer", accept_license=True)
        self.assertIsNone(result["result"], result)
        self.assertEqual(reporting.info("SSRS"), before)

    @unittest.skipUnless(_PRODUCT and _CATALOG, "Requires a fresh report server and local SQL instance")
    def test_generate_catalog_scripts(self):
        before = reporting.info(_PRODUCT, configuration=True)
        result = rs.catalog_present(_PRODUCT, database="SaltTestReportServer", instance_name=_CATALOG)
        self.assertIsNone(result["result"], result)
        self.assertEqual(reporting.info(_PRODUCT, configuration=True), before)
