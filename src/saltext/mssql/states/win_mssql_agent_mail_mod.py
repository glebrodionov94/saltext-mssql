"""Manage SQL Server Agent mail settings without restarting the service."""

from saltext.mssql.utils._instance_state import apply as _apply

__virtualname__ = "win_mssql_agent_mail"
_FUNCTION = "win_mssql_agent_mail.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def managed(name, enabled=True, profile_name=None, instance_name="MSSQLSERVER",
            save_in_sent_folder=None):
    """
    Select an existing profile, or set enabled=False and omit profile_name to disable.

    Test mode previews drift. Matching configuration succeeds without changes.
    Schedule SQL Server Agent restarts separately. The name is a state label.

    .. code-block:: yaml

        agent-notifications:
          win_mssql_agent_mail.managed:
            - profile_name: Ops
            - instance_name: MSSQLSERVER
    """
    return _apply(name, __salt__[_FUNCTION], __opts__, enabled=enabled,
                  profile_name=profile_name, instance_name=instance_name,
                  save_in_sent_folder=save_in_sent_folder)
