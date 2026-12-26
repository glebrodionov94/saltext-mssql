"""Manage email notifications between local SQL Agent alerts and operators."""

from saltext.mssql.utils._agent_state import apply_agent_state as _apply

__virtualname__ = "win_mssql_agent_notification"
_FUNCTION = "win_mssql_agent.manage_email_notification"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def email_present(name, operator_name, instance_name="MSSQLSERVER"):
    """Subscribe the operator to email for the alert named by name."""
    return _apply(
        name,
        __salt__[_FUNCTION],
        __opts__,
        "present",
        alert_name=name,
        operator_name=operator_name,
        instance_name=instance_name,
    )


def email_absent(name, operator_name, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove email only, preserving other notification methods for the pair."""
    return _apply(
        name,
        __salt__[_FUNCTION],
        __opts__,
        "absent",
        allow_drop,
        alert_name=name,
        operator_name=operator_name,
        instance_name=instance_name,
    )
