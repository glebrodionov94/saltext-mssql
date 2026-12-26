"""Read-only comparison against an opted-in, stable Windows SQL instance."""

import os
import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_mod as api


_INSTANCE = os.environ.get("SALTEXT_MSSQL_INVENTORY_TEST_INSTANCE")


@unittest.skipUnless(os.name == "nt" and _INSTANCE, "Requires a local Windows SQL test instance")
class DatabaseInventoryTests(unittest.TestCase):
    def test_catalog_matches_single_database(self):
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        summary = api.database_list(_INSTANCE)
        detailed = api.database_list(_INSTANCE, detailed=True)
        single = api.database_info("master", _INSTANCE)
        for response in (summary, detailed, single):
            self.assertTrue(response["result"], response.get("error"))
        items = detailed["databases"]
        self.assertEqual([item["name"] for item in summary["databases"]],
                         [item["name"] for item in items])
        master = next(item for item in items if item["name"] == "master")
        self.assertEqual(master, {**single["database"], "files": single["files"]})
        self.assertTrue(any(f["file_type"] == "ROWS" for f in master["files"]))
