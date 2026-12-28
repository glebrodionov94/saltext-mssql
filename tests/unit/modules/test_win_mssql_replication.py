"""Local replication lifecycle with SQL catalog snapshots and ODBC boundaries."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_replication_mod as api
from saltext.mssql.states import win_mssql_replication_mod as state
from saltext.mssql.utils import _replication as rep
from saltext.mssql.utils._odbc import ODBCError

_PATH = r"D:\ReplData"
_SERVER = r"SQL01\ERP"
_SECRET = "private-'link"
_DB = dict(name="distribution", database_id=9, create_date="2026-01-01T00:00:00",
           is_distributor=1, state_desc="ONLINE",
           is_published=0, is_merge_published=0, is_subscribed=0, source_database_id=None, target=1)
_PUB = dict(name=_SERVER, distribution_db="distribution", security_mode=1,
            working_directory=_PATH, publisher_type="MSSQLSERVER", third_party=0)


class ReplicationTests(unittest.TestCase):
    def setUp(self):
        self.opts = {"test": False}
        self.entry = {"password": _SECRET}
        pillar = {"win_mssql": {"security": {"replication": {"erp": self.entry}}}}
        self.enterContext(patch.object(api, "__pillar__", pillar, create=True))
        self.enterContext(patch.object(api, "__salt__", {}, create=True))
        self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
        functions = {"win_mssql_replication.manage": api.manage}
        self.enterContext(patch.object(state, "__salt__", functions, create=True))
        self.connect = self.enterContext(patch.object(api, "connect"))
        self.cursor = self.connect.return_value.cursor.return_value
        self.cursor.nextset.return_value = False
        self.windows = self.enterContext(patch("ctypes.windll", create=True))
        self.windows.kernel32.GetDriveTypeW.return_value = 3
        self.inspect = self.enterContext(patch.object(rep, "_attributes", return_value=0x10))
        self.enterContext(patch.object(rep, "execute_query", self.query))
        self.caps = dict(server_name=_SERVER, registered=_SERVER, engine=3, edition="Developer",
                         major=16, is_admin=1)
        self.feature = 1
        self.dependencies = 0
        self.unsafe_links = []
        self.link_admin = 1
        self.queries = []
        self.answers = []

    def data(self, stage, *, status=None, dbs=None, pubs=None):
        # 0 empty, 1 distributor, 2 database, 3 publisher.
        row = {"installed": int(stage > 0), "distribution server": _SERVER if stage else None,
               "distribution db installed": int(stage >= 2), "has remote distribution publisher": 0}
        row.update(status or {})
        self.answers.append(("sp_get_distributor", [row]))
        self.answers.append(("sys.databases", dbs if dbs is not None else ([_DB] if stage >= 2 else [])))
        if stage >= 2:
            self.answers.append(("MSdistpublishers", pubs if pubs is not None else ([_PUB] if stage == 3 else [])))

    def query(self, conn, sql, params):
        data = self.answer(conn, sql, params)
        default = _PUB if "MSdistpublishers" in sql else _DB
        data["columns"] = list(data["rows"][0] if data["rows"] else default)
        return data

    def answer(self, conn, sql, params):
        self.queries.append(sql)
        if "MSsubscriptions" in sql:
            return {"rows": [{"dependencies": self.dependencies}]}
        if "sys.servers" in sql:
            unsafe = self.unsafe_links.pop(0) if self.unsafe_links else 0
            return {"rows": [{"unsafe_link": unsafe, "server_name": _SERVER,
                              "is_admin": self.link_admin}]}
        self.assertEqual(sql.count("?"), len(params))
        if "SERVERPROPERTY" in sql:
            return {"rows": [self.caps]}
        if "sp_MS_replication_installed" in sql:
            return {"rows": [{"installed": self.feature}]}
        keyword, rows = self.answers.pop(0)
        self.assertIn(keyword, sql)
        return {"rows": rows}

    def stages(self, *stages):
        for stage in stages:
            self.data(stage)

    def test_missing_result_set(self):
        with patch.object(rep, "execute_query", return_value={"rows": [], "columns": []}):
            with self.assertRaises(rep.ReplicationError):
                rep._rows(None, "SELECT name FROM sys.databases")

    def test_progress(self):
        self.stages(0, 0, 1, 1)
        self.cursor.execute.side_effect = [None, RuntimeError(_SECRET)]
        result = api.manage(working_directory=_PATH, confirm=True)
        self.assertFalse(result["result"])
        self.assertEqual(result["progress"]["verified"], ["sp_adddistributor"])
        self.assertEqual(len(result["progress"]["attempted"]), 2)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["changes"], {"distributor": {"old": False, "new": True}})
        self.assertNotIn(_SECRET, str(result))

    def test_lost_publisher_description(self):
        self.stages(2, 2, 1, 1, 0)

        def query(conn, sql, params):
            data = self.query(conn, sql, params)
            if "MSdistpublishers" in sql:
                data["columns"] = []
            return data

        with patch.object(rep, "execute_query", query):
            self.assertFalse(state.absent("distribution", instance_name="ERP", allow_drop=True)["result"])
        self.cursor.execute.assert_not_called()

    def test_reuse_settings(self):
        self.stages(3, 3)
        fields = api.info()["item"]["settings"]
        self.assertEqual(api.manage(**fields, test=True)["status"], "noop")
        self.cursor.execute.assert_not_called()

    def test_external_failures_never_reach_returns(self):
        self.connect.side_effect = ValueError(_SECRET)
        for response in (api.info(), state.present("distribution", _PATH, instance_name="ERP")):
            self.assertFalse(response["result"])
            self.assertNotIn(_SECRET, str(response))
        self.connect.side_effect = None
        with patch.object(rep, "execute_query", side_effect=RuntimeError(_SECRET)):
            result = api.manage(working_directory=_PATH, confirm=True)
        self.assertFalse(result["result"])
        self.assertNotIn(_SECRET, str(result))
        self.cursor.execute.assert_not_called()

    def test_mapped_snapshot_drive_never_reaches_filesystem(self):
        self.windows.kernel32.GetDriveTypeW.return_value = 4  # DRIVE_REMOTE
        result = state.present("distribution", _PATH, instance_name="ERP")
        self.assertFalse(result["result"])
        self.inspect.assert_not_called()
        self.connect.assert_not_called()

    def test_junction_stops_before_descending(self):
        self.inspect.return_value = 0x410
        result = state.present("distribution", _PATH + r"\child", instance_name="ERP")
        self.assertFalse(result["result"])
        self.inspect.assert_called_once_with(_PATH)
        self.connect.assert_not_called()

    def test_remote_distributor_link_blocks_probe_even_with_local_status(self):
        self.unsafe_links = [1]
        self.data(3)
        result = api.info()
        self.assertFalse(result["result"])
        sql = " ".join(self.queries).lower()
        for field in ("sys.servers", "repl_distributor", "is_distributor", "data_source"):
            self.assertIn(field, sql)
        self.assertNotIn("sp_get_distributor", sql)

    def test_link_change_blocks_drop_before_rpc(self):
        self.unsafe_links = [0, 1]
        self.stages(1, 1, 0)
        result = state.absent("distribution", instance_name="ERP", allow_drop=True)
        self.assertFalse(result["result"])
        self.cursor.execute.assert_not_called()

    def test_publisher_read_does_not_fetch_credentials(self):
        self.data(3)
        self.assertTrue(api.info()["result"])
        query = self.queries[-1].lower()
        self.assertIn("msdb.dbo.msdistpublishers", query)
        for forbidden in ("password", "login", "*", "sp_helpdistpublisher"):
            self.assertNotIn(forbidden, query)

    def test_non_sql_publisher_is_not_local(self):
        self.data(3, pubs=[dict(_PUB, publisher_type="ORACLE", third_party=1)])
        self.assertFalse(state.present("distribution", _PATH, instance_name="ERP")["result"])
        self.cursor.execute.assert_not_called()

    def test_unknown_sharing_flag_cannot_authorize_drop(self):
        self.data(1, status={"has remote distribution publisher": None})
        self.stages(1, 0)
        result = state.absent("distribution", instance_name="ERP", allow_drop=True)
        self.assertFalse(result["result"])
        self.cursor.execute.assert_not_called()

    def test_same_name_replacement_before_drop(self):
        self.data(2)
        self.data(2, dbs=[dict(_DB, database_id=77)])
        self.stages(1, 1, 0)
        result = state.absent("distribution", instance_name="ERP", allow_drop=True)
        self.assertFalse(result["result"])
        self.cursor.execute.assert_not_called()

    def test_replacement_during_publisher_drop_stops_database_drop(self):
        self.stages(3, 3)
        replaced = dict(_DB, create_date="2026-01-02T00:00:00")
        self.data(2, dbs=[replaced])
        self.data(2, dbs=[replaced])
        self.stages(1, 1, 0)
        result = state.absent("distribution", instance_name="ERP", allow_drop=True)
        self.assertFalse(result["result"])
        self.assertEqual(result["progress"]["completed"], ["sp_dropdistpublisher"])
        self.cursor.execute.assert_called_once()

    def test_drop_readback_cannot_be_a_user_database(self):
        self.stages(2, 2)
        for _ in range(2):
            self.data(1, dbs=[dict(_DB, is_distributor=0)])
        self.data(0, dbs=[dict(_DB, is_distributor=0)])
        result = state.absent("distribution", instance_name="ERP", allow_drop=True)
        self.assertFalse(result["result"])
        self.cursor.execute.assert_called_once()

    def test_distribution_dependencies_block_removal_even_when_not_published(self):
        self.dependencies = 1
        self.stages(2, 2, 1, 1, 0)
        result = state.absent("distribution", instance_name="ERP", allow_drop=True)
        self.assertFalse(result["result"])
        self.cursor.execute.assert_not_called()
        sql = " ".join(self.queries)
        self.assertNotIn("is_subscribed", sql)
        for table in ("MSsubscriptions", "MSmerge_subscriptions", "MSpublications"):
            self.assertIn("[distribution].dbo." + table, sql)

    def test_invalid_profiles_flags_and_conflicting_removal_inputs(self):
        for options in ({"admin_link_profile": False}, {"admin_link_profile": " "},
                        {"admin_link_profile": "erp\n"}, {"allow_drop": 1},
                        {"confirm": "false"}, {"instance_name": r"peer\ERP"},
                        {"ensure": "absent", "allow_drop": True}):
            with self.subTest(options=options):
                result = api.manage(working_directory=_PATH, test=True, **options)
                self.assertFalse(result["result"])
                self.connect.assert_not_called()
        self.inspect.assert_not_called()

    def test_reserved_snapshot_path_never_probed(self):
        result = api.manage(working_directory=r"C:\NUL.txt\foo", test=True)
        self.assertFalse(result["result"])
        self.inspect.assert_not_called()
        self.connect.assert_not_called()

    def test_directory_replaced_before_publisher_change(self):
        self.inspect.side_effect = [0x10, 0x410]
        for _ in range(2):
            self.data(3, pubs=[dict(_PUB, working_directory=r"C:\Old")])
        self.data(3)
        result = state.present("distribution", _PATH, instance_name="ERP")
        self.assertFalse(result["result"])
        self.cursor.execute.assert_not_called()

    def test_lost_link_visibility_stops_management(self):
        self.link_admin = 0
        self.stages(1, 1, 0)
        result = state.absent("distribution", instance_name="ERP", allow_drop=True)
        self.assertFalse(result["result"])
        self.cursor.execute.assert_not_called()
        self.assertNotIn("sp_get_distributor", " ".join(self.queries))

    def test_action_rechecks_link_in_same_batch(self):
        self.stages(1, 1, 0)
        result = state.absent("distribution", instance_name="ERP", allow_drop=True)
        self.assertTrue(result["result"], result)
        sql = self.cursor.execute.call_args.args[0]
        guard, _, _ = sql.partition("sys.sp_dropdistributor")
        self.assertIn("sys.servers", guard)
        self.assertIn("THROW", guard)
        self.assertIn("provider_string", guard)
        self.assertIn("IS_SRVROLEMEMBER", guard)

    def test_deferred_provider_failure_is_not_replayed(self):
        self.stages(0, 0)
        self.cursor.nextset.side_effect = RuntimeError(_SECRET)
        result = state.present("distribution", _PATH, instance_name="ERP", admin_link_profile="erp")
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {})
        self.assertNotIn(_SECRET, str(result))
        self.cursor.execute.assert_called_once()

    def test_failed_readback_preserves_completed_call_only(self):
        self.stages(0, 0)
        self.answers.append(("sp_get_distributor", []))
        result = state.present("distribution", _PATH, instance_name="ERP")
        self.assertFalse(result["result"])
        self.assertEqual(result["progress"]["completed"], ["sp_adddistributor"])
        self.cursor.execute.assert_called_once()

    def test_virtual(self):
        with patch.object(api, "is_windows", return_value=False):
            self.assertFalse(api.__virtual__()[0])
        self.assertEqual(state.__virtual__(), state.__virtualname__)

    def test_confirmation_and_drop_guard(self):
        for result in (api.manage(working_directory=_PATH), api.manage(confirm=1), api.manage(test="yes"),
                       state.absent("ERP"), state.absent("distribution", instance_name="ERP", allow_drop=1)):
            self.assertFalse(result["result"])
        self.connect.assert_not_called()

    def test_directory_and_database_guards(self):
        for path in (None, r"\\other\share", r"C:\data\..\folder", "folder"):
            self.assertFalse(state.present("distribution", path, instance_name="ERP")["result"])
        for name in ("master", "db]no", "tempdb", "a" * 129):
            self.assertFalse(state.present("distribution", _PATH, instance_name="ERP", database=name)["result"])
        self.inspect.side_effect = FileNotFoundError
        self.assertFalse(state.present("distribution", _PATH, instance_name="ERP")["result"])
        self.connect.assert_not_called()

    def test_denied_metadata_reads_and_indeterminate_admin(self):
        for admin, status in ((0, "permission_denied"), (None, "unavailable")):
            with patch.dict(self.caps, is_admin=admin):
                result = api.info()
                self.assertIs(result["result"], False)
                self.assertEqual(result["status"], status)
                self.assertIn("sysadmin", result["error"])
        self.feature = 1
        for category, expected in (("permission_denied", "permission_denied"),
                                   ("replication_not_installed", "unavailable"),
                                   (_SECRET, "unavailable")):
            failure = ODBCError(_SECRET)
            failure.classification = category
            with patch.object(rep, "snapshot", side_effect=failure):
                result = api.manage(working_directory=_PATH, confirm=True)
                self.assertIs(result["result"], False)
                self.assertEqual(result["diagnostic_status"], expected)
                self.assertNotIn(_SECRET, str(result))
        self.cursor.execute.assert_not_called()

    def test_component_probe_requires_definitive_evidence(self):
        for rows, expected in (([], "unavailable"), ([{}, {}], "unavailable"),
                               ([{"installed": None}], "unavailable"),
                               ([{"installed": -1}], "unavailable"),
                               ([{"installed": 0}], "missing_components"),
                               (RuntimeError("(21028) " + _SECRET), "unavailable")):
            with patch.object(rep, "_rows", side_effect=[[self.caps], rows]) as read:
                self.opts["test"] = True
                result = state.present("distribution", _PATH, instance_name="ERP", admin_link_profile="erp")
                self.assertIs(result["result"], False)
                self.assertIn(expected, result["comment"])
                self.assertNotIn(_SECRET, str(result))
                self.assertEqual(read.call_count, 2)
        self.cursor.execute.assert_not_called()

    def test_deferred_permission_error_preserves_progress(self):
        self.stages(0, 0, 1, 1)
        failure = ODBCError(_SECRET)
        failure.classification = "permission_denied"
        self.cursor.nextset.side_effect = [False, failure]
        result = state.present("distribution", _PATH, instance_name="ERP", admin_link_profile="erp")
        self.assertIs(result["result"], False)
        self.assertEqual(result["progress"]["completed"], ["sp_adddistributor"])
        self.assertIn("permission_denied", result["comment"])
        self.assertEqual(result["diagnostic_status"], "permission_denied")
        self.assertEqual(result["progress"]["verified"], ["sp_adddistributor"])
        self.assertIn("sp_adddistributiondb", result["comment"])
        self.assertNotIn(_SECRET, str(result))
        self.assertEqual(self.cursor.execute.call_count, 2)

    def test_capabilities(self):
        for props in (dict(major=10), dict(edition="Web Edition"), dict(engine=4),
                      dict(is_admin=0), dict(registered="renamed")):
            with patch.dict(self.caps, props):
                self.assertFalse(api.info()["result"])
        self.feature = 0
        self.assertIn("components", api.info()["error"])
        self.cursor.execute.assert_not_called()

    def test_preview_apply_and_repeat(self):
        self.opts["test"] = True
        self.data(0)
        preview = state.present("distribution", _PATH, instance_name="ERP", admin_link_profile="erp")
        self.assertIsNone(preview["result"], preview)
        self.cursor.execute.assert_not_called()
        self.opts["test"] = False
        self.stages(0, 0, 1, 1, 2, 2, 3, 3)
        result = state.present("distribution", _PATH, instance_name="ERP", admin_link_profile="erp")
        self.assertTrue(result["result"], result)
        self.assertEqual(result["changes"], preview["changes"])
        self.assertNotIn(_SECRET, str(result))
        calls = self.cursor.execute.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].args[1], (_SERVER, _SECRET))
        for call, action in zip(calls, ("adddistributor", "adddistributiondb", "adddistpublisher")):
            sql, params = call.args
            self.assertIn("sys.sp_" + action, sql)
            self.assertEqual(sql.count("?"), len(params))
            self.assertNotIn(_SECRET, sql)
        self.assertEqual(state.present("distribution", "d:/repldata/", instance_name="ERP")["changes"], {})
        self.assertFalse(self.answers)

    def test_no_profile_uses_sql_generated_secret(self):
        self.stages(0, 0, 1, 1, 2, 2, 3)
        result = state.present("distribution", _PATH, instance_name="ERP")
        self.assertTrue(result["result"], result)
        self.assertNotIn("@password", self.cursor.execute.call_args_list[0].args[0])

    def test_info_never_returns_credentials(self):
        self.data(3, pubs=[dict(_PUB, password=_SECRET, login="private")])
        result = api.info("ERP")
        self.assertTrue(result["item"]["state"]["publisher"], result)
        self.assertNotIn("private", str(result))
        self.assertNotIn("password", str(result))

    def test_only_update_directory(self):
        for _ in range(2):
            self.data(3, pubs=[dict(_PUB, working_directory=r"C:\Old")])
        self.data(3)
        result = state.present("distribution", _PATH, instance_name="ERP")
        self.assertTrue(result["result"], result)
        self.cursor.execute.assert_called_once()
        self.assertIn("sp_changedistpublisher", self.cursor.execute.call_args.args[0])

    def test_ordered_removal_without_force(self):
        self.stages(3, 3, 2, 2, 1, 1, 0, 0)
        result = state.absent("distribution", instance_name="ERP", allow_drop=True)
        self.assertTrue(result["result"], result)
        self.assertEqual(result["progress"]["planned"],
                         ["sp_dropdistpublisher", "sp_dropdistributiondb", "sp_dropdistributor"])
        self.assertEqual(self.cursor.execute.call_args.args[1], (0,))
        self.assertEqual(state.absent("distribution", instance_name="ERP", allow_drop=True)["changes"], {})

    def test_collisions_and_unknown_metadata(self):
        self.data(0, dbs=[dict(_DB, is_distributor=0)])
        self.data(3, dbs=[dict(_DB, state_desc="OFFLINE")])
        self.data(3, dbs=[_DB, dict(_DB, name="another")])
        self.data(3, pubs=[dict(_PUB, security_mode=0)])
        self.assertIn("convert", state.present("distribution", _PATH, instance_name="ERP")["comment"])
        self.assertIn("offline", state.present("distribution", _PATH, instance_name="ERP")["comment"])
        self.answers.pop(0)
        self.assertIn("dedicated", state.present("distribution", _PATH, instance_name="ERP")["comment"])
        self.answers.pop(0)
        self.assertIn("Windows", state.present("distribution", _PATH, instance_name="ERP")["comment"])
        self.cursor.execute.assert_not_called()

    def test_protect_shared_in_use_and_wrong_database(self):
        self.data(3, status={"has remote distribution publisher": 1})
        self.data(3, pubs=[_PUB, dict(_PUB, name="other")])
        self.data(3, dbs=[_DB, dict(_DB, is_published=1, is_distributor=0)])
        for _ in range(3):
            self.assertFalse(state.absent("distribution", instance_name="ERP", allow_drop=True)["result"])
        self.data(3)
        self.assertFalse(state.absent("distribution", instance_name="ERP", database="other", allow_drop=True)["result"])
        self.cursor.execute.assert_not_called()

    def test_remote_distributor_blocked(self):
        self.data(1, status={"distribution server": "SQL02"})
        self.assertIn("remote", state.present("distribution", _PATH, instance_name="ERP")["comment"])
        self.cursor.execute.assert_not_called()

    def test_guard_concurrent_change(self):
        self.stages(0, 1)
        self.assertIn("changed", state.present("distribution", _PATH, instance_name="ERP")["comment"])
        self.cursor.execute.assert_not_called()

    def test_partial_error_and_resume(self):
        self.stages(0, 0, 1, 1)
        self.cursor.execute.side_effect = [None, RuntimeError(_SECRET)]
        result = state.present("distribution", _PATH, instance_name="ERP", admin_link_profile="erp")
        self.assertFalse(result["result"])
        self.assertNotIn(_SECRET, str(result))
        self.assertEqual(result["progress"]["completed"], ["sp_adddistributor"])
        self.cursor.execute.side_effect = None
        self.stages(1, 1, 2, 2, 3)
        self.entry.clear()
        retry = state.present("distribution", _PATH, instance_name="ERP", admin_link_profile="erp")
        self.assertTrue(retry["result"], retry)
        self.assertNotIn("sp_adddistributor", retry["progress"]["planned"])

    def test_reject_unresolved_secret(self):
        self.data(0)
        self.entry["password"] = "sdb://missing"
        self.assertIn("protected", state.present("distribution", _PATH, instance_name="ERP", admin_link_profile="erp")["comment"])
        self.cursor.execute.assert_not_called()


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.connect = self.enterContext(patch.object(api, "connect"))
        self.rows = self.enterContext(patch.object(rep, "_rows"))
        self.status = [{"installed": 0, "distribution server": None}]

    def test_report_skips_untrusted_distributor_probe(self):
        self.rows.side_effect = [
            [{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 1}],
            [{"installed": 1}], [{"name": "erp", "is_distributor": 0}],
        ]
        result = api.report()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["databases"][0]["name"], "erp")
        self.assertNotIn("sp_get_distributor", str(self.rows.call_args_list))
        self.assertIn("sys.servers", self.rows.call_args_list[0].args[1])

    def test_indeterminate_distributor_does_not_claim_configuration(self):
        for installed, server in ((1, None), (0, "peer"), (1, " ")):
            with self.subTest(installed=installed, server=server):
                self.rows.side_effect = [
                    [{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}],
                    [{"installed": installed, "distribution server": server}],
                    [{"installed": 1}], [],
                ]
                result = api.report()
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["distributors"], [])

    def test_empty(self):
        self.rows.side_effect = [[{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}], self.status,
                                 [{"installed": 1}], []]
        report = api.report()
        self.assertEqual(report["status"], "unconfigured")
        self.assertEqual(report["observed_at_utc"], "now")
        self.connect.assert_called_once_with("MSSQLSERVER", {}, 15, "master")

    def test_local_history(self):
        self.rows.side_effect = [
            [{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}],
            [{"installed": 1, "distribution server": _SERVER}], [{"installed": 1}],
            [{"name": "a]b", "is_distributor": 1}], [{"name": "peer"}],
            [{"publication": "orders"}], [{"subscriber_db": "copy"}],
            [dict(runstatus=status, sampled_at="2026-01-01T10:00:00", lag_ms=lag,
                  event_time="2026-01-01T" + stamp if stamp else None)
             for status, stamp, lag in [(2, "09:59:50", 43), (3, "09:44:59", None),
                                        (6, "09:59:40", None), (None, None, None)]], [], [], [],
        ]
        data = api.report()
        self.assertEqual(data["status"], "configured")
        self.assertEqual(data["publishers"][0]["name"], "peer")
        self.assertEqual(data["subscriptions"][0]["subscriber_db"], "copy")
        self.assertEqual(data["publications"][0]["publication"], "orders")
        self.assertEqual([a["outcome"] for a in data["agents"]],
                         ["succeeded", "in_progress", "failed", "unknown"])
        self.assertEqual([a["stale"] for a in data["agents"]], [False, True, False, None])
        self.assertEqual(data["agents"][0]["lag_ms"], 43)
        sql = " ".join(c.args[1] for c in self.rows.call_args_list)
        self.assertIn("[a]]b].dbo.MSdistribution_history", sql)
        self.assertNotIn("peer", sql)
        self.assertNotIn("password", sql.lower())
        self.connect.assert_called_once()

    def test_bad_history(self):
        for bad in (dict(runstatus=2, event_time="bad", sampled_at="bad"), {},
                    dict(runstatus=2, event_time="2026-01-01", sampled_at="2026-01-01T10:00:00"),
                    dict(runstatus=2, event_time="2026-01-01T09:30:00", sampled_at="2026-01-01")):
            self.rows.side_effect = [
                [{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}], self.status,
                [{"installed": 1}], [_DB], [], [{"publication": "orders"}], [], [bad], [], [], [],
            ]
            data = api.report()
            self.assertEqual(data["status"], "partial")
            self.assertTrue(data["publications"])
            self.assertEqual(data["issues"][0]["section"], "distribution")
            self.assertFalse(data["agents"])

    def test_partial(self):
        self.rows.side_effect = [[{"observed_at_utc": "now", "is_admin": 0}],
                                 [{"installed": 1}],
                                 [_DB], PermissionError(_SECRET), [{"publication": "visible"}],
                                 [], [], [], [], []]
        data = api.report()
        self.assertEqual(data["status"], "partial")
        self.assertIn("permission_denied", [i["reason"] for i in data["issues"]])
        self.assertNotIn(_SECRET, str(data))
        self.assertTrue(data["publications"])

    def test_numbers_in_unstructured_errors_are_not_evidence(self):
        self.rows.side_effect = [[{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}], self.status,
                                 RuntimeError("(21028)"), []]
        self.assertEqual(api.report()["status"], "partial")

    def test_remote_and_limit(self):
        self.rows.side_effect = [[{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}],
                                 [{"installed": 1, "distribution server": "peer"}],
                                 [{"installed": 1}], [{"is_distributor": 0}] * 101]
        data = api.report()
        self.assertEqual(data["distributors"], ["peer"])
        self.assertEqual(len(data["databases"]), 100)
        self.assertEqual(data["issues"][0]["reason"], "truncated")
        self.connect.assert_called_once()
