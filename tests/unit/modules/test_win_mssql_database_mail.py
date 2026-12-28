"""Database Mail execution and state tests without a live SMTP server."""

import unittest
from unittest.mock import patch

from saltext.mssql.modules import win_mssql_database_mail_mod as api
from saltext.mssql.states import win_mssql_database_mail_mod as state
from saltext.mssql.utils import _database_mail as mail

_ADDRESS = "ops@example.org"
_HOST = "smtp.example.org"
def config(**values):
    controls = {k: values.pop(k) for k in ("username", "password", "update_password") if k in values}
    return dict(name="Ops", profile_name="Alerts", **controls,
                settings=dict(dict(email_address=_ADDRESS, mail_server_name=_HOST), **values))


_CONFIG = config()
_ACCOUNT = dict(account_id=7, name="Ops", email_address=_ADDRESS, display_name=_ADDRESS,
                replyto_address=_ADDRESS, description="", servername=_HOST, port=25, username=None,
                use_default_credentials=0, enable_ssl=1)
_PROFILE = dict(profile_id=3, name="Alerts", description="")
_LINK = dict(account_id=7, profile_id=3, sequence_number=1)


class DatabaseMailTests(unittest.TestCase):
    def setUp(self):
        self.opts = {"test": False}
        self.enterContext(patch.object(api, "__pillar__", {}, create=True))
        self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
        self.enterContext(patch.object(state, "__salt__", {"win_mssql_database_mail.manage": api.manage},
                                       create=True))
        self.connect = self.enterContext(patch.object(api, "connect"))
        self.conn = self.connect.return_value
        self.cursor = self.conn.cursor.return_value
        self.cursor.nextset.return_value = False
        self.enterContext(patch.object(mail, "execute_query", self.query))
        self.caps = dict(major=16, engine=3, is_admin=1, enabled=1, broker=1, provider=12)
        self.answers = []

    def data(self, account=None, profile=None, links=(), grants=(), level="2"):
        accounts = [account] if account else []
        profiles = [profile] if profile else []
        # Shared-object fixtures include both endpoints in the catalog.
        if account and profile:
            for aid in {link["account_id"] for link in links} - {account["account_id"]}:
                accounts.append(dict(_ACCOUNT, account_id=aid, name=f"OtherAccount{aid}"))
            for pid in {link["profile_id"] for link in links} - {profile["profile_id"]}:
                profiles.append(dict(_PROFILE, profile_id=pid, name=f"OtherProfile{pid}"))
        self.answers.extend([
            ("help_account", accounts),
            ("help_profile", profiles),
            ("help_profileaccount", list(links)),
            ("help_configure", [{"paramname": "LoggingLevel", "paramvalue": level}]),
        ])
        if profile:
            self.answers.append(("help_principalprofile", list(grants)))

    def existing(self, **kw):
        self.data(_ACCOUNT, _PROFILE, [_LINK], **kw)

    def query(self, conn, sql):
        self.assertIs(conn, self.conn)
        if "SERVERPROPERTY" in sql:
            return {"rows": [self.caps], "columns": list(self.caps)}
        action, rows = self.answers.pop(0)
        self.assertEqual(sql, f"EXEC dbo.sysmail_{action}_sp")
        columns = {
            "help_account": ["account_id", "name", "username"],
            "help_profile": ["profile_id", "name"],
            "help_profileaccount": ["profile_id", "account_id", "sequence_number"],
            "help_principalprofile": ["profile_id", "principal_id", "principal_name", "is_default"],
            "help_configure": ["paramname", "paramvalue"],
        }
        return {"rows": rows, "columns": columns[action]}

    def commands(self):
        return [call.args for call in self.cursor.execute.call_args_list if "sysmail_" in call.args[0]]

    def test_virtual(self):
        with patch.object(api, "is_windows", return_value=False):
            self.assertFalse(api.__virtual__()[0])
        self.assertEqual(state.__virtual__(), state.__virtualname__)

    def test_guards(self):
        for result in (api.manage(**_CONFIG), api.manage(**_CONFIG, test=1),
                       state.absent("Ops", "Alerts"), state.absent("Ops", "Alerts", allow_drop=1),
                       api.manage("Ops", "Alerts", ensure="delete", test=True),
                       api.manage("Ops", "bad\nname", test=True)):
            self.assertFalse(result["result"])
        self.connect.assert_not_called()

    def test_disabled_feature_edition_and_permissions(self):
        for setting in (dict(major=10), dict(engine=4), dict(is_admin=0),
                        dict(enabled=0), dict(broker=0), dict(provider=None)):
            with patch.dict(self.caps, setting):
                self.assertFalse(state.managed(**_CONFIG)["result"])
        self.cursor.execute.assert_not_called()

    def test_create_preview_apply_repeat(self):
        self.opts["test"] = True
        self.data()
        preview = state.managed(**_CONFIG)
        self.assertIsNone(preview["result"], preview)
        self.assertTrue(preview["changes"]["account"]["new"]["enable_ssl"])
        self.cursor.execute.assert_not_called()
        self.opts["test"] = False
        self.data()
        self.existing()
        result = state.managed(**_CONFIG)
        self.assertTrue(result["result"], result)
        self.assertEqual(result["changes"], preview["changes"])
        self.conn.commit.assert_called_once()
        self.existing()
        repeated = state.managed(**_CONFIG)
        self.assertTrue(repeated["result"], repeated)
        self.assertEqual(repeated["changes"], {})
        self.assertEqual(len(self.commands()), 3)
        for (sql, params), suffix in zip(self.commands(), ("add_account", "add_profile", "add_profileaccount")):
            self.assertIn(f"dbo.sysmail_{suffix}_sp", sql)
            self.assertIn("THROW", sql)
            self.assertEqual(sql.count("?"), len(params))
            self.assertNotIn(_HOST, sql)
        self.assertFalse(self.answers)

    def test_update_preserves_tls_port_and_custom_display_name(self):
        old = dict(_ACCOUNT, display_name="O'Brien", port=2525, enable_ssl=0)
        self.data(old, _PROFILE, [_LINK])
        self.data(dict(old, use_default_credentials=1), _PROFILE, [_LINK])
        result = state.managed(**config(use_default_credentials=True))
        self.assertTrue(result["result"], result)
        self.assertEqual(set(result["changes"]), {"account"})
        sql, params = self.commands()[0]
        self.assertIn("update_account", sql)
        self.assertNotIn("O'Brien", sql)
        self.assertIn("O'Brien", params)
        self.assertIn(2525, params)
        self.assertFalse(result["changes"]["account"]["new"]["enable_ssl"])

    def test_profile_and_account_description(self):
        description = "SQL reports"
        self.existing()
        self.data(dict(_ACCOUNT, description=description), dict(_PROFILE, description=description), [_LINK])
        result = state.managed(**config(description=description))
        self.assertTrue(result["result"], result)
        self.assertEqual(set(result["changes"]), {"profile", "account"})
        self.assertIn("update_profile", self.commands()[1][0])

    def test_global_logging_only_if_explicit(self):
        self.existing()
        self.existing(level="3")
        result = state.managed(**config(logging_level="Verbose"))
        self.assertTrue(result["result"], result)
        self.assertEqual(set(result["changes"]), {"logging_level"})
        self.assertEqual(self.commands()[0][1], ("LoggingLevel", "3"))

    def test_append_to_profile_without_reordering(self):
        other = dict(_LINK, account_id=10, sequence_number=8)
        self.data(_ACCOUNT, _PROFILE, [other])
        self.data(_ACCOUNT, _PROFILE, [other, dict(_LINK, sequence_number=9)])
        result = state.managed(**_CONFIG)
        self.assertTrue(result["result"], result)
        self.assertEqual(self.commands()[0][1][0], 9)
        self.assertEqual(len(self.commands()), 1)

    def test_rollback_on_procedure_failure(self):
        self.data()
        self.cursor.execute.side_effect = [None, None, RuntimeError("profile creation failed")]
        result = state.managed(**_CONFIG)
        self.assertFalse(result["result"])
        self.assertEqual(result["changes"], {})
        self.assertNotIn("profile creation failed", result["comment"])
        self.assertIn("Check the target", result["comment"])
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_rollback_on_failed_verification(self):
        self.data()
        self.data()
        result = state.managed(**_CONFIG)
        self.assertFalse(result["result"])
        self.assertIn("verification", result["comment"])
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_protect_smtp_credentials(self):
        for _ in range(2):
            self.data(dict(_ACCOUNT, username="private-user"), _PROFILE, [_LINK])
        info = api.info("Ops", "Alerts")
        self.assertTrue(info["item"]["state"]["external_credentials"])
        self.assertNotIn("private-user", str(info))
        result = state.managed(**config(tcp_port=465))
        self.assertFalse(result["result"])
        self.assertNotIn("private-user", str(result))
        self.assertFalse(self.commands())

    def test_shared_account_change_refused(self):
        self.data(_ACCOUNT, _PROFILE, [_LINK, dict(_LINK, profile_id=9)])
        result = state.managed(**config(tcp_port=2525))
        self.assertFalse(result["result"])
        self.assertIn("another profile", result["comment"])
        self.assertFalse(self.commands())

    def test_shared_granted_or_unrelated_objects_cannot_be_removed(self):
        self.data(_ACCOUNT, _PROFILE, [_LINK, dict(_LINK, account_id=9)])
        self.data(_ACCOUNT, _PROFILE, [_LINK, dict(_LINK, profile_id=9)])
        self.existing(grants=[{"profile_id": 3}])
        self.data(_ACCOUNT, _PROFILE)
        self.data(_ACCOUNT)
        for _ in range(5):
            self.assertFalse(state.absent("Ops", "Alerts", allow_drop=True)["result"])
        self.assertFalse(self.commands())

    def test_drop_dedicated_pair_and_repeat(self):
        self.existing()
        self.data()
        self.data()
        result = state.absent("Ops", "Alerts", allow_drop=True)
        self.assertTrue(result["result"], result)
        self.assertEqual(len(self.commands()), 3)
        for (sql, _), suffix in zip(self.commands(), ("profileaccount", "profile", "account")):
            self.assertIn(f"sysmail_delete_{suffix}_sp", sql)
        self.assertEqual(state.absent("Ops", "Alerts", allow_drop=True)["changes"], {})

    def test_invalid_inputs(self):
        for invalid in (dict(tcp_port=True), dict(tcp_port=70000), dict(enable_ssl=0),
                        dict(logging_level="debug"), dict(email_address="bad"),
                        dict(reply_to_address="b@x\nbcc:evil"), dict(display_name=" "),
                        dict(mail_server_name="bad ;"), dict(use_default_credentials="true")):
            self.data()
            result = state.managed(**config(**invalid))
            self.assertFalse(result["result"], invalid)
        self.assertFalse(self.commands())

    def test_provider_errors_are_private(self):
        self.connect.side_effect = ValueError("synthetic-provider-marker")
        for response in (api.info("Ops", "Alerts"), state.managed(**_CONFIG)):
            self.assertIs(response["result"], False)
            self.assertNotIn("synthetic-provider-marker", str(response))

    def test_removal_requires_unambiguous_ownership(self):
        for account, profile, links, grants in (
            (None, _PROFILE, [dict(_LINK, account_id=None)], []),
            (_ACCOUNT, _PROFILE, [_LINK, _LINK], []),
            (_ACCOUNT, _PROFILE, [_LINK], [{"profile_id": None}]),
            (_ACCOUNT, _PROFILE, [dict(_LINK, profile_name="Foreign")], []),
            (_ACCOUNT, _PROFILE, [dict(_LINK, account_name="Foreign")], []),
        ):
            with self.subTest(links=links, grants=grants):
                self.answers.clear()
                self.data(account, profile, links, grants)
                result = state.absent("Ops", "Alerts", allow_drop=True)
                self.assertIs(result["result"], False)
                self.assertFalse(self.commands())
        self.conn.commit.assert_not_called()

    def test_shadow_names_are_not_absence(self):
        self.opts["test"] = True
        for shadow in ("Ops ", "ops", "Ｏps", "Ops\u0301"):
            with self.subTest(shadow=shadow):
                self.answers.clear()
                self.data(dict(_ACCOUNT, name=shadow))
                result = state.absent("Ops", "Alerts", allow_drop=True)
                self.assertIs(result["result"], False)
                self.assertIn("unambiguous", result["comment"])
        self.cursor.execute.assert_not_called()

    def test_delete_uses_only_verified_ids(self):
        self.existing()
        self.opts["test"] = True
        preview = state.absent("Ops", "Alerts", allow_drop=True)
        self.assertIsNone(preview["result"])
        self.cursor.execute.assert_not_called()
        self.existing()
        self.data()
        self.opts["test"] = False
        applied = state.absent("Ops", "Alerts", allow_drop=True)
        self.assertIs(applied["result"], True)
        self.assertEqual(preview["changes"], applied["changes"])
        self.assertEqual([args for _, args in self.commands()], [(7, 3), (3,), (7,)])
        for sql, _ in self.commands():
            self.assertNotIn("_name =", sql)
            self.assertIn("_id =", sql)

    def test_verification_pins_identity_and_preserved_settings(self):
        for changed in (dict(account_id=9), dict(enable_ssl=0)):
            with self.subTest(changed=changed):
                self.existing()
                account = dict(_ACCOUNT, port=587, **changed)
                self.data(account, _PROFILE, [dict(_LINK, account_id=account["account_id"])])
                result = state.managed(**config(tcp_port=587))
                self.assertIs(result["result"], False)
                self.assertIn("verification", result["comment"])
                self.assertFalse(result["changes"])
        self.conn.commit.assert_not_called()

    def test_renamed_pair_does_not_verify_removal(self):
        self.existing()
        self.data(dict(_ACCOUNT, name="Renamed"), dict(_PROFILE, name="NewProfile"))
        result = state.absent("Ops", "Alerts", allow_drop=True)
        self.assertIs(result["result"], False)
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_missing_grant_result_set_cannot_authorize_removal(self):
        def missing(conn, sql):
            data = self.query(conn, sql)
            if "help_principalprofile" in sql:
                data["columns"] = []
            return data

        self.existing()
        self.data()
        with patch.object(mail, "execute_query", missing):
            result = state.absent("Ops", "Alerts", allow_drop=True)
        self.assertIs(result["result"], False)
        self.assertFalse(self.commands())
        self.conn.commit.assert_not_called()

    def test_present_cannot_expand_access_or_repurpose_shared_objects(self):
        for links, grants, changes in (
            ([dict(_LINK, profile_id=8)], [], {}),
            ([], [{"profile_id": 3}], {}),
            ([_LINK], [{"profile_id": 3}], {"tcp_port": 587}),
            ([_LINK, dict(_LINK, account_id=10)], [], {"description": "Other"}),
        ):
            with self.subTest(links=links, grants=grants):
                for preview in (True, False):
                    self.opts["test"] = preview
                    self.data(_ACCOUNT, _PROFILE, links, grants)
                    response = state.managed(**config(**changes))
                    self.assertIs(response["result"], False)
                    self.assertFalse(response["changes"])
                    self.assertFalse(self.commands())

    def test_shared_matching_pair_is_read_only(self):
        for preview in (True, False):
            self.opts["test"] = preview
            self.data(_ACCOUNT, _PROFILE, [_LINK, dict(_LINK, profile_id=8)], [{"profile_id": 3}])
            result = state.managed(**_CONFIG)
            self.assertIs(result["result"], True)
            self.assertEqual(result["changes"], {})
        self.assertFalse(self.commands())
        self.conn.commit.assert_not_called()

    def test_bad_evidence_does_not_authorize_changes(self):
        self.opts["test"] = True
        for key in ("broker", "enabled"):
            with self.subTest(key=key), patch.dict(self.caps, {key: "0"}):
                self.answers.clear()
                self.data()
                self.assertIs(state.managed(**_CONFIG)["result"], False)
        for invalid in (dict(username=0), dict(enable_ssl="0"), dict(use_default_credentials=None)):
            with self.subTest(invalid=invalid):
                self.answers.clear()
                self.data(dict(_ACCOUNT, **invalid), _PROFILE, [_LINK])
                self.assertIs(state.absent("Ops", "Alerts", allow_drop=True)["result"], False)
        self.cursor.execute.assert_not_called()

    def test_removal_cannot_leave_orphan_link(self):
        self.existing()
        self.data(links=[_LINK])
        result = state.absent("Ops", "Alerts", allow_drop=True)
        self.assertIs(result["result"], False)
        self.conn.commit.assert_not_called()

    def test_append_verifies_order_and_existing_members(self):
        for new_id, sequence in ((10, 1), (11, 9)):
            with self.subTest(new_id=new_id, sequence=sequence):
                other = dict(_LINK, account_id=10, sequence_number=8)
                self.data(_ACCOUNT, _PROFILE, [other])
                self.data(_ACCOUNT, _PROFILE, [dict(other, account_id=new_id),
                                              dict(_LINK, sequence_number=sequence)])
                result = state.managed(**_CONFIG)
                self.assertIs(result["result"], False)
                self.assertFalse(result["changes"])
        self.conn.commit.assert_not_called()

    def test_info_returns_only_public_fields(self):
        self.existing()
        original = mail.snapshot

        def traced(*args, **kwargs):
            return dict(original(*args, **kwargs), internal="private-marker")

        with patch.object(mail, "snapshot", traced):
            result = api.info("Ops", "Alerts")
        self.assertIs(result["result"], True)
        self.assertEqual(set(result), {"result", "exists", "item"})
        self.assertEqual(set(result["item"]), {"id", "scope", "state", "settings"})
        self.assertEqual(set(result["item"]["state"]), {
            "enabled", "broker", "account", "profile", "external_credentials",
            "linked", "other_accounts", "other_profiles", "granted", "next_sequence",
            "logging_level", "sequence_number", "public_profile", "default_profile", "private_grants",
        })

    def test_deferred_provider_failure_rolls_back_without_disclosure(self):
        self.existing()
        self.cursor.nextset.side_effect = RuntimeError("synthetic-provider-marker")
        result = state.absent("Ops", "Alerts", allow_drop=True)
        self.assertIs(result["result"], False)
        self.assertEqual(result["changes"], {})
        self.assertNotIn("synthetic-provider-marker", str(result))
        self.assertEqual(len(self.commands()), 1)
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_conflicting_global_logging_evidence_is_not_a_noop(self):
        self.existing()
        self.answers[3][1].append({"paramname": "LoggingLevel", "paramvalue": "3"})
        response = api.manage(**config(logging_level="Extended"), test=True)
        self.assertIs(response["result"], False)
        self.assertFalse(response["changes"])
        self.cursor.execute.assert_not_called()

    def test_exact_name_with_shadow_cannot_authorize_deletion(self):
        for index, shadow in (
            (0, dict(_ACCOUNT, name="Ops ", account_id=8)),
            (1, dict(_PROFILE, name="alerts", profile_id=4)),
        ):
            with self.subTest(index=index):
                self.answers.clear()
                self.existing()
                self.answers[index][1].append(shadow)
                result = state.absent("Ops", "Alerts", allow_drop=True)
                self.assertIs(result["result"], False)
                self.assertIn("unambiguous", result["comment"])
                self.assertFalse(self.commands())
        self.conn.commit.assert_not_called()

    def test_absence_requires_both_objects_missing(self):
        self.data()
        self.answers.append(("help_principalprofile", []))
        missing = api.info("Ops", "Alerts")
        self.assertTrue(missing["result"])
        self.assertFalse(missing["exists"])
        self.assertIsNone(missing["item"])
        self.data(profile=_PROFILE)
        survivor = api.info("Ops", "Alerts")
        self.assertTrue(survivor["exists"])
        self.assertIsNone(survivor["item"]["settings"])
        self.assertFalse(survivor["item"]["state"]["linked"])

    def test_commit_error_is_not_an_applied_plan(self):
        self.data()
        self.existing()
        self.conn.commit.side_effect = TimeoutError("private-marker")
        reply = api.manage(**_CONFIG, confirm=True)
        self.assertEqual(reply["status"], "uncertain")
        self.assertEqual(reply["error"]["stage"], "commit")
        self.assertNotIn("private-marker", str(reply))
        self.assertEqual(reply["changes"], {})
        self.conn.commit.assert_called_once()

    def test_settings_preview_is_immutable_and_secret_free(self):
        self.existing()
        args = config(tcp_port=587, enable_ssl=False)
        original = args["settings"].copy()
        preview = api.manage(**args, test=True)
        self.assertEqual(args["settings"], original)
        self.assertEqual(preview["status"], "planned")
        self.assertEqual(preview["changes"], {})
        self.assertEqual(preview["plan"]["account"]["new"]["tcp_port"], 587)
        self.assertIs(preview["plan"]["account"]["new"]["enable_ssl"], False)
        self.cursor.execute.assert_not_called()
