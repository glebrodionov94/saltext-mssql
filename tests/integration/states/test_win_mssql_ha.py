"""Opt-in local SQL Server and WSFC tests. Never restart services or perform a failover."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from saltext.mssql.modules import win_mssql_ha_mod as api
from saltext.mssql.modules import win_mssql_mod as core
from saltext.mssql.states import win_mssql_ag_mod as ag
from saltext.mssql.states import win_mssql_endpoint_mod as endpoint

_INSTANCE = os.environ.get("SALTEXT_MSSQL_HA_TEST_INSTANCE")
_PORT = os.environ.get("SALTEXT_MSSQL_HA_TEST_ENDPOINT_PORT")
_URL = os.environ.get("SALTEXT_MSSQL_HA_TEST_URL")
_GROUP = os.environ.get("SALTEXT_MSSQL_HA_TEST_GROUP")


@unittest.skipUnless(os.name == "nt" and _INSTANCE, "Requires an opted-in Windows test instance")
class HAIntegrationTests(unittest.TestCase):
    def setUp(self):
        for module in (api, core):
            self.enterContext(patch.object(module, "__pillar__", {}, create=True))
        functions = {"win_mssql_ha.manage": api.manage, "win_mssql.wait_for_ag": core.wait_for_ag}
        self.opts = {"test": False}
        for state in (ag, endpoint):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))
        self.name = "SaltHATest_" + uuid4().hex

    def _remove(self, state):
        result = state.absent(self.name, instance_name=_INSTANCE, allow_drop=True)
        self.assertIs(result["result"], True, result)

    def _cycle(self, resource, state, **options):
        info = api.info(resource, self.name, instance_name=_INSTANCE)
        self.assertIs(info["result"], True, info)
        self.assertIs(info["exists"], False)
        self.opts["test"] = True
        preview = state.present(self.name, instance_name=_INSTANCE, settings=options)
        self.assertIsNone(preview["result"], preview)
        self.assertFalse(api.info(resource, self.name, instance_name=_INSTANCE)["exists"])
        self.opts["test"] = False
        self.addCleanup(self._remove, state)
        result = state.present(self.name, instance_name=_INSTANCE, settings=options)
        self.assertIs(result["result"], True, result)
        self.assertTrue(result["changes"])
        repeat = state.present(self.name, instance_name=_INSTANCE, settings=options)
        self.assertIs(repeat["result"], True, repeat)
        self.assertEqual(repeat["changes"], {})

    def test_always_on_inspection(self):
        status = core.always_on(_INSTANCE)
        self.assertIs(status["result"], True, status)
        status = status["item"]["state"]
        self.assertEqual(status["restart_required"], status["configured"] != status["active"])

    @unittest.skipUnless(_PORT, "Requires an unused port and no existing mirroring endpoint")
    def test_stopped_endpoint(self):
        self._cycle("endpoint", endpoint, port=int(_PORT), state="STOPPED")
        info = api.info("endpoint", self.name, instance_name=_INSTANCE)
        self.assertEqual(info["item"]["state"]["state"], "STOPPED")

    @unittest.skipUnless(_URL, "Requires a dedicated WSFC host and existing running endpoint")
    def test_empty_group(self):
        self._cycle("group", ag, endpoint_url=_URL, failure_condition_level=3)
        ready = ag.ready(self.name, instance_name=_INSTANCE, role="PRIMARY", retry_count=10)
        self.assertIs(ready["result"], True, ready)
        updated = ag.present(self.name, instance_name=_INSTANCE, settings=dict(failure_condition_level=4))
        self.assertIs(updated["result"], True, updated)
        self.assertEqual(updated["changes"]["failure_condition_level"]["new"], 4)

    @unittest.skipUnless(_GROUP, "Specify a group for read-only topology checks")
    def test_existing_topology_read_only(self):
        status = core.wait_for_ag(_GROUP, _INSTANCE, retry_count=1)
        self.assertIs(status["result"], True, status)
        info = api.info("group", _GROUP, instance_name=_INSTANCE)
        self.assertTrue(info["exists"], info)
        for resource in ("replica", "database", "listener"):
            name = os.environ.get("SALTEXT_MSSQL_HA_TEST_" + resource.upper())
            if name:
                item = api.info(resource, name, group=_GROUP, instance_name=_INSTANCE)
                self.assertIs(item["result"], True, item)
                self.assertTrue(item["exists"], item)
