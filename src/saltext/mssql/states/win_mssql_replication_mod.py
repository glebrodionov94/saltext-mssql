"""Manage a dedicated local replication Distributor and Publisher."""

from saltext.mssql.utils._ha_state import run as _run

__virtualname__ = "win_mssql_replication"
_FUNCTION = "win_mssql_replication.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def present(name, working_directory, database="distribution", admin_link_profile=None,
            instance_name="MSSQLSERVER"):
    """
    Configure the local Distributor. A profile is used only for initial setup.
    A match makes no changes. Preview reports the plan without writing. A failed
    component check returns False with a diagnostic status. Inspect progress
    before retrying an attempted procedure.

    .. code-block:: yaml

        local_distribution:
          win_mssql_replication.present:
            - instance_name: ERP
            - working_directory: D:/Replication/Snapshots
    """
    return _run(
        name, __salt__[_FUNCTION], __opts__, database=database, instance_name=instance_name,
        working_directory=working_directory, admin_link_profile=admin_link_profile,
    )


def absent(name, database="distribution", allow_drop=False, instance_name="MSSQLSERVER"):
    """
    Drop a dedicated local distribution database and configuration after dependency checks.
    With explicit drop consent an absent configuration makes no changes. Preview never
    writes. A failed component check is an error, not proof of an absent Distributor.

    .. code-block:: yaml

        local_distribution:
          win_mssql_replication.absent:
            - instance_name: ERP
            - allow_drop: true
    """
    return _run(
        name, __salt__[_FUNCTION], __opts__, database=database, instance_name=instance_name,
        ensure="absent", allow_drop=allow_drop,
    )
