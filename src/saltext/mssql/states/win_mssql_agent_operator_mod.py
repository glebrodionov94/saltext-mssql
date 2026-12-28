"""Ensure a local SQL Agent operator exists or is removed."""

from saltext.mssql.utils import _agent_plans
from saltext.mssql.utils import _operation

__virtualname__ = "win_mssql_agent_operator"
_FUNCTION = "win_mssql_agent.manage_operator"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def present(name, instance_name="MSSQLSERVER", email_address=None, enabled=None):
    """Ensure an operator exists, managing only the specified properties."""
    test = __opts__.get("test", False)
    reply = _agent_plans.submit(
        __salt__[_FUNCTION],
        test,
        "present",
        name=name,
        instance_name=instance_name,
        email_address=email_address,
        enabled=enabled,
    )
    return _operation.state(name, reply, test)


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove an operator and its associated notifications with explicit consent."""
    test = __opts__.get("test", False)
    reply = _agent_plans.submit(
        __salt__[_FUNCTION],
        test,
        "absent",
        allow_drop,
        name=name,
        instance_name=instance_name,
    )
    return _operation.state(name, reply, test)
