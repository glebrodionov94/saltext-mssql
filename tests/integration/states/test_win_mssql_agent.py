"""Opt-in SQL Agent lifecycle on an isolated local Windows SQL Server instance."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from saltext.mssql.modules import win_mssql_agent_mod as agent
from saltext.mssql.states import win_mssql_agent_alert_mod as alert
from saltext.mssql.states import win_mssql_agent_failsafe_mod as failsafe
from saltext.mssql.states import win_mssql_agent_job_mod as job
from saltext.mssql.states import win_mssql_agent_notification_mod as notification
from saltext.mssql.states import win_mssql_agent_operator_mod as operator
from saltext.mssql.states import win_mssql_agent_schedule_mod as schedule

_INSTANCE = os.environ.get("SALTEXT_MSSQL_AGENT_TEST_INSTANCE")


@unittest.skipUnless(os.name == "nt" and _INSTANCE, "Requires an opted-in Windows test instance")
class AgentIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(agent, "__pillar__", {}, create=True))
        self.opts = {"test": False}
        functions = {
            "win_mssql_agent.manage_job": agent.manage_job,
            "win_mssql_agent.manage_step": agent.manage_step,
            "win_mssql_agent.manage_schedule": agent.manage_schedule,
            "win_mssql_agent.manage_attachment": agent.manage_attachment,
            "win_mssql_agent.manage_failsafe": agent.manage_failsafe,
            "win_mssql_agent.manage_operator": agent.manage_operator,
            "win_mssql_agent.manage_alert": agent.manage_alert,
            "win_mssql_agent.manage_email_notification": agent.manage_email_notification,
        }
        for state in (operator, alert, notification, job, schedule, failsafe):
            self.enterContext(patch.object(state, "__opts__", self.opts, create=True))
            self.enterContext(patch.object(state, "__salt__", functions, create=True))

    def remove(self, state, name):
        result = state.absent(name, instance_name=_INSTANCE, allow_drop=True)
        self.assertIs(result["result"], True, result)

    def changed(self, function, *args, **kwargs):
        result = function(*args, instance_name=_INSTANCE, **kwargs)
        self.assertIs(result["result"], True, result)
        self.assertTrue(result["changes"], result)
        repeat = function(*args, instance_name=_INSTANCE, **kwargs)
        self.assertIs(repeat["result"], True, repeat)
        self.assertEqual(repeat["changes"], {})

    def test_agent_lifecycle(self):
        suffix = uuid4().hex
        recipient = "SaltextOperator_" + suffix
        event = "SaltextAlert_" + suffix
        for read, name in ((agent.operator_info, recipient), (agent.alert_info, event)):
            info = read(name, instance_name=_INSTANCE)
            self.assertIs(info["result"], True, info)
            self.assertIs(info["exists"], False)

        self.opts["test"] = True
        preview = operator.present(recipient, instance_name=_INSTANCE)
        self.assertIsNone(preview["result"], preview)
        self.assertFalse(agent.operator_info(recipient, _INSTANCE)["exists"])
        self.opts["test"] = False

        self.addCleanup(self.remove, operator, recipient)
        self.changed(operator.present, recipient, email_address="first@example.invalid")
        self.changed(operator.present, recipient, email_address="second@example.invalid")
        self.addCleanup(self.remove, alert, event)
        self.changed(alert.present, event, severity=17, enabled=False)
        self.changed(alert.present, event, message_id=825)
        self.assertFalse(agent.alert_info(event, _INSTANCE)["alert"]["enabled"])
        self.changed(notification.email_present, event, recipient)
        self.changed(alert.present, event, severity=17)
        self.assertTrue(agent.notification_info(event, recipient, _INSTANCE)["exists"])
        self.changed(notification.email_absent, event, recipient, allow_drop=True)
        self.changed(alert.absent, event, allow_drop=True)
        self.changed(operator.absent, recipient, allow_drop=True)

    def test_job_lifecycle(self):
        suffix = uuid4().hex
        name = "SaltextJob_" + suffix
        timer = "SaltextSchedule_" + suffix
        for read, key in ((agent.job_info, name), (agent.schedule_info, timer)):
            info = read(key, instance_name=_INSTANCE)
            self.assertIs(info["result"], True, info)
            self.assertIs(info["exists"], False)

        # Cleanup runs in reverse order. Removing the job also detaches its schedules.
        self.addCleanup(self.remove, schedule, timer)
        self.addCleanup(self.remove, job, name)
        self.changed(job.present, name, description="Saltext integration")
        self.assertFalse(agent.job_info(name, _INSTANCE)["job"]["enabled"])
        self.changed(job.step_present, "Check", name, command="SELECT 1", database_name="master")
        self.changed(job.step_present, "Check", name, command="SELECT 2", retry_attempts=1)
        self.assertNotIn("command", agent.step_info("Check", name, _INSTANCE)["step"])
        self.changed(schedule.present, timer, frequency="daily", start_time="01:30:00")
        self.changed(schedule.attached, timer, name)
        self.changed(
            schedule.present,
            timer,
            frequency="weekly",
            weekdays=["mon", "fri"],
            start_time="02:00:00",
        )
        self.assertTrue(agent.attachment_info(timer, name, _INSTANCE)["exists"])
        self.changed(schedule.detached, timer, name, allow_drop=True)
        self.changed(schedule.absent, timer, allow_drop=True)
        self.changed(job.step_absent, "Check", name, allow_drop=True)
        self.changed(job.absent, name, allow_drop=True)

    def clear_failsafe(self, name):
        result = failsafe.managed(
            name, instance_name=_INSTANCE, ensure="absent", allow_drop=True
        )
        self.assertIs(result["result"], True, result)

    @unittest.skipUnless(
        os.environ.get("SALTEXT_MSSQL_TEST_FAILSAFE") == "1",
        "Requires separate opt-in for instance-wide fail-safe configuration",
    )
    def test_failsafe_lifecycle(self):
        before = agent.failsafe_info(_INSTANCE)
        self.assertIs(before["result"], True, before)
        if before["exists"]:
            self.skipTest("An existing fail-safe operator must be preserved")
        name = "SaltextFailsafe_" + uuid4().hex
        self.addCleanup(self.remove, operator, name)
        self.changed(operator.present, name, email_address="test@example.invalid")
        self.addCleanup(self.clear_failsafe, name)
        self.changed(failsafe.managed, name, notification_method="NotifyEmail")
        self.assertEqual(agent.failsafe_info(_INSTANCE)["failsafe"]["name"], name)
        self.changed(failsafe.managed, name, ensure="absent", allow_drop=True)
        self.assertFalse(agent.failsafe_info(_INSTANCE)["exists"])
