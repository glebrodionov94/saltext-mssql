"""Manage a dedicated local replication Distributor and Publisher."""

from saltext.mssql.utils._instance_state import apply as _instance_apply

__virtualname__ = "win_mssql_replication"
_FUNCTION = "win_mssql_replication.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def _apply(name, **kwargs):
    """Keep procedure evidence outside changes without parsing the provider comment."""
    evidence = {}

    def manage(**request):
        response = __salt__[_FUNCTION](**request)
        for key in ("status", "error_code", "progress"):
            if key in response:
                evidence[key] = response[key]
        return response

    result = _instance_apply(name, manage, __opts__, instance_name=name, **kwargs)
    result.update(evidence)
    return result


def present(name, working_directory, database="distribution", admin_link_profile=None):
    """
    Configure the local Distributor. A profile is used only for initial setup.
    A match makes no changes. Preview reports the plan without writing. A failed
    component check returns False with a diagnostic status. Inspect progress
    before retrying an attempted procedure.

    .. code-block:: yaml

        ERP:
          win_mssql_replication.present:
            - working_directory: D:/Replication/Snapshots
    """
    return _apply(
        name, database=database,
        working_directory=working_directory, admin_link_profile=admin_link_profile,
    )


def absent(name, database="distribution", allow_drop=False):
    """
    Drop a dedicated local distribution database and configuration after dependency checks.
    With explicit drop consent an absent configuration makes no changes. Preview never
    writes. A failed component check is an error, not proof of an absent Distributor.

    .. code-block:: yaml

        ERP:
          win_mssql_replication.absent:
            - allow_drop: true
    """
    return _apply(
        name, database=database,
        ensure="absent", allow_drop=allow_drop,
    )
