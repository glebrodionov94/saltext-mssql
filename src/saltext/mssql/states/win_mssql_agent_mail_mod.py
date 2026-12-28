"""Manage SQL Server Agent mail settings without restarting the service."""

from saltext.mssql.utils import _operation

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
    test = __opts__.get("test", False)
    try:
        if type(test) is not bool:
            raise ValueError
        reply = __salt__[_FUNCTION](enabled=enabled, profile_name=profile_name,
                                    instance_name=instance_name, save_in_sent_folder=save_in_sent_folder,
                                    test=test, confirm=not test)
    except Exception:
        reply = _operation.outcome("failed", "Agent mail operation failed; inspect before retrying")
    ret = _operation.state(name, reply, test)
    if isinstance(reply, dict):
        if type(reply.get("restart_required")) is bool:
            ret["restart_required"] = reply["restart_required"]
        if reply.get("activation") in ("unknown", "restart_required", "restart_after_apply", "inspect"):
            ret["activation"] = reply["activation"]
    return ret
