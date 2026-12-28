"""Manage email notifications between local SQL Agent alerts and operators."""

from saltext.mssql.utils import _agent_plans
from saltext.mssql.utils import _operation

__virtualname__ = "win_mssql_agent_notification"
_FUNCTION = "win_mssql_agent.manage_email_notification"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def email_present(name, operator_name, instance_name="MSSQLSERVER"):
    """Subscribe the operator to email for the alert named by name."""
    test = __opts__.get("test", False)
    reply = _agent_plans.submit(
        __salt__[_FUNCTION],
        test,
        "present",
        alert_name=name,
        operator_name=operator_name,
        instance_name=instance_name,
    )
    return _operation.state(name, reply, test)


def email_absent(name, operator_name, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove email only, preserving other notification methods for the pair."""
    test = __opts__.get("test", False)
    reply = _agent_plans.submit(
        __salt__[_FUNCTION],
        test,
        "absent",
        allow_drop,
        alert_name=name,
        operator_name=operator_name,
        instance_name=instance_name,
    )
    return _operation.state(name, reply, test)
