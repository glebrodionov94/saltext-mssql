"""Reporting state, installer, catalog and provider contracts."""

import json
import os
import subprocess
import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_reporting_mod as api
from saltext.mssql.states import win_mssql_reporting_mod as state
from saltext.mssql.utils import _reporting as rs
from saltext.mssql.utils import _reporting_provider as provider

_MEDIA = r"D:\Setup\SQLServerReportingServices.exe"
_HASH = "af" * 32
_SETUP = dict(media_path=_MEDIA, sha256=_HASH, edition="Developer", accept_license=True)
_ABSENT = dict(installed=False, admin=True)
_INSTALLED = dict(installed=True, admin=True, version="16.0.1")
_URL = "https://reports.example.org:443"
_ID = r"NT SERVICE\SQLServerReportingServices"
_GENERATED = dict(creation="CREATE DATABASE [ReportServer]\r\nGO\r\n SELECT 1\nGO\n", rights="SELECT 2")
_BOUND = dict(database="ReportServer", database_server="SQL01")


def read(**kwargs):
    current = dict(secure_connection_level=int(kwargs.get("use_ssl", False)), logon_type=2, report_server_ports=[443], reports_ports=[443],
                   database="", database_server="", initialized=False, identity=_ID,
                   report_server_directory="", reports_directory="", report_server_urls=[],
                   reports_urls=[], use_ssl=False)
    current.update(kwargs)
    return {"state": current, "admin": True, "revision": "snapshot"}


