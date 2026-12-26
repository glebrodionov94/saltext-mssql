"""Manage local SQL Agent event alerts."""

from saltext.mssql.utils._agent_state import apply_agent_state as _apply

__virtualname__ = "win_mssql_agent_alert"
_FUNCTION = "win_mssql_agent.manage_alert"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def present(name, instance_name="MSSQLSERVER", severity=None, message_id=None, enabled=None):
    """Ensure an event alert exists with exactly one selector."""
    return _apply(
        name,
        __salt__[_FUNCTION],
        __opts__,
        "present",
        name=name,
        instance_name=instance_name,
        severity=severity,
        message_id=message_id,
        enabled=enabled,
    )


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove an event alert and its associated notifications with explicit consent."""
    return _apply(
        name,
        __salt__[_FUNCTION],
        __opts__,
        "absent",
        allow_drop,
        name=name,
        instance_name=instance_name,
    )
