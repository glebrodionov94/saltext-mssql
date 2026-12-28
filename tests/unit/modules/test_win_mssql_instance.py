"""Exercise Salt states through fake Windows registry and WMI boundaries."""

import os
import sys
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_instance_mod as api
from saltext.mssql.states import win_mssql_alias_mod as alias
from saltext.mssql.states import win_mssql_database_default_location_mod as location
from saltext.mssql.states import win_mssql_trace_flag_mod as trace
from saltext.mssql.utils import _discovery
from saltext.mssql.utils import _instance_registry as registry
from saltext.mssql.utils import _startup

_RAW = r"-dC:\SQL\master.mdf;-eC:\SQL\ERRORLOG;-lC:\SQL\mastlog.ldf;-T3226;-t123;-x;"


class InstanceTests(unittest.TestCase):
    def setUp(self):
        self.opts = {"test": False}
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.functions = {
            "win_mssql_instance.manage_alias": api.manage_alias,
            "win_mssql_instance.manage_location": api.manage_location,
            "win_mssql_instance.manage_trace_flags": api.manage_trace_flags,
        }
        for state in (alias, location, trace):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", self.functions, create=True))
        self.enterContext(patch.dict(os.environ, {"PROCESSOR_ARCHITEW6432": "AMD64"}))
        self.enterContext(patch.object(registry, "require_windows"))
        self.reg = MagicMock(KEY_WOW64_32KEY=32, KEY_WOW64_64KEY=64, KEY_QUERY_VALUE=1,
                             KEY_SET_VALUE=2, REG_SZ=1)
        self.enterContext(patch.dict(sys.modules, {"winreg": self.reg}))
        self.values = {}
        self.reg.OpenKey.side_effect = self.open_key
        self.reg.CreateKeyEx.side_effect = self.open_key
        self.reg.QueryValueEx.side_effect = self.query
        self.reg.SetValueEx.side_effect = self.set_value
        self.reg.DeleteValue.side_effect = lambda key, name: self.values.pop((key, name))
        self.local = dict(name="ERP", instance_id="MSSQL16.ERP", service_name="MSSQL$ERP")
        self.enterContext(patch.object(api, "discover_instances", return_value=[self.local]))
        self.enterContext(patch.object(_discovery, "discover_instances", return_value=[self.local]))
        self.connect = self.enterContext(patch.object(api, "connect"))
        self.caps = dict(major=16, engine=3, clustered=0, instance_name="ERP")
        self.enterContext(patch.object(api, "execute_query", return_value={"rows": [self.caps]}))
        self.exists = self.enterContext(patch.object(registry.os.path, "isdir", return_value=True))
        self.wmi = self.enterContext(patch.object(_startup, "parameters", return_value=_RAW))

    def open_key(self, hive, path, reserved, flags):
        context = MagicMock()
        context.__enter__.return_value = (path, flags & 96)
        return context

    def query(self, key, name):
        if (key, name) not in self.values:
            raise FileNotFoundError
        return self.values[key, name], 1

    def set_value(self, key, name, reserved, kind, value):
        self.values[key, name] = value

    def test_execution_alias(self):
        self.assertEqual(api.alias_info("App"), {"result": True, "exists": False, "item": None})
        settings = {"server_name": "SQL01"}
        preview = api.manage_alias("App", settings, test=True)
        self.assertEqual(preview["status"], "planned")
        self.assertFalse(preview["changes"])
        applied = api.manage_alias("App", settings, confirm=True)
        self.assertEqual(preview["plan"], applied["changes"])
        item = api.alias_info("App")["item"]
        self.assertEqual(api.manage_alias("App", item["settings"], test=True)["status"], "noop")
        self.assertEqual(self.reg.SetValueEx.call_count, 2)
        self.assertFalse(api.manage_alias("App", ensure="absent", confirm=True)["result"])
        self.assertTrue(api.manage_alias("App", ensure="absent", allow_drop=True, confirm=True)["result"])
        self.assertEqual(self.values, {})

    def test_invalid_settings_before_access(self):
        for bad in (None, {}, {"unknown": True}, {"flags": None}):
            self.assertFalse(api.manage_alias("App", bad, test=True)["result"])
            self.assertFalse(api.manage_trace_flags("ERP", bad, test=True)["result"])
            self.assertFalse(api.manage_startup_parameters("ERP", bad, test=True)["result"])
        self.connect.assert_not_called()
        self.reg.OpenKey.assert_not_called()

    def test_execution_alias_rollback(self):
        api.manage_alias("App", {"server_name": "OldSQL"}, confirm=True)
        original = self.values.copy()

        def fail_second(key, *args):
            if key[1] == 32:
                raise PermissionError("SECRET")
            self.set_value(key, *args)

        self.reg.SetValueEx.side_effect = fail_second
        result = api.manage_alias("App", {"server_name": "NewSQL"}, confirm=True)
        self.assertFalse(result["result"])
        self.assertEqual(result["error"]["code"], "access_denied")
        self.assertNotIn("SECRET", repr(result))
        self.assertEqual(result["changes"], {})
        self.assertEqual(self.values, original)

    def test_virtual(self):
        with patch.object(api, "is_windows", return_value=False):
            self.assertFalse(api.__virtual__()[0])
        for state in (alias, location, trace):
            self.assertEqual(state.__virtual__(), state.__virtualname__)

    def test_direct_writes_require_confirmation(self):
        for result in (api.manage_trace_flags("ERP", {"include": [1234]}),
                       api.manage_location("Data", r"D:\data", "ERP", confirm=1),
                       api.manage_alias("App", {"server_name": "SQL01"}, test="False")):
            self.assertFalse(result["result"])
        self.connect.assert_not_called()
        self.reg.OpenKey.assert_not_called()

    def test_both_views_preview_create_repeat_drop(self):
        self.opts["test"] = True
        preview = alias.present('App', dict(server_name='SQL01'))
        self.assertIsNone(preview["result"], preview)
        self.assertEqual(self.values, {})
        self.opts["test"] = False
        result = alias.present('App', dict(server_name='SQL01'))
        self.assertTrue(result["result"], result)
        self.assertEqual(result["changes"], preview["changes"])
        self.assertEqual(api.alias_info("App")["item"]["state"]["views"],
                         {"64": "DBMSSOCN,SQL01,1433", "32": "DBMSSOCN,SQL01,1433"})
        self.assertEqual(alias.present('App', dict(server_name='sql01'))["changes"], {})
        self.assertEqual(self.reg.SetValueEx.call_count, 2)
        self.assertFalse(alias.absent("App")["result"])
        self.assertTrue(alias.absent("App", allow_drop=True)["result"])
        self.assertEqual(self.values, {})
        self.connect.assert_not_called()

    def test_dynamic_instance_and_named_pipe(self):
        self.assertTrue(alias.present('ERP', dict(server_name='SQL01\\ERP', use_dynamic_tcp_port=True))["result"])
        self.assertEqual(api.alias_info("ERP")["item"]["state"]["views"]["64"], r"DBMSSOCN,SQL01\ERP")
        self.assertTrue(alias.present('ERP', dict(server_name='SQL01\\ERP', protocol='NP'))["result"])
        self.assertEqual(api.alias_info("ERP")["item"]["state"]["views"]["32"], r"DBNMPNTW,\\SQL01\PIPE\MSSQL$ERP\sql\query")
        self.assertEqual(registry.alias_target("SQL", "NP", None, False), r"DBNMPNTW,\\SQL\PIPE\sql\query")

    def test_reserved_alias_and_invalid_targets(self):
        for name, target in (("localhost", "SQL"), (r"LOCALHOST\ERP", "SQL"), ("127.0.0.1", "SQL"),
                             ("App", "bad,123"), ("App", "bad;name"), ("App", "")):
            self.assertFalse(alias.present(name, dict(server_name=target))["result"])
        for kwargs in ({"tcp_port": 0}, {"protocol": "HTTP"}, {"tcp_port": True},
                       {"protocol": "NP", "tcp_port": 1433}, {"use_dynamic_tcp_port": 1}):
            self.assertFalse(alias.present('App', dict(server_name='SQL', **kwargs))["result"])
        self.reg.SetValueEx.assert_not_called()

    def test_repair_only_missing_view(self):
        with patch.dict(os.environ, {"PROCESSOR_ARCHITEW6432": "", "PROCESSOR_ARCHITECTURE": "x86"}):
            self.assertTrue(alias.present('App', dict(server_name='SQL'))["result"])
            self.assertEqual(list(api.alias_info("App")["item"]["state"]["views"]), ["32"])
        self.assertEqual(list(alias.present('App', dict(server_name='SQL'))["changes"]), ["64"])

    def test_restore_first_view_on_second_failure(self):
        alias.present('App', dict(server_name='OldSQL'))
        original = self.values.copy()

        def fail_second(key, *args):
            if key[1] == 32:
                raise PermissionError("second view denied")
            self.set_value(key, *args)

        self.reg.SetValueEx.side_effect = fail_second
        result = alias.present('App', dict(server_name='NewSQL'))
        self.assertFalse(result["result"])
        self.assertIn("denied", result["comment"])
        self.assertEqual(self.values, original)

    def test_preflight_checks_both_views_before_writing(self):
        def blocked(hive, path, reserved, flags):
            if flags == 35:
                raise PermissionError("write denied")
            return self.open_key(hive, path, reserved, flags)

        self.reg.OpenKey.side_effect = blocked
        for test in (False, True):
            self.opts["test"] = test
            self.assertIn("write denied", alias.present('App', dict(server_name='SQL'))["comment"])
        self.reg.SetValueEx.assert_not_called()

    def test_refuse_registry_race(self):
        self.reg.QueryValueEx.side_effect = [FileNotFoundError, FileNotFoundError, ("other", 1)]
        self.assertIn("changed during planning", alias.present('App', dict(server_name='SQL'))["comment"])
        self.reg.SetValueEx.assert_not_called()

    def test_unknown_registry_type(self):
        self.reg.QueryValueEx.side_effect = None
        self.reg.QueryValueEx.return_value = (123, 4)
        self.assertFalse(alias.absent("App", allow_drop=True)["result"])
        self.reg.DeleteValue.assert_not_called()

    def test_location_rechecks_registration_after_read(self):
        def move_registration(key, name):
            if key[0].endswith(r"\MSSQLServer"):
                self.local["instance_id"] = "MSSQL16.Replacement"
            return self.query(key, name)

        self.reg.QueryValueEx.side_effect = move_registration
        result = location.managed("Log", r"D:\SQL", "ERP")
        self.assertFalse(result["result"], result)
        self.reg.SetValueEx.assert_not_called()

    def test_location_renamed_between_plan_and_write(self):
        replacement = dict(self.local, name="OTHER")
        with patch.object(_discovery, "discover_instances", side_effect=[[self.local], [replacement]]):
            result = location.managed("Log", r"D:\SQL", "ERP")
        self.assertFalse(result["result"], result)
        self.assertIn("registration changed", result["comment"])
        self.reg.SetValueEx.assert_not_called()

    def test_location_custom_id_case_insensitive(self):
        self.local["instance_id"] = "MSSQL16.Custom"
        current = dict(self.local, name="erp", instance_id="mssql16.custom")
        with patch.object(_discovery, "discover_instances", return_value=[current]):
            result = location.managed("Log", r"D:\SQL", "erp")
        self.assertTrue(result["result"], result)
        self.reg.SetValueEx.assert_called_once()
        self.assertIn("MSSQL16.Custom", self.reg.SetValueEx.call_args.args[0][0])

    def test_all_location_types(self):
        for kind, field in (("Data", "DefaultData"), ("Log", "DefaultLog"), ("Backup", "BackupDirectory")):
            self.opts["test"] = True
            preview = location.managed(kind, r"D:\SQL", "ERP")
            self.assertIsNone(preview["result"], preview)
            self.opts["test"] = False
            result = location.managed(kind, "D:\\SQL\\", "ERP")
            self.assertTrue(result["result"], result)
            self.assertEqual(result["changes"], preview["changes"])
            self.assertEqual(result["changes"], {"path": {"old": None, "new": r"D:\SQL"}})
            self.assertEqual(self.reg.SetValueEx.call_args.args[1], field)
            self.assertEqual(result.get("restart_required", False), kind != "Backup")
            self.assertEqual(api.location_info(kind, "ERP")["item"]["state"]["path"], r"D:\SQL")
            self.assertEqual(location.managed(kind, "d:/sql", "ERP")["changes"], {})
        self.assertEqual(self.reg.SetValueEx.call_count, 3)
        self.assertTrue(all("MSSQL16.ERP" in key[0] for key, _ in self.values))

    def test_reject_relative_unc_and_missing_directories(self):
        for path in ("logs", r"C:logs", r"\\server\logs", r"D:\..\data", "C:\\", r"C:\test:ads"):
            self.exists.return_value = path != "C:\\"
            self.assertFalse(location.managed("Data", path, "ERP")["result"])
        self.assertFalse(location.managed("Unknown", r"D:\Logs", "ERP")["result"])
        self.reg.SetValueEx.assert_not_called()

    def test_block_cluster_mismatch_old_server_and_missing_service(self):
        for caps in (dict(clustered=1), dict(instance_name="other"), dict(major=10), dict(engine=5)):
            with patch.dict(self.caps, caps):
                self.assertFalse(api.trace_flags("ERP")["result"])
        self.assertFalse(api.trace_flags("unknown")["result"])
        self.wmi.assert_not_called()

    def test_round_trip_alias_projections(self):
        for kwargs in ({"protocol": "NP"}, {"use_dynamic_tcp_port": True}, {"tcp_port": 1500}):
            self.assertTrue(alias.present('App', dict(server_name='SQL\\ERP', **kwargs))["result"])
            observed = api.alias_info("App")
            self.assertFalse(observed["item"]["state"]["conflict"])
            self.assertEqual(api.manage_alias("App", test=True, settings=observed["item"]["settings"])["status"], "noop")
            self.assertTrue(alias.present('App', settings=observed['item']['settings'])["result"])
        self.assertEqual(self.reg.SetValueEx.call_count, 6)
        self.values.pop(next(iter(self.values)))
        observed = api.alias_info("App")
        self.assertTrue(observed["item"]["state"]["conflict"])
        self.assertEqual(observed["item"]["settings"], {})

    def test_location_inherited_is_not_a_reset(self):
        observed = api.location_info("Log", "ERP")
        self.assertTrue(observed["item"]["state"]["inherited"])
        self.assertEqual(observed["item"]["settings"], {})
        self.assertFalse(api.manage_location("Log", None, "ERP", confirm=True)["result"])
        self.reg.DeleteValue.assert_not_called()

    def test_trace_domain(self):
        for suffix in ("-T3226", "-T0", "-T2147483648", "-T01"):
            self.wmi.return_value = _RAW + suffix
            self.assertFalse(api.trace_flags("ERP")["result"])
        self.wmi.return_value = _RAW.replace("-T3226;", "")
        settings = api.trace_flags("ERP")["item"]["settings"]
        self.assertEqual(settings, {"clear_all": True})
        self.assertEqual(api.manage_trace_flags("ERP", settings, test=True)["changes"], {})
        self.assertIs(api.manage_trace_flags("ERP", {"include": [1]}, allow_remove=0, test=True)["result"], False)
        self.assertTrue(all(len(call.args) == 1 for call in self.wmi.call_args_list))

    def test_private_provider_errors(self):
        self.wmi.side_effect = ValueError("SECRET")
        self.reg.OpenKey.side_effect = RuntimeError("SECRET")
        for result in (api.trace_flags("ERP"), trace.managed("label", dict(flags=[2]), "ERP"),
                       api.alias_info("App"), location.managed("Log", r"D:\SQL", "ERP")):
            self.assertFalse(result["result"])
            self.assertNotIn("SECRET", str(result))

    def test_trace_preview(self):
        self.opts["test"] = True
        self.assertIs(trace.managed("label", dict(include=[1118, 1118]), "ERP")["result"], False)
        self.wmi.reset_mock()
        result = trace.managed("label", dict(include=[1118]), "ERP")
        self.assertIsNone(result["result"], result)
        self.assertEqual(result["changes"]["flags"]["new"], [1118, 3226])
        self.assertTrue(result["restart_required"])
        self.wmi.assert_called_once_with("MSSQL$ERP")

    def test_preserve_non_flags_and_converge(self):
        expected = _RAW.replace("-T3226;", "") + "-T1118;"
        self.wmi.side_effect = [_RAW, expected, expected, expected]
        result = trace.managed("label", dict(include=[1118], exclude=[3226]), "ERP", allow_remove=True)
        self.assertTrue(result["result"], result)
        self.assertEqual(self.wmi.call_args.args, ("MSSQL$ERP", _RAW, expected))
        self.assertEqual(api.trace_flags("ERP")["item"]["state"]["flags"], [1118])
        self.assertEqual(trace.managed("label", dict(flags=[1118]), "ERP")["changes"], {})

    def test_trace_clear_and_exact(self):
        for options in (dict(clear_all=True), dict(flags=[1117])):
            self.assertFalse(trace.managed("label", dict(**options), "ERP")["result"])
        cleared = _RAW.replace("-T3226;", "")
        self.wmi.side_effect = [_RAW, cleared, _RAW, cleared + "-T1117;"]
        self.assertTrue(trace.managed("label", dict(clear_all=True), "ERP", allow_remove=True)["result"])
        self.assertTrue(trace.managed("label", dict(flags=[1117]), "ERP", allow_remove=True)["result"])

    def test_reject_mixed_modes_and_invalid_flags(self):
        for kwargs in ({}, {"flags": []}, {"flags": [1], "include": [2]}, {"clear_all": 1},
                       {"include": [1], "exclude": [1]}, {"include": [True]}, {"flags": [0]},
                       {"flags": ["-T3226"]}, {"clear_all": True, "exclude": [1]}):
            self.assertFalse(trace.managed("label", dict(**kwargs), "ERP")["result"])
        self.assertTrue(all(len(call.args) == 1 for call in self.wmi.call_args_list))

    def test_malformed_startup_string(self):
        for raw in ("-T123", _RAW + "-Tbad", _RAW + '"file;file"'):
            self.wmi.return_value = raw
            self.assertFalse(trace.managed("label", dict(include=[1118]), "ERP")["result"])

    def test_trace_verify_failure(self):
        self.assertIn("before restarting", trace.managed("label", dict(include=[1118]), "ERP")["comment"])


class WMIProviderTests(unittest.TestCase):
    @patch.object(_startup, "require_windows")
    @patch.dict(os.environ, {"SystemRoot": r"C:\Windows"})
    @patch.object(_startup.subprocess, "run")
    def test_service_and_parameters_are_data(self, run, guard):
        run.return_value.returncode = 0
        run.return_value.stdout = b'{"parameters":"-dnew","readonly":false}'
        self.assertEqual(_startup.parameters("MSSQL$TEST", "-dold", "-dnew"), "-dnew")
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["SALTEXT_SQL_EXPECTED"], "-dold")
        self.assertEqual(env["SALTEXT_SQL_NEW"], "-dnew")
        self.assertNotIn("MSSQL$TEST", run.call_args.args[0][-1])
        self.assertNotIn("-dnew", run.call_args.args[0][-1])
        run.return_value.returncode = 1
        with self.assertRaises(RuntimeError):
            _startup.parameters("MSSQL$TEST")
