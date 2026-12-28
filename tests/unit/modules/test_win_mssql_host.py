"""State-to-provider contracts for local Windows host settings."""

import json
import os
import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_host_mod as api
from saltext.mssql.states import win_mssql_firewall_mod as firewall
from saltext.mssql.states import win_mssql_secure_connection_mod as tls
from saltext.mssql.states import win_mssql_service_account_mod as account
from saltext.mssql.utils import _windows_provider as provider
from saltext.mssql.utils import _windows_settings as settings

_HASH = "ab" * 20
_SQL = "MSSQLSERVER"
_USER = r"EXAMPLE\sqluser"
_VIRTUAL = r"NT SERVICE\MSSQLSERVER"
_CREDENTIAL = "private-Ω-'$-value"
_CERT = dict(thumbprint=_HASH, force_encryption=True, key_read=True, account=_USER, strict=False)
_SERVICE = dict(service=_SQL, account=_USER, certificate="")
_RULE = dict(service=_SQL, protocol="TCP", port=1433, profiles=["Domain"],
             remote_addresses=["192.0.2.0/24"], enabled=True)
_NET = ["192.0.2.0/24"]


def read(state, admin=True):
    return {"state": state, "revision": "old-settings", "admin": admin}


class HostTests(unittest.TestCase):
    def setUp(self):
        self.opts = {"test": False}
        self.profiles = {"erp": {"account": _USER, "password": _CREDENTIAL}}
        pillar = {"win_mssql": {"security": {"service_accounts": self.profiles}}}
        self.enterContext(patch.object(api, "__pillar__", pillar, create=True))
        self.sdb = self.enterContext(patch.object(api, "__salt__", {}, create=True))
        self.run = self.enterContext(patch.object(provider, "run"))
        instances = [{"name": _SQL, "instance_id": "MSSQL16.MSSQLSERVER"},
                     {"name": "ERP", "instance_id": "MSSQL16.ERP"}]
        self.enterContext(patch.object(settings, "discover_instances", return_value=instances))
        functions = {
            "win_mssql_host.manage_secure_connection": api.manage_secure_connection,
            "win_mssql_host.manage_service_account": api.manage_service_account,
            "win_mssql_host.manage_firewall": api.manage_firewall,
        }
        for state in (tls, account, firewall):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))

    def apply(self, before, after):
        self.run.side_effect = [read(before), {"written": True}, read(after)]

    def succeeded(self, result):
        self.assertIs(result["result"], True, result)
        self.assertEqual(self.run.call_count, 3)
        self.assertEqual(self.run.call_args_list[1].kwargs["revision"], "old-settings")
        self.assertNotIn("revision", self.run.call_args.kwargs)

    def test_virtual(self):
        with patch.object(api, "is_windows", return_value=False):
            self.assertFalse(api.__virtual__()[0])
        for state in (tls, account, firewall):
            self.assertEqual(state.__virtual__(), state.__virtualname__)

    def test_confirmation_and_opt_ins(self):
        for result in (
            api.manage_service_account("DatabaseEngine", _VIRTUAL, confirm=1),
            api.manage_secure_connection(thumbprint=_HASH),
            api.manage_firewall("test", remote_addresses=_NET, test="False"),
            tls.absent(_SQL), tls.managed(_SQL, _HASH, force_encryption=False),
            firewall.absent("test", allow_drop=1),
        ):
            self.assertIs(result["result"], False, result)
        self.run.assert_not_called()

    def test_unknown_instance_or_service(self):
        for result in (api.secure_connection_info("MISSING"), api.service_account_info("Unknown"),
                       api.service_account_info(instance_name=r"server\ERP")):
            self.assertFalse(result["result"])
        self.run.assert_not_called()

    def test_preview_requires_admin_for_changes(self):
        self.opts["test"] = True
        self.run.return_value = read(None, admin=False)
        self.assertIn("administrator", firewall.present("engine", _NET)["comment"])
        self.run.assert_called_once()

    def test_certificate_preview_and_normalization(self):
        self.opts["test"] = True
        self.run.return_value = read(dict(_CERT, thumbprint="", force_encryption=False))
        result = tls.managed("ERP", "\u200e" + "AB " * 20, dns_names=["sql01.example.org"])
        self.assertIsNone(result["result"], result)
        self.assertTrue(result["restart_required"])
        self.assertEqual(result["changes"]["thumbprint"]["new"], _HASH)
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[1]["service"], "MSSQL$ERP")
        self.assertNotIn("revision", self.run.call_args.kwargs)

    def test_certificate_binding_verifies(self):
        self.apply(dict(_CERT, thumbprint="", force_encryption=False), _CERT)
        self.succeeded(tls.managed(_SQL, _HASH))

    def test_certificate_repeat_and_info(self):
        self.run.return_value = read(_CERT)
        result = tls.managed(_SQL, _HASH)
        self.assertTrue(result["result"])
        self.assertEqual(result["changes"], {})
        self.assertNotIn("restart_required", result)
        self.assertNotIn("key_read", api.secure_connection_info())
        self.assertEqual(self.run.call_count, 2)

    def test_reject_invalid_certificate_inputs(self):
        for options in ({"thumbprint": "ab"}, {"thumbprint": "g" * 40}, {"dns_names": "SQL01"},
                        {"dns_names": ["*"]}, {"force_encryption": 1}, {"grant_key_read": 1}):
            result = tls.managed(_SQL, **{"thumbprint": _HASH, **options})
            self.assertFalse(result["result"])
        self.run.assert_not_called()

    def test_key_grant_explicit_and_no_restart(self):
        missing = dict(_CERT, key_read=False)
        self.run.return_value = read(missing)
        self.assertIn("grant_key_read", tls.managed(_SQL, _HASH)["comment"])
        self.run.reset_mock()
        self.apply(missing, _CERT)
        result = tls.managed(_SQL, _HASH, grant_key_read=True)
        self.succeeded(result)
        self.assertNotIn("restart_required", result)
        self.assertEqual(set(result["changes"]), {"key_read"})

    def test_strict_encryption_is_preserved(self):
        self.run.return_value = read(dict(_CERT, strict=True))
        self.assertFalse(tls.absent(_SQL, allow_disable=True)["result"])
        self.run.assert_called_once()

    def test_unbind_only(self):
        self.apply(_CERT, dict(_CERT, thumbprint="", force_encryption=False, key_read=None))
        self.succeeded(tls.absent(_SQL, allow_disable=True))
        self.assertFalse(self.run.call_args.args[1]["grant_key_read"])

    def test_failed_verification_never_replays_write(self):
        self.apply(None, None)
        result = firewall.present("test", _NET)
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {})
        self.assertIn("Verification failed", result["comment"])
        self.assertEqual(self.run.call_count, 3)

    def test_concurrent_change_fails_closed(self):
        self.run.side_effect = [read(None), RuntimeError("configuration changed")]
        result = firewall.present("test", _NET)
        self.assertFalse(result["result"])
        self.assertIn("changed", result["comment"])
        self.assertEqual(self.run.call_count, 2)

    def test_regular_account_uses_profile_only_on_write(self):
        self.apply(dict(_SERVICE, account=_VIRTUAL), _SERVICE)
        result = account.managed("DatabaseEngine", _USER, password_profile="erp")
        self.succeeded(result)
        self.assertTrue(result["restart_required"])
        self.assertNotIn(_CREDENTIAL, str(result))
        calls = self.run.call_args_list
        self.assertEqual(calls[1].kwargs["password"], _CREDENTIAL)
        self.assertNotIn(_CREDENTIAL, str(calls[1].args))
        self.assertNotIn(_CREDENTIAL, str(calls[0]) + str(calls[2]))

    def test_account_preview_no_password_in_provider(self):
        self.opts["test"] = True
        self.run.return_value = read(dict(_SERVICE, account=_VIRTUAL))
        result = account.managed("DatabaseEngine", _USER, password_profile="erp")
        self.assertIsNone(result["result"], result)
        self.assertNotIn(_CREDENTIAL, str(self.run.call_args_list) + str(result))
        self.run.assert_called_once()

    def test_force_password_refresh(self):
        self.apply(_SERVICE, _SERVICE)
        result = account.managed("DatabaseEngine", _USER, password_profile="erp", force=True)
        self.succeeded(result)
        self.assertEqual(result["changes"], {"password_refresh": True})

    def test_observed_identity_and_required_action(self):
        for status, pending, force, required in (("Running", False, True, True),
                                                  ("Running", None, False, False),
                                                  ("Running", True, False, True),
                                                  ("Stopped", None, True, False)):
            current = dict(_SERVICE, service_state=status, restart_pending=pending)
            self.run.side_effect = None
            if force:
                self.apply(current, current)
            else:
                self.run.return_value = read(current)
            result = account.managed("DatabaseEngine", _USER, password_profile="erp", force=force)
            self.assertTrue(result["result"], result)
            self.assertIs(result["restart_pending"], pending)
            self.assertIs(result.get("restart_required", False), required)
            self.assertNotIn(_CREDENTIAL, str(result))

    def test_unchanged_identity_does_not_fetch_secret(self):
        self.profiles.clear()
        self.run.return_value = read(_SERVICE)
        result = account.managed("DatabaseEngine", _USER.upper(), password_profile="erp")
        self.assertTrue(result["result"])
        self.assertEqual(result["changes"], {})
        self.run.assert_called_once()

    def test_wrong_profile_and_sdb_failure_redacted(self):
        self.run.return_value = read(dict(_SERVICE, account=_VIRTUAL))
        self.profiles["erp"]["account"] = "other"
        self.assertFalse(account.managed("DatabaseEngine", _USER, password_profile="erp")["result"])
        self.profiles["erp"] = dict(account=_USER, password="sdb://private/path")

        def failed(uri):
            raise RuntimeError(_CREDENTIAL)

        self.sdb["sdb.get"] = failed
        result = account.managed("DatabaseEngine", _USER, password_profile="erp")
        self.assertFalse(result["result"])
        self.assertNotIn(_CREDENTIAL, str(result))
        self.assertNotIn("private/path", str(result))
        self.assertTrue(all(not call.kwargs for call in self.run.call_args_list))

    def test_sdb_success(self):
        self.profiles["erp"]["password"] = "sdb://secure/sql"
        self.sdb["sdb.get"] = lambda uri: _CREDENTIAL
        self.apply(dict(_SERVICE, account=_VIRTUAL), _SERVICE)
        self.succeeded(account.managed("DatabaseEngine", _USER, password_profile="erp"))
        self.assertEqual(self.run.call_args_list[1].kwargs["password"], _CREDENTIAL)

    def test_virtual_gmsa_and_service_names(self):
        self.opts["test"] = True
        for service_type, identity, service, gmsa in (
            ("SQLServerAgent", r"NT SERVICE\SQLAgent$ERP", "SQLAgent$ERP", False),
            ("DatabaseEngine", r"EXAMPLE\engine$", "MSSQL$ERP", True),
            ("SQLServerBrowser", r"NT SERVICE\SQLBrowser", "SQLBrowser", False),
            ("Search", r"NT SERVICE\MSSQLFDLauncher$ERP", "MSSQLFDLauncher$ERP", False),
        ):
            self.run.return_value = read(dict(_SERVICE, service=service))
            result = account.managed(service_type, identity, instance_name="ERP")
            self.assertIsNone(result["result"], result)
            request = self.run.call_args.args[1]
            self.assertEqual(request["service"], service)
            self.assertEqual(request["gmsa"], gmsa)

    def test_reject_mismatched_virtual_account_or_secret_mode(self):
        for identity, profile, force in (
            (r"NT SERVICE\SQLBrowser", None, False), (_VIRTUAL, "erp", False),
            (_USER, None, False), (r"EXAMPLE\sql$", None, True), (_USER, "erp", 1),
            ("bad\nname", "erp", False),
        ):
            result = account.managed("DatabaseEngine", identity, password_profile=profile, force=force)
            self.assertFalse(result["result"])
        self.run.assert_not_called()

    def test_info_returns_only_identity(self):
        self.run.return_value = read(_SERVICE)
        self.assertEqual(api.service_account_info(), {"result": True, "service": _SQL, "account": _USER})

    def test_engine_rule_creation(self):
        self.apply(None, _RULE)
        result = firewall.present("erp", _NET)
        self.succeeded(result)
        self.assertEqual(result["changes"]["rule"]["new"], _RULE)
        self.assertNotIn("restart_required", result)

    def test_firewall_preview_browser_and_as(self):
        self.opts["test"] = True
        self.run.return_value = read(None)
        for feature, protocol, port, service in (
            ("BROWSER", "UDP", 1434, "SQLBrowser"), ("AS", "TCP", 2383, "MSSQLServerOLAPService")
        ):
            result = firewall.present("test", ["2001:db8::1"], feature=feature)
            self.assertIsNone(result["result"], result)
            new = result["changes"]["rule"]["new"]
            self.assertEqual((new["protocol"], new["port"], new["service"]), (protocol, port, service))

    def test_firewall_drift_across_multiple_profiles(self):
        desired = dict(_RULE, port=51433, service="MSSQL$ERP", profiles=["Domain", "Private"])
        self.apply(dict(desired, enabled=False), desired)
        result = firewall.present("test", _NET, instance_name="ERP", port=51433,
                                  profiles=["private", "Domain"])
        self.succeeded(result)
        self.assertTrue(result["changes"]["rule"]["new"]["enabled"])

    def test_firewall_normalization(self):
        self.run.return_value = read(dict(_RULE, port="1433", remote_addresses=["192.0.2.0/255.255.255.0"]))
        result = firewall.present("test", _NET * 2)
        self.assertTrue(result["result"], result)
        self.assertEqual(result["changes"], {})
        self.assertEqual(api.firewall_info("test")["rule"], _RULE)

    def test_windows_profile_and_protocol_representations(self):
        self.run.return_value = read(dict(_RULE, profiles=["Any"], protocol="6", service="mssqlserver"))
        result = firewall.present("engine", _NET, profiles=["Public", "Private", "Domain"])
        self.assertTrue(result["result"], result)
        self.assertEqual(result["changes"], {})
        self.run.assert_called_once()

    def test_explicit_any(self):
        self.apply(None, dict(_RULE, remote_addresses=["Any"]))
        self.succeeded(firewall.present("test", ["Any"], allow_any=True))

    def test_refuse_ambiguous_or_unrestricted_rule(self):
        for options in (
            {"name": "*"}, {"remote_addresses": ["Any"]}, {"remote_addresses": ["0.0.0.0/0"]},
            {"remote_addresses": ["::/0"]}, {"remote_addresses": "192.0.2.0/24"},
            {"remote_addresses": ["192.0.2.1/24"]}, {"remote_addresses": []},
            {"profiles": ["Any"]}, {"feature": "BROWSER", "port": 1433}, {"port": True},
            {"port": 65536}, {"instance_name": "ERP"}, {"feature": "bad"},
        ):
            result = firewall.present(**{"name": "test", "remote_addresses": _NET, **options})
            self.assertFalse(result["result"], options)
        self.run.assert_not_called()

    def test_firewall_absent_after_service_removed(self):
        self.apply(_RULE, None)
        self.succeeded(firewall.absent("test", allow_drop=True))
        self.assertEqual(self.run.call_args.args[1], {"rule": "saltext-mssql-test", "present": False})


class LocalProviderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(provider, "require_windows"))
        self.enterContext(patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}))
        self.ps = self.enterContext(patch.object(provider.subprocess, "run"))
        self.ps.return_value.returncode = 0

    def test_password_only_in_stdin(self):
        self.ps.return_value.stdout = b'{"written":true}'
        data = {"account": _USER}
        provider.run("account", data, revision="v1", password=_CREDENTIAL)
        args, kwargs = self.ps.call_args
        self.assertNotIn(_CREDENTIAL, str(args))
        self.assertNotIn(_USER, str(args))
        self.assertNotIn("env", kwargs)
        self.assertNotIn("password", data)
        body = json.loads(kwargs["input"])
        self.assertEqual(body["password"], _CREDENTIAL)
        self.assertTrue(body["write"])
        self.assertEqual(body["revision"], "v1")

    def test_snapshot_without_secret(self):
        self.ps.return_value.stdout = json.dumps(read(None)).encode()
        self.assertEqual(provider.run("firewall", {"rule": "r"}), read(None))
        body = json.loads(self.ps.call_args.kwargs["input"])
        self.assertNotIn("password", body)
        self.assertFalse(body["write"])

    def test_untrusted_or_invalid_provider_output_is_redacted(self):
        for rc, stdout in ((1, b""), (0, _CREDENTIAL.encode()),
                           (0, json.dumps({"error": _CREDENTIAL}).encode()), (0, b"{}")):
            self.ps.return_value.returncode = rc
            self.ps.return_value.stdout = stdout
            self.ps.return_value.stderr = _CREDENTIAL.encode()
            with self.assertRaises(RuntimeError) as failed:
                provider.run("account", {}, revision="snapshot", password=_CREDENTIAL)
            self.assertNotIn(_CREDENTIAL, str(failed.exception))

    def test_provider_timeout_is_redacted(self):
        self.ps.side_effect = TimeoutError(_CREDENTIAL)
        with self.assertRaises(RuntimeError) as failed:
            provider.run("account", {}, revision="snapshot", password=_CREDENTIAL)
        self.assertNotIn(_CREDENTIAL, str(failed.exception))

    def test_endpoint_checks_fail_before_write(self):
        for reason in ("certificate", "denied", "keyspec", "dns", "eku", "foreign", "strict", "changed"):
            self.ps.return_value.stdout = json.dumps({"error": reason}).encode()
            with self.assertRaises(RuntimeError) as failed:
                provider.run("firewall" if reason == "foreign" else "tls", {})
            self.assertEqual(str(failed.exception), provider._ERRORS[reason])
