"""Ensure a local SQL Agent operator exists or is removed."""

from saltext.mssql.utils._agent_state import apply_agent_state as _apply

__virtualname__ = "win_mssql_agent_operator"
_FUNCTION = "win_mssql_agent.manage_operator"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def present(name, instance_name="MSSQLSERVER", email_address=None, enabled=None):
    """Ensure an operator exists, managing only the specified properties."""
    return _apply(
        name,
        __salt__[_FUNCTION],
        __opts__,
        "present",
        name=name,
        instance_name=instance_name,
        email_address=email_address,
        enabled=enabled,
    )


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove an operator and its associated notifications with explicit consent."""
    return _apply(
        name,
        __salt__[_FUNCTION],
        __opts__,
        "absent",
        allow_drop,
        name=name,
        instance_name=instance_name,
    )
