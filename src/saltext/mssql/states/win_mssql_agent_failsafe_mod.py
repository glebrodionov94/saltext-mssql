"""Manage local SQL Server Agent failsafe configuration."""

from saltext.mssql.utils import _agent_plans
from saltext.mssql.utils import _operation

__virtualname__ = "win_mssql_agent_failsafe"


def __virtual__():
    if "win_mssql_agent.manage_failsafe" not in __salt__:
        return False, "win_mssql_agent is unavailable"
    return __virtualname__


def managed(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    notification_method=None,
    allow_replace=False,
    allow_drop=False,
):
    """Manage the named assignment. Replacement requires allow_replace=True.

    Preview plans changes without writing. Matching name and mask return
    success without changes; cached addresses and delivery are not verified.

    .. code-block:: yaml

        agent_fallback:
          win_mssql_agent_failsafe.managed:
            - name: DBA
            - notification_method: NotifyEmail
    """
    test = __opts__.get("test", False)
    reply = _agent_plans.submit(
        __salt__["win_mssql_agent.manage_failsafe"],
        test,
        ensure,
        name=name,
        instance_name=instance_name,
        notification_method=notification_method,
        allow_replace=allow_replace,
        allow_drop=allow_drop,
    )
    return _operation.state(name, reply, test)
