"""Opt-in SQL Agent lifecycle on an isolated local Windows SQL Server instance."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from saltext.mssql.modules import win_mssql_agent_mod as agent
from saltext.mssql.states import win_mssql_agent_alert_mod as alert
from saltext.mssql.states import win_mssql_agent_notification_mod as notification
from saltext.mssql.states import win_mssql_agent_operator_mod as operator

_INSTANCE = os.environ.get("SALTEXT_MSSQL_AGENT_TEST_INSTANCE")


@unittest.skipUnless(os.name == "nt" and _INSTANCE, "Requires an opted-in Windows test instance")
class AgentIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(agent, "__pillar__", {}, create=True))
        self.opts = {"test": False}
        functions = {
            "win_mssql_agent.manage_operator": agent.manage_operator,
            "win_mssql_agent.manage_alert": agent.manage_alert,
            "win_mssql_agent.manage_email_notification": agent.manage_email_notification,
        }
        for state in (operator, alert, notification):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))

    def remove(self, state, name):
        result = state.absent(name, instance_name=_INSTANCE, allow_drop=True)
        self.assertIs(result["result"], True, result)

    def test_agent_lifecycle(self):
        suffix = uuid4().hex
        recipient = "SaltextOperator_" + suffix
        event = "SaltextAlert_" + suffix
        for read, name in ((agent.operator_info, recipient), (agent.alert_info, event)):
            info = read(name, instance_name=_INSTANCE)
            self.assertIs(info["result"], True, info)
            self.assertIs(info["exists"], False)

        def changed(function, *args, **kwargs):
            result = function(*args, instance_name=_INSTANCE, **kwargs)
            self.assertIs(result["result"], True, result)
            self.assertTrue(result["changes"], result)
            repeat = function(*args, instance_name=_INSTANCE, **kwargs)
            self.assertIs(repeat["result"], True, repeat)
            self.assertEqual(repeat["changes"], {})

        self.opts["test"] = True
        preview = operator.present(recipient, instance_name=_INSTANCE)
        self.assertIsNone(preview["result"], preview)
        self.assertFalse(agent.operator_info(recipient, _INSTANCE)["exists"])
        self.opts["test"] = False

        self.addCleanup(self.remove, operator, recipient)
        changed(operator.present, recipient, email_address="first@example.invalid")
        changed(operator.present, recipient, email_address="second@example.invalid")
        self.addCleanup(self.remove, alert, event)
        changed(alert.present, event, severity=17, enabled=False)
        changed(alert.present, event, message_id=825)
        self.assertFalse(agent.alert_info(event, _INSTANCE)["alert"]["enabled"])
        changed(notification.email_present, event, recipient)
        changed(alert.present, event, severity=17)
        self.assertTrue(agent.notification_info(event, recipient, _INSTANCE)["exists"])
        changed(notification.email_absent, event, recipient, allow_drop=True)
        changed(alert.absent, event, allow_drop=True)
        changed(operator.absent, recipient, allow_drop=True)