class ReportingTests(unittest.TestCase):
    def setUp(self):
        self.opts = {"test": False}
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
        mapping = {f"win_mssql_reporting.{n}": getattr(api, n)
                   for n in ("manage", "install", "create_catalog")}
        self.enterContext(patch.object(state, "__salt__", mapping, create=True))
        self.run = self.enterContext(patch.object(provider, "run"))
        self.enterContext(patch.object(rs._rs_ops_provider, "fixed_path"))
        self.isfile = self.enterContext(patch.object(rs.os.path, "isfile", return_value=True))
        self.enterContext(patch.dict(os.environ, {"COMPUTERNAME": "SQL01"}))
        self.connect = self.enterContext(patch.object(api, "connect"))
        self.cursor = self.connect.return_value.cursor.return_value
        self.cursor.nextset.return_value = False
        self.query = self.enterContext(patch.object(rs, "execute_query"))
        self.empty = dict(major=16, engine=3, clustered=0, instance_name="MSSQLSERVER",
                          machine="SQL01", is_admin=1, catalog_id=None, temp_id=None)
        self.full = dict(self.empty, catalog_id=8, temp_id=9)
        self.query.return_value = {"rows": [self.empty]}

    def test_readback_requires_full_projection(self):
        for drift in ({"reports_urls": [_URL]}, {"installation_id": "other"}, {"identity": "other"}):
            base = dict(reports_directory="Reports", reports_urls=["http://+:80"], installation_id="original")
            after = dict(base, reports_urls=["http://+:80", _URL])
            self.run.side_effect = [read(**base), {"written": True}, read(**{**after, **drift})]
            result = state.managed("SSRS", dict(reports_urls=[_URL]))
            self.assertIs(result["result"], False)
            self.assertEqual(result["changes"], {})
            self.assertEqual(result["readback"], "unknown")
            self.assertEqual(len(result["acknowledged"]), 1)

    def test_invalid_flags_and_reserved_target_before_io(self):
        for result in (api.info(configuration="False"), api.create_catalog("SSRS", "distribution", test=True),
                       api.create_catalog("SSRS", instance_name="1SQL", test=True),
                       api.manage("SSRS", {}, test=True, allow_wildcard=1)):
            self.assertIs(result["result"], False)
        self.run.assert_not_called()

    def test_settings_round_trip(self):
        value = read(reports_directory="Reports", reports_urls=[_URL])
        self.run.side_effect = [_INSTALLED, value, value]
        settings = api.info(configuration=True)["item"]["settings"]
        self.assertEqual(settings, dict(reports_directory="Reports", reports_urls=[_URL]))
        self.assertEqual(api.manage("SSRS", test=True, settings=settings)["status"], "noop")
        self.assertEqual(self.run.call_count, 3)

    def test_web_contract(self):
        self.run.return_value = read()
        for bad in (None, {}, {"use_ssl": None}, {"reports_urls": []}, {"secret": "marker"},
                    {"reports_urls": ["https://example.org:70000"]},
                    {"reports_directory": "Same", "report_server_directory": "same"}):
            refusal = api.manage("SSRS", settings=bad, test=True)
            self.assertEqual(refusal["status"], "failed")
            self.assertEqual(refusal["error"]["stage"], "validation")
            self.assertNotIn("marker", str(refusal))
        self.run.assert_not_called()
        settings = {"reports_directory": "Reports"}
        plan = api.manage("SSRS", settings=settings, test=True)
        self.assertIs(plan["result"], True)
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["changes"], {})
        self.assertEqual(plan["plan"], {"reports_directory": {"old": "", "new": "Reports"}})
        self.opts["test"] = True
        self.assertEqual(state.managed("SSRS", settings)["changes"], plan["plan"])
        self.assertEqual(settings, {"reports_directory": "Reports"})
        self.assertTrue(all(call.args[1] == "read" for call in self.run.call_args_list))

    def test_virtual(self):
        with patch.object(api, "is_windows", return_value=False):
            self.assertFalse(api.__virtual__()[0])
        self.assertEqual(state.__virtual__(), state.__virtualname__)

    def test_guards(self):
        for result in (api.install("SSRS", **_SETUP), api.manage("SSRS", {}, confirm=1),
                       api.create_catalog("SSRS", test="False"), api.info("bad"),
                       state.catalog_present("SSRS", database="db;GO"),
                       state.catalog_present("SSRS", instance_name=r"Other\ERP")):
            self.assertFalse(result["result"])
        self.run.assert_not_called()
        self.connect.assert_not_called()

    def test_info(self):
        self.run.side_effect = [_INSTALLED, read(**_BOUND)]
        result = api.info("ssrs", configuration=True)
        self.assertEqual(result["item"]["state"]["configuration"]["database"], "ReportServer")
        self.assertNotIn("revision", str(result))

    def test_registration_absence_and_failed_read_are_distinct(self):
        self.run.side_effect = [_ABSENT, RuntimeError("sentinel")]
        missing = api.info(configuration=True)
        self.assertEqual(missing, dict(result=True, exists=False, item=None, metadata=_ABSENT))
        failed = api.info()
        self.assertFalse(failed["result"])
        self.assertNotIn("exists", failed)
        self.assertNotIn("sentinel", str(failed))

    def test_catalog_records_observed_binding_spelling(self):
        actual = r"sql01\MSSQLSERVER"
        self.run.side_effect = [read(), _GENERATED, {"written": True},
                                read(database="ReportServer", database_server=actual)]
        self.query.side_effect = [{"rows": [data]} for data in (self.empty, self.empty, self.full)]
        result = api.create_catalog("SSRS", confirm=True)
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["changes"]["database_server"], {"old": "", "new": actual})
        self.assertEqual(result["target"]["server"], "SQL01")
        self.assertEqual(result["acknowledged"], dict(creation=2, rights=1, binding=True))

    def test_registration_is_not_verified_edition(self):
        self.run.side_effect = [_ABSENT, {"exit_code": 0}, _INSTALLED]
        result = api.install("SSRS", confirm=True, **_SETUP)
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["changes"], {"installed": {"old": False, "new": True}})
        self.assertEqual(result["requested_edition"], "Developer")

    def test_installer_preview_validates_media(self):
        self.opts["test"] = True
        self.run.side_effect = [_ABSENT, {"validated": True}]
        result = state.installed("SSRS", **_SETUP)
        self.assertIsNone(result["result"], result)
        self.assertIsNone(result["activation"]["pending"])
        self.assertEqual(self.run.call_args.args, ("SSRS", "media"))
        self.assertEqual(self.run.call_args.kwargs["edition"], "Dev")
        self.assertEqual(self.run.call_args.kwargs["digest"], _HASH)

    def test_install_and_repeat(self):
        self.run.side_effect = [_ABSENT, {"exit_code": 0}, _INSTALLED, _INSTALLED]
        result = state.installed("SSRS", **_SETUP)
        self.assertTrue(result["result"], result)
        self.assertEqual(self.run.call_args_list[1].args, ("SSRS", "install"))
        self.isfile.return_value = False
        self.assertEqual(state.installed("SSRS", **_SETUP)["changes"], {})
        self.isfile.assert_called_once()

    def test_reboot_signal_survives_failed_readback(self):
        self.run.side_effect = [_ABSENT, {"exit_code": 3010}, _ABSENT]
        result = state.installed("SSRS", **_SETUP)
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["activation"], dict(target="windows", pending=True, recommended=True))

    def test_catalog_binding_failure_only_pair_verified(self):
        self.run.side_effect = [read(), _GENERATED, {"written": True}, read(**_BOUND, identity="other")]
        self.query.side_effect = [{"rows": [data]} for data in (self.empty, self.empty, self.full)]
        result = state.catalog_present("SSRS")
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {"catalog_pair": {"old": False, "new": True}})
        self.assertIs(result["acknowledged"]["binding"], True)
        self.assertEqual(self.cursor.execute.call_count, 3)

    def test_pbirs_reboot_required(self):
        self.run.side_effect = [_ABSENT, {"exit_code": 3010}, _INSTALLED]
        result = state.installed("PBIRS", r"C:\PowerBIReportServer.exe", _HASH, "Evaluation", True)
        self.assertTrue(result["restart_required"], result)
        self.assertEqual(self.run.call_args_list[1].kwargs["edition"], "Eval")

    def test_media_rejections(self):
        self.run.return_value = _ABSENT
        for changes in (dict(accept_license=1), dict(media_path=r"\\files\SQLServerReportingServices.exe"),
                        dict(media_path=r"C:\setup.exe"), dict(sha256="invalid"), dict(edition="Paid"),
                        dict(media_path=r"C:\..\SQLServerReportingServices.exe")):
            result = state.installed("SSRS", **{**_SETUP, **changes})
            self.assertFalse(result["result"], result)
        self.assertTrue(all(call.args[1] == "inventory" for call in self.run.call_args_list))

    def test_install_failure_not_retried(self):
        self.run.side_effect = [_ABSENT, {"exit_code": 1603}]
        self.assertIn("1603", state.installed("SSRS", **_SETUP)["comment"])
        self.assertEqual(self.run.call_count, 2)

    def test_setup_detects_incomplete_registration(self):
        self.run.side_effect = [_ABSENT, {"exit_code": 0}, _ABSENT]
        result = state.installed("SSRS", **_SETUP)
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["acknowledged"], ["setup"])
        self.assertEqual(result["readback"], "unknown")

    @patch.object(api._rs_web, "check_enforcement")
    def test_directory_url_and_ssl_order(self, screen):
        options = dict(report_server_directory="ReportServer", reports_directory="Reports",
                       report_server_urls=[_URL], reports_urls=[_URL], use_ssl=True)
        values = [read()]
        changes = {}
        for key, value in options.items():
            changes[key] = value
            values.extend([{"written": True}, read(**changes)])
        self.run.side_effect = values + [read(**options)]
        result = state.managed("SSRS", options)
        self.assertTrue(result["result"], result)
        self.assertTrue(result["restart_required"])
        self.assertEqual(screen.call_count, 2)
        methods = [op["method"] for op in result["operations"]]
        self.assertEqual(methods, ["SetVirtualDirectory", "SetVirtualDirectory", "ReserveURL",
                                   "ReserveURL", "SetSecureConnectionLevel"])
        repeat = state.managed("SSRS", options)
        self.assertTrue(repeat["result"], repeat)
        self.assertEqual(repeat["changes"], {})

    def test_additive_reservations(self):
        self.run.return_value = read(reports_directory="Reports", reports_urls=[_URL, "http://+:80"])
        result = state.managed("SSRS", dict(reports_urls=[_URL.upper() + "/"]))
        self.assertTrue(result["result"], result)
        self.assertEqual(result["changes"], {})
        self.run.assert_called_once()

    def test_refuse_reserved_rename(self):
        self.run.return_value = read(reports_directory="Reports", reports_urls=[_URL])
        result = state.managed("SSRS", dict(reports_directory="New"))
        self.assertFalse(result["result"])
        self.run.assert_called_once()

    def test_wildcard_requires_opt_in(self):
        self.opts["test"] = True
        self.run.return_value = read(reports_directory="Reports")
        self.assertFalse(state.managed("SSRS", dict(reports_urls=["http://+:80"]))["result"])
        result = state.managed("SSRS", settings=dict(reports_urls=["http://+:80"]), allow_wildcard=True)
        self.assertIsNone(result["result"], result)
        self.assertTrue(all(c.args[1] == "read" for c in self.run.call_args_list))

    def test_reject_unsafe_urls_and_settings(self):
        self.run.return_value = read(reports_directory="Reports")
        for value in ("file://host:80", "http://host", "http://x:80/path", "http://u:p@x:80",
                      "http://h:70000", "http://host:80?key=1", "http://+:80", "https://h:3\n"):
            self.assertFalse(state.managed("SSRS", dict(reports_urls=[value]))["result"])
        for options in (dict(reports_directory="../bad"), dict(use_ssl=False), dict(use_ssl=1),
                        dict(use_ssl=True), dict(report_server_directory="reports"), dict(reports_urls=[])):
            self.assertFalse(state.managed("SSRS", options)["result"])
        self.assertTrue(all(c.args[1] == "read" for c in self.run.call_args_list))

    def test_https_requires_matching_bindings(self):
        self.run.return_value = read(report_server_urls=[_URL], reports_urls=[_URL], reports_ports=[444])
        result = state.managed("SSRS", dict(use_ssl=True))
        self.assertIn("certificate bindings", result["comment"])
        self.run.assert_called_once()

    def test_existing_catalog_must_use_service_identity(self):
        self.run.return_value = read(**_BOUND, logon_type=1)
        self.query.return_value = {"rows": [self.full]}
        self.assertFalse(state.catalog_present("SSRS")["result"])
        self.cursor.execute.assert_not_called()

    def test_failed_wmi_write_stops_without_replay(self):
        self.run.side_effect = [read(), {"written": True}, read(reports_directory="Reports"),
                                RuntimeError("concurrent change")]
        result = state.managed("SSRS", dict(reports_directory="Reports", reports_urls=[_URL]))
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {"reports_directory": {"old": "", "new": "Reports"}})
        self.assertTrue(result["activation"]["recommended"])
        self.assertEqual(self.run.call_count, 4)

    def test_catalog_preview(self):
        self.opts["test"] = True
        self.run.side_effect = [read(), _GENERATED]
        result = state.catalog_present("SSRS")
        self.assertIsNone(result["result"], result)
        self.assertTrue(result["restart_required"])
        self.assertEqual(result["activation"]["target"], "service")
        self.assertNotIn("CREATE DATABASE", str(result))
        self.assertEqual(self.run.call_args.args, ("SSRS", "scripts"))
        self.cursor.execute.assert_not_called()

    def test_catalog_creation_binding_and_repeat(self):
        self.run.side_effect = [read(), _GENERATED, {"written": True}, read(**_BOUND), read(**_BOUND)]
        self.query.side_effect = [{"rows": [data]} for data in (self.empty, self.empty, self.full, self.full)]
        result = state.catalog_present("SSRS")
        self.assertTrue(result["result"], result)
        self.assertEqual(self.cursor.execute.call_count, 3)
        self.assertEqual(self.run.call_args_list[2].args, ("SSRS", "bind"))
        self.assertEqual(self.run.call_args_list[2].kwargs["server"], "SQL01")
        repeat = state.catalog_present("SSRS")
        self.assertTrue(repeat["result"], repeat)
        self.assertTrue(repeat["activation"]["recommended"])
        self.assertEqual(repeat["changes"], {})
        self.assertEqual(self.cursor.execute.call_count, 3)

    def test_catalog_protect_existing_and_mismatched_target(self):
        self.run.return_value = read()
        for value in (dict(catalog_id=9), dict(temp_id=7), dict(is_admin=0), dict(machine="OTHER"),
                      dict(engine=4), dict(clustered=1), dict(instance_name="another")):
            self.query.return_value = {"rows": [dict(self.empty, **value)]}
            self.assertFalse(state.catalog_present("SSRS")["result"])
        self.run.return_value = read(database="Another", database_server="SQL01")
        self.query.return_value = {"rows": [self.full]}
        self.assertFalse(state.catalog_present("SSRS")["result"])
        self.cursor.execute.assert_not_called()

    def test_catalog_race(self):
        self.run.side_effect = [read(), _GENERATED]
        self.query.side_effect = [{"rows": [self.empty]}, {"rows": [self.full]}]
        self.assertIn("changed", state.catalog_present("SSRS")["comment"])
        self.cursor.execute.assert_not_called()

    def test_catalog_partial_failure_stops_before_bind(self):
        self.run.side_effect = [read(), _GENERATED]
        self.cursor.execute.side_effect = [None, RuntimeError("private script text")]
        result = state.catalog_present("SSRS")
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["acknowledged"], {"creation": 1})
        self.assertEqual(result["readback"], "unknown")
        self.assertNotIn("private script", str(result))
        self.assertEqual(self.run.call_count, 2)


class ProviderTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
    def test_staging_rejects_writable_grandparent(self):
        # Exercise the provider function with real FileInfo/DirectoryInfo and synthetic ACLs.
        start = provider._SCRIPT.index("function Assert-Staging")
        end = provider._SCRIPT.index("Assert-Staging $p.path", start)
        script = provider._SCRIPT[start:end] + r"""
$ErrorActionPreference = 'Stop'
$path = (Get-Item -LiteralPath $env:STAGING_FIXTURE).FullName
$grandparent = [IO.FileInfo]::new($path).Directory.Parent.FullName
function Fail($reason) { throw $reason }
function Get-Acl($LiteralPath) {
    $acl = [Security.AccessControl.FileSecurity]::new()
    $system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $users = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')
    $acl.SetOwner($system)
    $rights = if ($LiteralPath -eq $writable) { 'Write' } else { 'Read' }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($users,$rights,'Allow'))
    return $acl
}
$writable = $null
Assert-Staging $path
$writable = $grandparent
try { Assert-Staging $path } catch { if ($_.Exception.Message -eq 'media') { exit 0 }; throw }
throw 'Writable grandparent accepted'
"""
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=dict(os.environ, STAGING_FIXTURE=os.path.abspath(__file__)), check=True, timeout=30,
        )

    @patch.object(provider, "require_windows")
    @patch.dict(os.environ, {"SystemRoot": r"C:\Windows"})
    @patch.object(provider.subprocess, "run")
    def test_input_and_errors(self, run, guard):
        run.return_value.returncode = 0
        run.return_value.stdout = b'{"error":"media"}'
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            provider.run("SSRS", "media", path=_MEDIA)
        args, kwargs = run.call_args
        self.assertNotIn(_MEDIA, str(args))
        self.assertEqual(json.loads(kwargs["input"])["path"], _MEDIA)
        run.return_value.stdout = b"private details"
        with self.assertRaises(RuntimeError) as error:
            provider.run("SSRS", "read")
        self.assertNotIn("private", str(error.exception))
