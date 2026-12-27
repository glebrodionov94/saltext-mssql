"""Read-only inventory contracts and constant query counts."""

import sqlite3
import unittest
from unittest.mock import MagicMock, patch

from saltext.mssql.modules import win_mssql_mod as api
from saltext.mssql.states import win_mssql_database_mod as state


class DatabaseInventoryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.connect = self.enterContext(patch.object(api, "connect"))
        self.queries = []

    def catalog(self, count=2):
        # Exercise the actual SELECT and join against a small catalog fixture.
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.create_function("SUSER_SNAME", 1, lambda sid: "owner" if sid else None)
        db.executescript("""
            ATTACH DATABASE ':memory:' AS sys;
            CREATE TABLE sys.databases(
                database_id INTEGER PRIMARY KEY, name TEXT, state_desc TEXT,
                recovery_model_desc TEXT, compatibility_level INTEGER, collation_name TEXT,
                user_access_desc TEXT, is_read_only INTEGER, create_date TEXT, owner_sid INTEGER);
            CREATE TABLE sys.master_files(
                database_id INTEGER, file_id INTEGER, name TEXT, type_desc TEXT,
                physical_name TEXT, size INTEGER, growth INTEGER, is_percent_growth INTEGER);
        """)
        db.executemany("INSERT INTO sys.databases(database_id, name, owner_sid) VALUES (?, ?, ?)",
                       ((i, f"db{i:04d}", 1) for i in range(1, count + 1)))
        db.executemany("INSERT INTO sys.master_files VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ((i, fid, f"f{fid}", kind, f"{i}-{fid}", 128 * fid, 64, 0)
                        for i in range(1, count + 1) for fid, kind in [(2, "LOG"), (1, "ROWS")]))
        self.connect.return_value = db
        db.set_trace_callback(self.queries.append)
        return db

    def test_bulk_read_is_one_statement_at_scale(self):
        self.catalog(1000)
        result = api.database_list("ERP", detailed=True)
        self.assertTrue(result["result"], result)
        self.connect.assert_called_once_with("ERP", {}, 5, "master")
        self.assertEqual(len(self.queries), 1)
        self.assertEqual(len(result["databases"]), 1000)
        for i, item in enumerate(result["databases"], 1):
            self.assertEqual(item["name"], f"db{i:04d}")
            self.assertEqual(item["owner"], "owner")
            self.assertNotIn("database_id", item)
            self.assertEqual([f["physical_name"] for f in item["files"]], [f"{i}-1", f"{i}-2"])
            self.assertNotIn("file_id", item["files"][0])

    def test_default_list_stays_lightweight(self):
        self.catalog()
        result = api.database_list()
        self.assertEqual(len(self.queries), 1)
        self.assertNotIn("master_files", self.queries[0])
        self.assertNotIn("files", result["databases"][0])
        self.assertNotIn("owner", result["databases"][0])

    def test_invisible_files_and_orphans(self):
        db = self.catalog()
        db.execute("UPDATE sys.master_files SET database_id=99 WHERE database_id=1")
        items = api.database_list(detailed=True)["databases"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["files"], [])
        self.assertEqual(len(items[1]["files"]), 2)

    def test_empty_catalog(self):
        self.catalog(0)
        self.assertEqual(api.database_list(detailed=True)["databases"], [])

    def test_info_preserves_result_shape_and_handles_large_files(self):
        db = self.catalog()
        db.execute("UPDATE sys.master_files SET size=536870912 WHERE file_id=1")
        self.queries.clear()
        info = api.database_info("db0002")
        self.assertTrue(info["exists"])
        self.assertEqual(info["database"]["name"], "db0002")
        self.assertNotIn("files", info["database"])
        self.assertEqual(info["files"][0]["size_mb"], 4194304)
        self.assertEqual(info["files"][0]["physical_name"], "2-1")
        self.assertEqual(len(self.queries), 1)
        self.connect.assert_called_once()

    def test_missing_database_is_bound_by_name(self):
        self.catalog()
        name = "O'Brien"
        self.assertEqual(api.database_info(name), {
            "result": True, "instance_name": "MSSQLSERVER", "name": name, "exists": False,
        })
        self.assertEqual(len(self.queries), 1)

    def test_states_skip_file_catalog(self):
        self.enterContext(patch.object(state, "__salt__", {
            "win_mssql.database_info": api.database_info,
        }, create=True))
        self.enterContext(patch.object(state, "__opts__", {"test": True}, create=True))
        self.catalog()
        self.assertTrue(state.present("db0001", owner="owner")["result"])
        self.catalog()
        self.assertIsNone(state.absent("db0001", allow_drop=True)["result"])
        self.assertEqual(len(self.queries), 2)
        self.assertNotIn("master_files", "".join(self.queries))

    def test_invalid_args_never_open_connection(self):
        self.enterContext(self.assertLogs(api.log, level="WARNING"))
        for result in (api.database_list(detailed="False"), api.database_info(None),
                       api.database_info("ERP", include_files=1)):
            self.assertFalse(result["result"])
        self.connect.assert_not_called()

    def test_read_failure_closes_resources_without_partial_results(self):
        self.enterContext(self.assertLogs(api.log, level="WARNING"))
        cursor = self.connect.return_value.cursor.return_value
        cursor.description = [("name",)]
        cursor.__iter__.side_effect = RuntimeError("read failed")
        result = api.database_list(detailed=True)
        self.assertFalse(result["result"])
        self.assertEqual(result["error"], "read failed")
        self.assertNotIn("databases", result)
        cursor.close.assert_called_once()
        self.connect.return_value.close.assert_called_once()


class InstanceInventoryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.enterContext(patch("saltext.mssql.utils._connection.require_windows"))
        self.enterContext(patch("saltext.mssql.utils._discovery.require_windows"))
        self.discovery = self.enterContext(patch.object(api, "discover_instances"))
        self.discovery.return_value = [{"name": name} for name in ("SQL01", "SQL02", "SQL03")]
        self.odbc = MagicMock()
        self.odbc.drivers.return_value = ["ODBC Driver 18 for SQL Server"]
        self.enterContext(patch.dict("sys.modules", {"pyodbc": self.odbc}))

    def test_driver_scan_once_per_call_and_connection_per_instance(self):
        def probe(*args, **kwargs):
            conn = MagicMock()
            cursor = conn.cursor.return_value
            cursor.description = [("edition",)]
            cursor.__iter__.return_value = [("Developer",)]
            return conn

        conns = [probe() for _ in range(3)]
        self.odbc.connect.side_effect = conns
        result = api.inventory()
        self.assertEqual([x["server_info"]["edition"] for x in result["instances"]], ["Developer"] * 3)
        self.odbc.drivers.assert_called_once()
        for conn in conns:
            self.assertEqual(conn.timeout, 5)
            conn.cursor.return_value.execute.assert_called_once()
            conn.close.assert_called_once()

    def test_parallel_probes_preserve_order_and_isolate_errors(self):
        self.enterContext(self.assertLogs(api.log, level="WARNING"))
        from threading import Barrier

        barrier = Barrier(2, timeout=5)

        def probe(connection_string, **kwargs):
            if "SQL03" not in connection_string:
                barrier.wait()
            if "SQL01" in connection_string:
                raise RuntimeError("offline")
            conn = MagicMock()
            cursor = conn.cursor.return_value
            cursor.description = [("edition",)]
            cursor.__iter__.return_value = [("Standard",)]
            return conn

        self.odbc.connect.side_effect = probe
        items = api.inventory(max_workers=2)["instances"]
        self.assertEqual([x["name"] for x in items], ["SQL01", "SQL02", "SQL03"])
        self.assertEqual(items[0]["error"], "SQL Server metadata probe unavailable")
        self.assertEqual(items[1]["server_info"], {"edition": "Standard"})
        self.assertIsNone(items[2]["error"])

    def test_small_inventories_do_not_create_workers(self):
        self.enterContext(self.assertLogs(api.log, level="WARNING"))
        with patch.object(api, "ThreadPoolExecutor") as pool:
            self.odbc.connect.side_effect = RuntimeError("offline")
            self.assertEqual(len(api.inventory(max_workers=1)["instances"]), 3)
            self.discovery.return_value = [{"name": "ERP"}]
            self.assertEqual(len(api.inventory()["instances"]), 1)
            self.discovery.return_value = []
            self.assertEqual(api.inventory()["instances"], [])
            pool.assert_not_called()

    def test_invalid_concurrency_rejected_before_discovery(self):
        for value in (0, 5, True, 1.5):
            self.assertFalse(api.inventory(max_workers=value)["result"])
        self.discovery.assert_not_called()

    def test_protocol_discovery_only_runs_once(self):
        from saltext.mssql.modules import win_mssql_windows_mod as windows

        registry = MagicMock()
        registry.QueryValueEx.return_value = (1, 0)
        self.enterContext(patch.dict("sys.modules", {"winreg": registry}))
        self.enterContext(patch.object(windows, "require_windows"))
        with patch.object(windows, "discover_instances") as discover:
            discover.return_value = [{"name": "ERP", "instance_id": "MSSQL16.ERP"}]
            result = windows.protocol_info("ERP")
            self.assertTrue(result["result"], result)
            self.assertEqual(set(result["protocols"]), {"tcp", "named_pipes", "shared_memory"})
            discover.assert_called_once()
