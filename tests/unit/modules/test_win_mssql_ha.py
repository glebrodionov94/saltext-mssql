"""SQL Server HA tests covering the execution and state interfaces together."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_ha_mod as api
from saltext.mssql.modules import win_mssql_mod as core
from saltext.mssql.states import win_mssql_ag_database_mod as database
from saltext.mssql.states import win_mssql_ag_listener_mod as listener
from saltext.mssql.states import win_mssql_ag_mod as ag
from saltext.mssql.states import win_mssql_ag_replica_mod as replica
from saltext.mssql.states import win_mssql_always_on_mod as service
from saltext.mssql.states import win_mssql_endpoint_mod as endpoint
from saltext.mssql.utils import _ha
from saltext.mssql.utils import _ha_service


def _group(**overrides):
    return {
        "group_id": "group-id",
        "name": "AG",
        "local_role": "PRIMARY",
        "basic_features": 0,
        "is_distributed": 0,
        "is_contained": 0,
        "cluster_type": 0,
        "failure_condition_level": 3,
        "health_check_timeout": 30000,
        "backup_preference": "SECONDARY",
        **overrides,
    }


def _replica(**overrides):
    return {
        "name": "SQL02", "replica_id": "replica-id",
        "endpoint_url": "TCP://sql02.test:5022",
        "availability_mode": "SYNCHRONOUS_COMMIT",
        "failover_mode": "MANUAL",
        "backup_priority": 50,
        "seeding_mode": "MANUAL",
        **overrides,
    }


def _endpoint(**overrides):
    return {
        "name": "HADR",
        "endpoint_type": "DATABASE_MIRRORING",
        "endpoint_id": 65536,
        "owner": "sa", "forwarding": None, "forwarding_size": None,
        "mirroring_role": "ALL",
        "in_use": 0,
        "state": "STARTED",
        "port": 5022,
        "ip_address": None,
        **overrides,
    }


def _db(**overrides):
    return {
        "database_id": 7, "create_date": "2025-01-01T00:00:00",
        "state_desc": "ONLINE",
        "recovery_model_desc": "FULL",
        "is_read_only": 0,
        "is_auto_close_on": 0,
        "group_database_id": None,
        "source_database_id": None,
        **overrides,
    }


def _member(joined=1):
    return dict(joined=joined, database_name="ERP", database_id=7,
                create_date="2025-01-01T00:00:00", group_database_id="member-id")


def _listener(**overrides):
    return {"listener_id": "L", "dns_name": "ag-sql", "port": 1433, "is_conformant": 1, **overrides}


def _address(ip):
    return {"ip_address": ip, "ip_subnet_mask": "255.255.255.0", "is_dhcp": False}


_LOCAL = _replica(name="SQL01", endpoint_url="TCP://sql01.test:5022")
_SECONDARY = _group(local_role="SECONDARY")
_CLUSTER = {"group_id": "group-id"}
_URL = "TCP://sql01.test:5022"


class HATests(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(api, "connect"))
        self.enterContext(patch.object(core, "connect", self.connect))
        for module in (api, core):
            self.enterContext(patch.object(module, "__pillar__", {}, create=True))
        self.conn = self.connect.return_value
        self.cursor = self.conn.cursor.return_value
        self.cursor.nextset.return_value = False
        self.sleep = self.enterContext(patch.object(api.time, "sleep"))
        self.enterContext(patch.object(_ha, "execute_query", self.query))
        self.wmi = self.enterContext(patch.object(_ha_service, "setting"))
        self.opts = {"test": False}
        self.modules = (endpoint, ag, replica, database, listener, service)
        functions = {
            "win_mssql_ha.manage": api.manage,
            "win_mssql.always_on": core.always_on,
            "win_mssql.wait_for_ag": core.wait_for_ag,
        }
        for state in self.modules:
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))
        self.caps = dict(
            major=16, engine=3, edition="Developer Edition", hadr=1, fci=0,
            instance_name="MSSQLSERVER", server_name="SQL01", is_admin=1, metadata=1,
            server_state=1, create_endpoint=1, alter_endpoint=1, alter_ag=1, alter_db=1,
        )
        self.quorum = True
        self.answers = []
        self.reads = []

    def query(self, conn, sql, params=()):
        data = self.answer(conn, sql, params)
        if data["rows"]:
            data["columns"] = list(data["rows"][0])
        else:
            schemas = {
                "FROM sys.dm_hadr_cluster": {"cluster_name": "WSFC"},
                "FROM sys.availability_groups_cluster": _CLUSTER,
                "FROM sys.availability_groups g": _group(),
                "FROM sys.availability_replicas r": _replica(),
                "FROM sys.availability_databases_cluster d": _member(),
                "FROM sys.availability_group_listeners l": _listener(),
                "FROM sys.endpoints e": _endpoint(),
            }
            data["columns"] = next((list(row) for key, row in schemas.items() if key in sql), ["name"])
        return data

    def answer(self, conn, sql, params=()):
        self.assertIs(conn, self.conn)
        self.assertEqual(sql.count("?"), len(params))
        self.reads.append((sql, params))
        if "SERVERPROPERTY" in sql:
            return {"rows": [self.caps.copy()]}
        if "dm_hadr_cluster " in sql:
            return {"rows": [{"cluster_name": "WSFC"}] if self.quorum else []}
        answer = self.answers.pop(0)
        if isinstance(answer, list):
            return {"rows": answer}
        return {"rows": [] if answer is None else [answer.copy()]}

    def sql(self):
        return [call.args[0] for call in self.cursor.execute.call_args_list]

    def ddl(self):
        for sql in self.sql():
            self.assertIn("THROW 51000", sql)
            self.assertIn("group-id", sql)
        return [sql.splitlines()[-1] for sql in self.sql()]

    def success(self, result):
        self.assertIs(result["result"], True, result)
        self.assertFalse(self.answers, self.answers)

    def test_budget_and_projection(self):
        self.opts["test"] = True
        self.answers = [_CLUSTER]
        for count in (False, 0, "1", 3601):
            self.assertIs(ag.ready("AG", retry_count=count)["result"], False)
        self.connect.assert_not_called()
        for active in (False, True):
            self.caps["hadr"] = int(active)
            self.wmi.return_value = dict(configured=active, admin=True, cluster=True)
            self.answers = [None] if active else []
            result = service.managed("activation", not active, True)
            self.assertIs(result["restart_required"], False)
            self.assertIs(result["restart_required_after"], True)

    def test_secret_and_invalid_test(self):
        self.connect.side_effect = ValueError("marker-42")
        for call in (api.info("group", "AG"), ag.present("AG"), ag.ready("AG"),
                     service.managed("activation")):
            self.assertNotIn("marker-42", str(call))
        self.connect.reset_mock()
        self.opts["test"] = 0
        ag.present("AG")
        self.connect.assert_not_called()

    def test_missing_result_set(self):
        for columns in ([], ["name", "name"], ["wrong"]):
            with patch.object(_ha, "execute_query", return_value=dict(columns=columns, rows=[])):
                with self.assertRaises(ValueError):
                    core._availability.cluster_group(self.conn, "AG")

    def test_same_role_replacement(self):
        self.answers = [_group(), _group(group_id="different"), None, None]
        self.assertFalse(ag.absent("AG", allow_drop=True)["result"])
        self.cursor.execute.assert_not_called()
        self.answers = [_group(), _replica(), _group(), _replica(replica_id="different")]
        self.assertFalse(replica.present("SQL02", "AG", settings=dict(backup_priority=30))["result"])
        self.cursor.execute.assert_not_called()

    def test_join_and_readback_identity(self):
        self.answers = [None, _CLUSTER, None, dict(group_id="different")]
        self.assertFalse(ag.joined("AG")["result"])
        self.cursor.execute.assert_not_called()
        self.answers = [_group(), _replica()] * 2 + [
            _group(), _replica(replica_id="different", backup_priority=30)]
        result = replica.present("SQL02", "AG", settings=dict(backup_priority=30))
        self.assertFalse(result["result"])
        self.assertEqual(result["progress"]["verified"], [])
        self.cursor.execute.assert_called_once()
        self.assertIn("replica-id", self.sql()[0])

    def test_lost_description_after_drop(self):
        self.answers = [_group(), _group()]

        def query(conn, sql, params):
            if self.cursor.execute.called:
                return dict(rows=[], columns=[])
            return self.query(conn, sql, params)

        with patch.object(_ha, "execute_query", query):
            result = ag.absent("AG", allow_drop=True)
        self.assertFalse(result["result"])
        self.assertEqual(result["progress"]["completed"], [1])
        self.assertEqual(result["progress"]["verified"], [])
        self.cursor.execute.assert_called_once()

    def test_marker_in_state_provider(self):
        from saltext.mssql.states import win_mssql_endpoint_permission_mod as permission
        from unittest.mock import Mock

        provider = Mock(side_effect=RuntimeError("marker-42"))
        for module, key, call, args in (
                (ag, "win_mssql.wait_for_ag", ag.ready, ("AG",)),
                (ag, "win_mssql_ha.manage", ag.present, ("AG",)),
                (service, "win_mssql.always_on", service.managed, ("MSSQLSERVER",)),
                (permission, "win_mssql_permission.manage", permission.present, ("HADR", "user"))):
            with patch.object(module, "__opts__", self.opts, create=True), patch.object(
                    module, "__salt__", {key: provider}, create=True):
                result = call(*args)
                self.assertIs(result["result"], False)
                self.assertNotIn("marker-42", str(result))
        self.assertEqual(provider.call_count, 4)

    def test_missing_local_id_on_create_readback(self):
        self.answers = [None, None, {"port": 5022}] * 2 + [
            _group(group_id=None), _LOCAL, {"port": 5022}]
        self.assertFalse(ag.present("AG", settings=dict(endpoint_url=_URL))["result"])
        self.cursor.execute.assert_called_once()

    def test_listener_address_loss(self):
        before = [_listener(), [_address("10.2.0.4")], _group()]
        after = [_listener(port=1444), [_address("10.3.0.4")], _group()]
        for options in (dict(port=1444), dict(addresses=["10.3.0.4/24"])):
            self.answers = before * 2 + after * 6
            result = api.manage("listener", "ag-sql", "AG", options, confirm=True)
            self.assertFalse(result["result"])
            self.assertEqual(result["error"]["stage"], "readback")
            self.assertEqual(result["progress"]["completed"], [1])
            self.assertEqual(result["progress"]["verified"], [])

    def test_ha_settings(self):
        self.caps["major"] = 12
        self.answers = [_group(), _LOCAL, _group(), _LOCAL, {"port": 5022}]
        fields = api.info("group", "AG")["item"]["settings"]
        self.assertIs(fields["basic"], False)
        self.assertNotIn("seeding_mode", fields)
        self.assertEqual(fields["endpoint_url"], _URL)
        self.success(api.manage("group", "AG", settings=fields, test=True))
        self.answers = [_endpoint(), _endpoint()]
        fields = api.info("endpoint", "HADR")["item"]["settings"]
        self.assertEqual(fields["endpoint_type"], "DatabaseMirroring")
        self.success(api.manage("endpoint", "HADR", settings=fields, test=True))
        dhcp = [_listener(), [dict(is_dhcp=True, ip_address=None, ip_subnet_mask=None)], _group()]
        self.answers = dhcp * 2
        fields = api.info("listener", "ag-sql", "AG")["item"]["settings"]
        self.assertNotIn("addresses", fields)
        self.success(api.manage("listener", "ag-sql", "AG", fields, test=True))
        for parent in (None, _group()):
            self.answers = [None, parent]
            result = api.info("listener", "ag-sql", "AG")
            self.assertIs(result["parent_exists"], bool(parent))
            self.assertFalse(result["exists"])
        self.cursor.execute.assert_not_called()

    def test_structured_preview(self):
        self.answers = [_endpoint()]
        preview = api.manage("endpoint", "HADR", settings={"port": 5100},
                             allow_disruption=True, test=True)
        self.assertIs(preview["result"], True)
        self.assertEqual(preview["status"], "planned")
        self.assertEqual(preview["changes"], {})
        self.assertEqual(preview["plan"]["port"]["new"], 5100)
        self.cursor.execute.assert_not_called()
        for bad in (None, {"port": None}, {"unknown": True}, {"allow_disruption": True}):
            self.connect.reset_mock()
            self.assertEqual(api.manage("endpoint", "HADR", settings=bad, test=True)["status"], "failed")
            self.connect.assert_not_called()

    def test_activation_plan(self):
        self.caps["hadr"] = 0
        self.wmi.return_value = dict(configured=False, admin=True, cluster=True)
        result = core.always_on(enabled=True, test=True)
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["changes"], {})
        self.assertTrue(result["plan"]["configured"]["new"])
        self.wmi.assert_called_once_with("MSSQLSERVER")

    def test_ag_delta_matches_settings_paths(self):
        self.answers = [_group(), _LOCAL]
        preview = api.manage("group", "AG", test=True, settings={"backup_priority": 0})
        self.assertEqual(preview["plan"], {"backup_priority": {"old": 50, "new": 0}})
        self.cursor.execute.assert_not_called()

    def test_always_on_inspection_reuse(self):
        self.caps["hadr"] = 0
        self.wmi.return_value = dict(configured=True, admin=True, cluster=True)
        item = core.always_on()["item"]
        self.assertTrue(item["state"]["restart_required"])
        reply = core.always_on(**item["scope"], **item["settings"], test=True)
        self.assertEqual(reply["status"], "noop")
        self.assertTrue(reply["restart_required_after"])
        self.assertEqual(self.wmi.call_count, 2)

    def test_pending_replica_drift_stops_after_confirmed_step(self):
        drift = _replica(seeding_mode="AUTOMATIC", backup_priority=60)
        self.answers = [_group(), _replica()] * 2 + [_group(), drift] * 2
        reply = api.manage("replica", "SQL02", "AG", confirm=True,
                           settings=dict(seeding_mode="AUTOMATIC", backup_priority=80))
        self.cursor.execute.assert_called_once()
        self.assertIn("SEEDING_MODE", self.sql()[0])
        self.assertEqual(reply["status"], "partial")
        self.assertEqual(reply["progress"]["verified"], [1])
        self.assertEqual(reply["changes"], {"seeding_mode": {"old": "MANUAL", "new": "AUTOMATIC"}})
        self.sleep.assert_not_called()

    def test_partial_is_verified_prefix(self):
        self.answers = [_group(), _replica(failover_mode="AUTOMATIC")] * 2 + [_group(), _replica()] * 2
        self.cursor.execute.side_effect = [None, RuntimeError("private")]
        reply = api.manage("replica", "SQL02", "AG", confirm=True,
                           settings=dict(availability_mode="ASYNCHRONOUS_COMMIT", failover_mode="MANUAL"))
        self.assertEqual(reply["status"], "partial")
        self.assertEqual(reply["changes"], {"failover_mode": {"old": "AUTOMATIC", "new": "MANUAL"}})
        self.assertNotIn("private", str(reply))

    def test_static_rejection(self):
        for resource, fields in (("endpoint", {"port": False}), ("endpoint", {"state": "broken"}),
                                 ("group", {"basic": 1}), ("group", {"backup_priority": False})):
            reply = api.manage(resource, "name", test=True, settings=fields)
            self.assertEqual(reply["status"], "failed")
        self.connect.assert_not_called()

    def test_virtual(self):
        with patch.object(api, "is_windows", return_value=False):
            self.assertFalse(api.__virtual__()[0])
        for state in self.modules:
            self.assertEqual(state.__virtual__(), state.__virtualname__)

    def test_guards_before_connection(self):
        for result in (
            api.manage("group", "AG", confirm=1),
            api.manage("listener", "L", test=True),
            api.manage("database", "D", "AG", settings={"group": "other"}, test=True),
            api.manage("replica", "SQL02", "AG", ensure="joined", test=True),
            api.manage("group", "AG", confirm=True, test="False"),
            ag.absent("AG", allow_drop=1),
            endpoint.absent("HADR"),
            database.absent("D", "AG"),
            listener.absent("L", "AG"),
            replica.absent("SQL02", "AG"),
            core.always_on(enabled=True),
        ):
            self.assertIs(result["result"], False, result)
        self.connect.assert_not_called()

    def test_capability_gate(self):
        for settings in (dict(major=10), dict(engine=4), dict(major=12, engine=2),
                         dict(hadr=0), dict(server_state=0), dict(metadata=0)):
            with self.subTest(settings=settings), patch.dict(self.caps, settings):
                self.assertFalse(api.info("group", "AG")["result"])
        self.assertTrue(all("SERVERPROPERTY" in sql for sql, _ in self.reads))

    def test_endpoint_create_before_hadr_activation(self):
        self.caps["hadr"] = 0
        self.answers = [None, None, _endpoint(), _endpoint()]
        result = endpoint.present("HADR", settings=dict(port=5022))
        self.assertTrue(result["result"], result)
        self.assertIn("ENCRYPTION = REQUIRED ALGORITHM AES", self.sql()[0])
        self.assertIn("ROLE = ALL", self.sql()[0])
        self.assertEqual(endpoint.present("HADR", settings=dict(port=5022))["changes"], {})
        self.cursor.execute.assert_called_once()

    def test_endpoint_type_collision(self):
        self.answers = [None, {"name": "Existing"}, _endpoint(endpoint_type="TSQL")]
        self.assertIn("already exists", endpoint.present("HADR")["comment"])
        self.assertIn("another type", endpoint.absent("HADR", allow_drop=True)["comment"])
        self.cursor.execute.assert_not_called()

    def test_endpoint_rebind_requires_opt_in(self):
        self.answers = [_endpoint(), _endpoint(), _endpoint(port=5100)]
        self.assertIn("allow_disruption", endpoint.present("HADR", settings=dict(port=5100))["comment"])
        self.success(endpoint.present("HADR", settings=dict(port=5100), allow_disruption=True))
        self.assertEqual([stmt.splitlines()[-1].strip() for stmt in self.sql()], ["ALTER ENDPOINT [HADR] AS TCP (LISTENER_PORT = 5100, LISTENER_IP = ALL)"])

    def test_endpoint_stop_and_drop(self):
        self.answers = [_endpoint(), _endpoint(state="STOPPED"), _endpoint(state="STOPPED"), None]
        result = endpoint.present("HADR", settings=dict(state="STOPPED"), allow_disruption=True)
        self.assertTrue(result["result"], result)
        self.success(endpoint.absent("HADR", allow_drop=True))
        self.assertEqual([stmt.splitlines()[-1].strip() for stmt in self.sql()], ["ALTER ENDPOINT [HADR] STATE = STOPPED", "DROP ENDPOINT [HADR]"])

    def test_service_broker_forwarding_and_ipv6(self):
        self.answers = [None, None, _endpoint(
            name="B]", endpoint_type="SERVICE_BROKER", port=4022, ip_address="::1",
            forwarding=True, forwarding_size=15,
        )]
        self.success(endpoint.present("B]", settings=dict(endpoint_type="ServiceBroker", forwarding=True, forwarding_size=15, ip_address="::1")))
        self.assertIn("[B]]]", self.sql()[0])
        self.assertIn("LISTENER_IP = ('::1')", self.sql()[0])
        self.assertIn("MESSAGE_FORWARD_SIZE = 15", self.sql()[0])

    def test_wrong_endpoint_options(self):
        for options in ({"port": True}, {"ip_address": "bad"}, {"state": "BAD"},
                        {"forwarding": True}, {"port": 65536}):
            self.answers = [_endpoint()]
            self.assertFalse(endpoint.present("HADR", settings=options)["result"])
        self.cursor.execute.assert_not_called()

    def test_wmi_and_runtime_pending_restart(self):
        self.caps["hadr"] = 0
        disabled = dict(configured=False, admin=True, cluster=True)
        enabled = dict(disabled, configured=True)
        self.wmi.side_effect = [disabled, enabled, enabled]
        result = service.managed("activation")
        self.assertTrue(result["result"], result)
        self.assertTrue(result["restart_required"])
        self.assertEqual(result["changes"]["configured"]["old"], False)
        repeat = service.managed("activation")
        self.assertEqual(repeat["changes"], {})
        self.assertTrue(repeat["restart_required"])
        self.assertEqual(self.wmi.call_count, 3)

    def test_service_preview_and_disable_guards(self):
        self.opts["test"] = True
        self.wmi.return_value = dict(configured=True, admin=True, cluster=True)
        self.answers = [{"name": "AG"}, None]
        self.assertIn("allow_disable", service.managed("activation", False)["comment"])
        self.assertIn("hosted", service.managed("activation", False, True)["comment"])
        self.assertIsNone(service.managed("activation", False, True)["result"])
        self.assertTrue(all(len(item.args) == 1 for item in self.wmi.call_args_list))

    def test_service_requires_local_admin_and_running_cluster(self):
        for admin, cluster in ((False, True), (True, False)):
            self.wmi.return_value = dict(configured=False, admin=admin, cluster=cluster)
            self.assertFalse(service.managed("activation")["result"])

    def test_basic_group_empty_local_primary(self):
        self.caps.update(engine=2, edition="Standard Edition")
        self.answers = [None, None, {"port": 5022}] * 2 + [_group(basic_features=1), _LOCAL, {"port": 5022}]
        self.success(ag.present("AG", settings=dict(endpoint_url=_URL)))
        sql = self.sql()[0]
        self.assertIn("WITH (BASIC) FOR REPLICA ON N'SQL01'", sql)
        self.assertIn("SEEDING_MODE = MANUAL", sql)
        self.assertNotIn("DATABASE ", sql)

    def test_group_port_mismatch_and_invalid_url(self):
        self.answers = [None, None, {"port": 5023}, None, None]
        self.assertIn("port", ag.present("AG", settings=dict(endpoint_url=_URL))["comment"])
        self.assertIn("TCP", ag.present("AG", settings=dict(endpoint_url="http://bad"))["comment"])
        self.cursor.execute.assert_not_called()

    def test_group_update_preserves_unmanaged_fields(self):
        self.answers = [_group(), _LOCAL] * 2 + [_group(health_check_timeout=45000), _LOCAL]
        self.success(ag.present("AG", settings=dict(health_check_timeout=45000)))
        self.assertEqual(self.ddl(), ["ALTER AVAILABILITY GROUP [AG] SET (HEALTH_CHECK_TIMEOUT = 45000)"])

    def test_group_cannot_drop_from_secondary_or_unsupported_cluster(self):
        for current in (_SECONDARY, _group(is_distributed=1), _group(cluster_type=1),
                        _group(is_contained=1), _group(local_role="RESOLVING")):
            self.answers = [current]
            self.assertFalse(ag.absent("AG", allow_drop=True)["result"])
        self.cursor.execute.assert_not_called()

    def test_group_join_only_on_secondary(self):
        self.answers = [None, _CLUSTER] * 2 + [_SECONDARY, _SECONDARY]
        self.assertTrue(ag.joined("AG")["result"])
        self.assertEqual(ag.joined("AG")["changes"], {})
        self.assertEqual(self.ddl(), ["ALTER AVAILABILITY GROUP [AG] JOIN"])

    def test_wait_for_cluster_before_join(self):
        self.answers = [None, None, _CLUSTER]
        result = core.wait_for_ag("AG", retry_count=3, retry_interval=2)
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertTrue(all("availability_groups_cluster" in sql for sql, _ in self.reads[1:]))

    def test_wait_for_role_and_preview_timeout(self):
        self.answers = [_group(local_role="RESOLVING"), _SECONDARY, None]
        self.assertTrue(ag.ready("AG", role="secondary", retry_count=2)["result"])
        self.opts["test"] = True
        preview = ag.ready("AG", role="PRIMARY")
        self.assertIsNone(preview["result"])
        self.assertTrue(preview["changes"]["wait"]["new"])
        self.sleep.assert_called_once()

    def test_quorum_and_permissions_are_checked_in_preview(self):
        self.opts["test"] = True
        self.answers = [_group(), _group()]
        self.quorum = False
        self.assertIn("quorum", ag.absent("AG", allow_drop=True)["comment"])
        self.caps.update(is_admin=0, alter_ag=0)
        self.assertIn("ALTER ANY", ag.absent("AG", allow_drop=True)["comment"])
        self.cursor.execute.assert_not_called()

    def test_add_replica_uses_local_connection_only(self):
        url = "TCP://sql02.test:5022"
        self.answers = [_group(), None] * 2 + [_group(), _replica()]
        self.success(replica.present("SQL02", "AG", settings=dict(endpoint_url=url)))
        self.connect.assert_called_once_with("MSSQLSERVER", {}, 15, "master")
        self.assertIn("ADD REPLICA ON N'SQL02'", self.sql()[0])

    def test_safe_order_from_automatic_to_async(self):
        old = _replica(failover_mode="AUTOMATIC")
        new = _replica(availability_mode="ASYNCHRONOUS_COMMIT")
        self.answers = [_group(), old] * 2 + [_group(), _replica()] * 2 + [_group(), new]
        self.success(replica.present("SQL02", "AG", settings=dict(availability_mode="ASYNCHRONOUS_COMMIT", failover_mode="MANUAL")))
        self.assertIn("FAILOVER_MODE = MANUAL", self.sql()[0])
        self.assertIn("AVAILABILITY_MODE = ASYNCHRONOUS_COMMIT", self.sql()[1])

    def test_automatic_requires_synchronous(self):
        self.answers = [_group(), _replica(availability_mode="ASYNCHRONOUS_COMMIT")]
        self.assertIn("synchronous", replica.present("SQL02", "AG", settings=dict(failover_mode="AUTOMATIC"))["comment"])
        self.cursor.execute.assert_not_called()

    def test_partial_completion_on_role_change(self):
        self.answers = [_group(), _replica()] * 2 + [_SECONDARY, _replica()]
        result = replica.present("SQL02", "AG", settings=dict(backup_priority=20, seeding_mode="AUTOMATIC"))
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["progress"]["completed"], [1])
        self.cursor.execute.assert_called_once()
        self.conn.rollback.assert_not_called()

    def test_basic_replica_limit_and_primary_removal(self):
        self.answers = [_group(basic_features=1), None, {"n": 2}, _group(), _LOCAL]
        self.assertIn("two replicas", replica.present("SQL03", "AG", settings=dict(endpoint_url=_URL))["comment"])
        self.assertFalse(replica.absent("SQL01", "AG", allow_drop=True)["result"])
        self.cursor.execute.assert_not_called()

    def test_database_add_remove(self):
        member = _member()
        self.answers = [_group(), None, _db()] * 2 + [_group(), member] * 3 + [_group(), None]
        self.assertTrue(database.present("ERP", "AG")["result"])
        self.success(database.absent("ERP", "AG", allow_drop=True))
        self.assertEqual(self.ddl(), [
            "ALTER AVAILABILITY GROUP [AG] ADD DATABASE [ERP]",
            "ALTER AVAILABILITY GROUP [AG] REMOVE DATABASE [ERP]",
        ])

    def test_database_secondary_join(self):
        self.answers = [_SECONDARY, _member(0), _db(state_desc="RESTORING")] * 2 + [
            _SECONDARY, _member()]
        self.success(database.joined("ERP", "AG"))
        self.assertEqual(self.ddl(), ["ALTER DATABASE [ERP] SET HADR AVAILABILITY GROUP = [AG]"])

    def test_reject_ineligible_database(self):
        for item in (_db(recovery_model_desc="SIMPLE"), _db(database_id=3),
                     _db(group_database_id="another"), _db(is_read_only=1)):
            self.answers = [_group(), None, item]
            self.assertFalse(database.present("ERP", "AG")["result"])
        self.cursor.execute.assert_not_called()

    def test_listener_multisubnet(self):
        self.answers = [None, _group()] * 2 + [_listener(),
                        [_address("10.2.0.4"), _address("10.1.0.4")], _group()]
        self.success(listener.present("ag-sql", "AG", settings=dict(addresses=["10.1.0.4/24", "10.2.0.4/24"])))
        self.assertIn("('10.2.0.4', '255.255.255.0')", self.sql()[0])

    def test_listener_retains_unlisted_addresses(self):
        self.answers = [_listener(), [_address("10.2.0.4")], _group()] * 2 + [
                        _listener(), [_address("10.2.0.4"), _address("10.3.0.4")], _group()]
        self.success(listener.present("ag-sql", "AG", settings=dict(addresses=["10.3.0.4/24"])))
        self.assertIn("ADD IP", self.sql()[0])
        self.assertNotIn("REMOVE", self.sql()[0])

    def test_listener_rejects_bad_addresses(self):
        for addresses in (["bad"], ["10.1.0.4/24", "10.1.0.4/25"], ["fe80::1%12"], []):
            self.answers = [None, _group()]
            self.assertFalse(listener.present("ag-sql", "AG", settings=dict(addresses=addresses))["result"])
        self.cursor.execute.assert_not_called()

    def test_verification_retries_reads_only(self):
        self.answers = [_endpoint(), _endpoint(), _endpoint(port=5300)]
        self.success(endpoint.present("HADR", settings=dict(port=5300), allow_disruption=True))
        self.sleep.assert_called_once()
        self.cursor.execute.assert_called_once()

    def test_preview_never_writes(self):
        self.opts["test"] = True
        self.answers = [_group(), None, _db()]
        result = database.present("ERP", "AG")
        self.assertIsNone(result["result"], result)
        self.assertTrue(result["changes"])
        self.cursor.execute.assert_not_called()

    def test_endpoint_wildcard_comparison(self):
        for address in ("0.0.0.0", "::", "ALL"):
            self.answers = [_endpoint(ip_address="::")]
            self.success(endpoint.present("HADR", settings=dict(ip_address=address)))
        self.cursor.execute.assert_not_called()

    def test_group_drop_verifies_cluster_removal(self):
        self.answers = [_group(), _group(), None, _CLUSTER, None, None]
        self.success(ag.absent("AG", allow_drop=True))
        self.sleep.assert_called_once()
        self.assertEqual(self.ddl(), ["DROP AVAILABILITY GROUP [AG]"])

    def test_dhcp_listener_custom_port(self):
        self.answers = [None, _group()] * 2 + [
            _listener(), [dict(is_dhcp=True, ip_address=None, ip_subnet_mask=None)], _group()] * 2 + [
            _listener(port=1444), [dict(is_dhcp=True, ip_address=None, ip_subnet_mask=None)], _group()]
        self.success(listener.present("ag-sql", "AG", settings=dict(dhcp=True, port=1444)))
        self.assertEqual(self.ddl(), [
            "ALTER AVAILABILITY GROUP [AG] ADD LISTENER N'ag-sql' (WITH DHCP)",
            "ALTER AVAILABILITY GROUP [AG] MODIFY LISTENER N'ag-sql' (PORT = 1444)",
        ])

    def test_creation_defaults_are_verified(self):
        self.answers = [None, None] + [_endpoint(port=5100)] * 6
        result = endpoint.present("HADR")
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["progress"]["completed"], [1])
        self.cursor.execute.assert_called_once()
        self.assertEqual(self.sleep.call_count, 5)


class WMIProviderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(_ha_service, "require_windows"))
        self.enterContext(patch.dict(_ha_service.os.environ, {"SystemRoot": r"C:\Windows"}))
        self.run = self.enterContext(patch.object(_ha_service.subprocess, "run"))

    def test_instance_is_data_and_change_is_explicit(self):
        self.run.return_value.returncode = 0
        self.run.return_value.stdout = b'{"configured":true,"cluster":true,"admin":true}'
        for enabled, change in ((None, "read"), (True, "1"), (False, "0")):
            result = _ha_service.setting("UNIQUE_INSTANCE", enabled)
            self.assertTrue(result["configured"])
            args, kwargs = self.run.call_args
            self.assertNotIn("UNIQUE_INSTANCE", args[0][-1])
            self.assertEqual(kwargs["env"]["SALTEXT_LOCAL_SQL_INSTANCE"], "UNIQUE_INSTANCE")
            self.assertEqual(kwargs["env"]["SALTEXT_HADR_CHANGE"], change)
            self.assertEqual(kwargs["timeout"], 60)

    def test_failed_wmi_request_does_not_expose_output(self):
        self.run.return_value.returncode = 1
        self.run.return_value.stderr = b"private details"
        with self.assertRaises(RuntimeError) as failure:
            _ha_service.setting("MSSQLSERVER")
        self.assertNotIn("private details", str(failure.exception))
