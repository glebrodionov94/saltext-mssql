"""Offline contracts for the local replication catalog report."""

import unittest
from unittest.mock import patch

from saltext.mssql.utils import _replication as rep


class ReplicationCatalogTests(unittest.TestCase):
    def test_delivery_latency_uses_each_history_tables_millisecond_field(self):
        for kind, field in (("distribution", "current_delivery_latency"),
                            ("logreader", "delivery_latency"),
                            ("snapshot", "NULL"), ("merge", "NULL")):
            with self.subTest(kind=kind):
                sql = rep._agent_sql("[dist]", kind)
                self.assertIn(f", {field} AS lag_ms", sql)
                self.assertIn("OUTER APPLY", sql)

    def test_hidden_distributor_metadata_preserves_other_observations(self):
        rows = [
            [{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}],
            [{"installed": None, "distribution server": None}],
            [{"installed": 1}],
            [{"name": "erp", "is_distributor": 0}],
        ]
        with patch.object(rep, "_rows", side_effect=rows):
            report = rep.report(None)
        self.assertEqual(report["status"], "partial")
        self.assertIn({"section": "distributor", "database": None, "reason": "unavailable"},
                      report["issues"])
        self.assertEqual(report["databases"][0]["name"], "erp")

    def test_unused_sys_databases_flag_cannot_rule_out_subscriptions(self):
        rows = [
            [{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}],
            [{"installed": 0, "distribution server": None}],
            [{"installed": 1}], [],
        ]
        with patch.object(rep, "_rows", side_effect=rows) as read:
            rep.report(None)
        sql = read.call_args.args[1]
        self.assertIn("CAST(NULL AS bit) AS is_subscribed", sql)
        self.assertNotIn("is_subscribed", sql.split("WHERE")[1])

    def test_age_uses_server_clock_and_exact_stale_boundary(self):
        samples = [
            ("2026-01-01T12:00:00.500000", False),
            ("2026-01-01T12:00:00.497000", True),
            ("2026-01-01T12:15:00.503000", None),
            ("1900-01-01T00:00:00", True),
            (None, None),
        ]
        agents = [dict(event_time=event, sampled_at="2026-01-01T12:15:00.500000",
                       runstatus=2, lag_ms=35) for event, _ in samples]
        rows = [
            [{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}],
            [{"installed": 1, "distribution server": "local"}],
            [{"installed": 1}], [{"name": "dist", "is_distributor": 1}],
            [], [], [], agents, [], [], [],
        ]
        with patch.object(rep, "_rows", side_effect=rows) as read:
            data = rep.report(None)["agents"]
        self.assertEqual([a["stale"] for a in data], [stale for _, stale in samples])
        self.assertEqual(data[0]["age_seconds"], 900)
        self.assertGreater(data[3]["age_seconds"], 2**31)
        self.assertIsNone(data[4]["age_seconds"])
        self.assertNotIn("sampled_at", data[0])
        self.assertIn("GETDATE() AS sampled_at", read.call_args.args[1])
