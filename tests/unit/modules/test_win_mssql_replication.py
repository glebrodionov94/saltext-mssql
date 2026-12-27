"""Local replication lifecycle with SQL catalog snapshots and ODBC boundaries."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_replication_mod as api
from saltext.mssql.states import win_mssql_replication_mod as state
from saltext.mssql.utils import _replication as rep

_PATH = r"D:\ReplData"
_SERVER = r"SQL01\ERP"
_SECRET = "private-'link"
_DB = dict(name="distribution", database_id=9, is_distributor=1, state_desc="ONLINE",
           is_published=0, is_merge_published=0, is_subscribed=0, source_database_id=None, target=1)
_PUB = dict(name=_SERVER, distribution_db="distribution", security_mode=1,
            working_directory=_PATH, password=_SECRET, login="private")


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
        self.isdir = self.enterContext(patch.object(rep.os.path, "isdir", return_value=True))
        self.enterContext(patch.object(rep, "execute_query", self.query))
        self.caps = dict(server_name=_SERVER, registered=_SERVER, engine=3, edition="Developer",
                         major=16, is_admin=1)
        self.feature = 1
        self.answers = []

    def data(self, stage, *, status=None, dbs=None, pubs=None):
        # 0 empty, 1 distributor, 2 database, 3 publisher.
        row = {"installed": int(stage > 0), "distribution server": _SERVER if stage else None,
               "distribution db installed": int(stage >= 2), "has remote distribution publisher": 0}
        row.update(status or {})
        self.answers.append(("sp_get_distributor", [row]))
        self.answers.append(("sys.databases", dbs if dbs is not None else ([_DB] if stage >= 2 else [])))
        if stage >= 2:
            self.answers.append(("sp_helpdistpublisher", pubs if pubs is not None else ([_PUB] if stage == 3 else [])))

    def query(self, conn, sql, params):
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

    def test_virtual(self):
        with patch.object(api, "is_windows", return_value=False):
            self.assertFalse(api.__virtual__()[0])
        self.assertEqual(state.__virtual__(), state.__virtualname__)

    def test_confirmation_and_drop_guard(self):
        for result in (api.manage(working_directory=_PATH), api.manage(confirm=1), api.manage(test="yes"),
                       state.absent("ERP"), state.absent("ERP", allow_drop=1)):
            self.assertFalse(result["result"])
        self.connect.assert_not_called()

    def test_directory_and_database_guards(self):
        for path in (None, r"\\other\share", r"C:\data\..\folder", "folder"):
            self.assertFalse(state.present("ERP", path)["result"])
        for name in ("master", "db]no", "tempdb", "a" * 129):
            self.assertFalse(state.present("ERP", _PATH, database=name)["result"])
        self.isdir.return_value = False
        self.assertFalse(state.present("ERP", _PATH)["result"])
        self.connect.assert_not_called()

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
        preview = state.present("ERP", _PATH, admin_link_profile="erp")
        self.assertIsNone(preview["result"], preview)
        self.cursor.execute.assert_not_called()
        self.opts["test"] = False
        self.stages(0, 0, 1, 1, 2, 2, 3, 3)
        result = state.present("ERP", _PATH, admin_link_profile="erp")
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
        self.assertEqual(state.present("ERP", "d:/repldata/")["changes"], {})
        self.assertFalse(self.answers)

    def test_no_profile_uses_sql_generated_secret(self):
        self.stages(0, 0, 1, 1, 2, 2, 3)
        result = state.present("ERP", _PATH)
        self.assertTrue(result["result"], result)
        self.assertNotIn("@password", self.cursor.execute.call_args_list[0].args[0])

    def test_info_never_returns_credentials(self):
        self.data(3)
        result = api.info("ERP")
        self.assertTrue(result["publisher"], result)
        self.assertNotIn("private", str(result))
        self.assertNotIn("password", str(result))

    def test_only_update_directory(self):
        for _ in range(2):
            self.data(3, pubs=[dict(_PUB, working_directory=r"C:\Old")])
        self.data(3)
        result = state.present("ERP", _PATH)
        self.assertTrue(result["result"], result)
        self.cursor.execute.assert_called_once()
        self.assertIn("sp_changedistpublisher", self.cursor.execute.call_args.args[0])

    def test_ordered_removal_without_force(self):
        self.stages(3, 3, 2, 2, 1, 1, 0, 0)
        result = state.absent("ERP", allow_drop=True)
        self.assertTrue(result["result"], result)
        self.assertEqual(result["changes"]["procedures"],
                         ["sp_dropdistpublisher", "sp_dropdistributiondb", "sp_dropdistributor"])
        self.assertEqual(self.cursor.execute.call_args.args[1], (0,))
        self.assertEqual(state.absent("ERP", allow_drop=True)["changes"], {})

    def test_collisions_and_unknown_metadata(self):
        self.data(0, dbs=[dict(_DB, is_distributor=0)])
        self.data(3, dbs=[dict(_DB, state_desc="OFFLINE")])
        self.data(3, dbs=[_DB, dict(_DB, name="another")])
        self.data(3, pubs=[dict(_PUB, security_mode=0)])
        self.assertIn("convert", state.present("ERP", _PATH)["comment"])
        self.assertIn("offline", state.present("ERP", _PATH)["comment"])
        self.answers.pop(0)
        self.assertIn("dedicated", state.present("ERP", _PATH)["comment"])
        self.answers.pop(0)
        self.assertIn("Windows", state.present("ERP", _PATH)["comment"])
        self.cursor.execute.assert_not_called()

    def test_protect_shared_in_use_and_wrong_database(self):
        self.data(3, status={"has remote distribution publisher": 1})
        self.data(3, pubs=[_PUB, dict(_PUB, name="other")])
        self.data(3, dbs=[_DB, dict(_DB, is_published=1, is_distributor=0)])
        for _ in range(3):
            self.assertFalse(state.absent("ERP", allow_drop=True)["result"])
        self.data(3)
        self.assertFalse(state.absent("ERP", database="other", allow_drop=True)["result"])
        self.cursor.execute.assert_not_called()

    def test_remote_distributor_blocked(self):
        self.data(1, status={"distribution server": "SQL02"})
        self.assertIn("remote", state.present("ERP", _PATH)["comment"])
        self.cursor.execute.assert_not_called()

    def test_guard_concurrent_change(self):
        self.stages(0, 1)
        self.assertIn("changed", state.present("ERP", _PATH)["comment"])
        self.cursor.execute.assert_not_called()

    def test_partial_error_and_resume(self):
        self.stages(0, 0, 1, 1)
        self.cursor.execute.side_effect = [None, RuntimeError(_SECRET)]
        result = state.present("ERP", _PATH, admin_link_profile="erp")
        self.assertFalse(result["result"])
        self.assertNotIn(_SECRET, str(result))
        self.assertEqual(result["changes"], {"completed": ["sp_adddistributor"]})
        self.cursor.execute.side_effect = None
        self.stages(1, 1, 2, 2, 3)
        self.entry.clear()
        retry = state.present("ERP", _PATH, admin_link_profile="erp")
        self.assertTrue(retry["result"], retry)
        self.assertNotIn("sp_adddistributor", retry["changes"]["procedures"])

    def test_reject_unresolved_secret(self):
        self.data(0)
        self.entry["password"] = "sdb://missing"
        self.assertIn("protected", state.present("ERP", _PATH, admin_link_profile="erp")["comment"])
        self.cursor.execute.assert_not_called()


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.connect = self.enterContext(patch.object(api, "connect"))
        self.rows = self.enterContext(patch.object(rep, "_rows"))
        self.status = [{"installed": 0, "distribution server": None}]

    def test_empty(self):
        self.rows.side_effect = [[{"observed_at_utc": "now", "is_admin": 1}], self.status,
                                 [{"installed": 1}], []]
        report = api.report()
        self.assertEqual(report["status"], "unconfigured")
        self.assertEqual(report["observed_at_utc"], "now")
        self.connect.assert_called_once_with("MSSQLSERVER", {}, 15, "master")

    def test_local_history(self):
        self.rows.side_effect = [
            [{"observed_at_utc": "now", "is_admin": 1}],
            [{"installed": 1, "distribution server": _SERVER}], [{"installed": 1}],
            [{"name": "a]b", "is_distributor": 1}], [{"name": "peer"}],
            [{"publication": "orders"}], [{"subscriber_db": "copy"}],
            [{"runstatus": 2, "age_seconds": 10, "lag_ms": 43},
             {"runstatus": 3, "age_seconds": 901, "lag_ms": None},
             {"runstatus": 6, "age_seconds": 20, "lag_ms": None},
             {"runstatus": None, "age_seconds": None, "lag_ms": None}], [], [], [],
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

    def test_partial(self):
        self.rows.side_effect = [[{"observed_at_utc": "now", "is_admin": 0}],
                                 PermissionError(_SECRET), [{"installed": 1}],
                                 [_DB], PermissionError(_SECRET), [{"publication": "visible"}],
                                 [], [], [], [], []]
        data = api.report()
        self.assertEqual(data["status"], "partial")
        self.assertIn("permission_denied", [i["reason"] for i in data["issues"]])
        self.assertNotIn(_SECRET, str(data))
        self.assertTrue(data["publications"])

    def test_numbers_in_unstructured_errors_are_not_evidence(self):
        self.rows.side_effect = [[{"observed_at_utc": "now", "is_admin": 1}], self.status,
                                 RuntimeError("(21028)"), []]
        self.assertEqual(api.report()["status"], "partial")

    def test_remote_and_limit(self):
        self.rows.side_effect = [[{"observed_at_utc": "now", "is_admin": 1}],
                                 [{"installed": 1, "distribution server": "peer"}],
                                 [{"installed": 1}], [{"is_distributor": 0}] * 101]
        data = api.report()
        self.assertEqual(data["distributors"], ["peer"])
        self.assertEqual(len(data["databases"]), 100)
        self.assertEqual(data["issues"][0]["reason"], "truncated")
        self.connect.assert_called_once()
