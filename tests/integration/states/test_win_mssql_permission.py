"""Opt-in permission lifecycle checks on an isolated local Windows SQL Server."""

import os
import unittest
from contextlib import closing
from unittest.mock import patch
from uuid import uuid4

from saltext.mssql.modules import win_mssql_permission_mod as module
from saltext.mssql.states import win_mssql_database_object_permission_mod as objects
from saltext.mssql.states import win_mssql_database_permission_mod as database
from saltext.mssql.states import win_mssql_endpoint_permission_mod as endpoint
from saltext.mssql.states import win_mssql_permission_mod as server
from saltext.mssql.utils._connection import connect

_INSTANCE = os.environ.get("SALTEXT_MSSQL_PERMISSION_TEST_INSTANCE")
_DATABASE = os.environ.get("SALTEXT_MSSQL_PERMISSION_TEST_DATABASE")
_ENDPOINT = os.environ.get("SALTEXT_MSSQL_PERMISSION_TEST_ENDPOINT")


@unittest.skipUnless(os.name == "nt" and _INSTANCE, "Requires a local Windows test instance")
class PermissionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.opts = {"test": False}
        self.enterContext(patch.object(module, "__pillar__", {}, create=True))
        functions = {"win_mssql_permission.manage": module.manage}
        for state in (server, database, objects, endpoint):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))
        self.name = "SaltextPerm_" + uuid4().hex

    def execute(self, statement):
        with closing(self.conn.cursor()) as cursor:
            cursor.execute(statement)
            while cursor.nextset():
                pass

    def fixture(self, create, drop):
        self.execute(create)
        self.addCleanup(self.execute, drop)

    def changed(self, function, *args, **kwargs):
        self.opts["test"] = True
        preview = function(*args, instance_name=_INSTANCE, **kwargs)
        self.assertIsNone(preview["result"], preview)
        self.opts["test"] = False
        applied = function(*args, instance_name=_INSTANCE, **kwargs)
        self.assertIs(applied["result"], True, applied)
        self.assertTrue(applied["changes"])
        self.assertEqual(preview["changes"], applied["changes"])
        repeat = function(*args, instance_name=_INSTANCE, **kwargs)
        self.assertIs(repeat["result"], True, repeat)
        self.assertEqual(repeat["changes"], {})

    @unittest.skipUnless(_DATABASE, "Specify an isolated user database")
    def test_database_and_objects(self):
        self.conn = self.enterContext(closing(connect(_INSTANCE, {}, 10, _DATABASE)))
        with closing(self.conn.cursor()) as cursor:
            cursor.execute("SELECT DB_ID()")
            self.assertGreater(cursor.fetchone()[0], 4, "Do not use a system database")
        user = f"[{self.name}]"
        schema = f"[{self.name}_schema]"
        self.fixture(f"CREATE USER {user} WITHOUT LOGIN", f"DROP USER {user}")
        self.fixture(f"CREATE SCHEMA {schema} AUTHORIZATION dbo", f"DROP SCHEMA {schema}")
        self.fixture(f"CREATE TABLE {schema}.[T] (i int)", f"DROP TABLE {schema}.[T]")
        self.fixture(f"CREATE VIEW {schema}.[V] AS SELECT 1 AS i", f"DROP VIEW {schema}.[V]")
        self.fixture(f"CREATE PROCEDURE {schema}.[P] AS SELECT 1", f"DROP PROCEDURE {schema}.[P]")
        self.changed(database.managed, self.name, _DATABASE, {"grant": ["CreateTable"]})
        self.changed(database.managed, self.name, _DATABASE, {"deny": ["CreateTable"]})
        self.changed(
            database.managed, self.name, _DATABASE,
            exclude={"deny": ["CreateTable"]}, allow_revoke=True,
        )
        for kind, name, permission in (
            ("Schema", None, "Select"),
            ("Table", "T", "Update"),
            ("View", "V", "Select"),
            ("StoredProcedure", "P", "Execute"),
        ):
            with self.subTest(kind=kind):
                args = (self.name, _DATABASE, self.name + "_schema", kind)
                self.changed(objects.managed, *args, {"grant": [permission]}, object_name=name)
                self.changed(
                    objects.managed, *args, {"revoke": [permission]},
                    object_name=name, allow_revoke=True,
                )
        self.changed(database.managed, self.name, _DATABASE, {"grant_with_grant": ["SELECT"]})
        self.changed(database.managed, self.name, _DATABASE, {"grant": ["SELECT"]}, allow_cascade=True)

    @unittest.skipUnless(
        os.environ.get("SALTEXT_MSSQL_TEST_SERVER_PERMISSIONS") == "1",
        "Server role test requires explicit opt-in",
    )
    def test_empty_server_role(self):
        self.conn = self.enterContext(closing(connect(_INSTANCE, {}, 10, "master")))
        role = f"[{self.name}]"
        self.fixture(f"CREATE SERVER ROLE {role}", f"DROP SERVER ROLE {role}")
        self.changed(server.managed, self.name, {"grant": ["ViewServerState"]})
        self.changed(
            server.managed, self.name, {"revoke": ["VIEW SERVER STATE"]}, allow_revoke=True
        )

    @unittest.skipUnless(_ENDPOINT, "Specify an existing isolated test endpoint")
    def test_endpoint_connect(self):
        self.conn = self.enterContext(closing(connect(_INSTANCE, {}, 10, "master")))
        role = f"[{self.name}]"
        self.fixture(f"CREATE SERVER ROLE {role}", f"DROP SERVER ROLE {role}")
        self.changed(endpoint.present, _ENDPOINT, self.name)
        self.changed(endpoint.absent, _ENDPOINT, self.name, allow_revoke=True)
