"""Manage a dedicated local replication Distributor and Publisher."""

from saltext.mssql.utils._instance_state import apply as _apply

__virtualname__ = "win_mssql_replication"
_FUNCTION = "win_mssql_replication.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def present(name, working_directory, database="distribution", admin_link_profile=None):
    """Use the local instance name. A profile is used only for initial distributor setup."""
    return _apply(
        name, __salt__[_FUNCTION], __opts__, instance_name=name, database=database,
        working_directory=working_directory, admin_link_profile=admin_link_profile,
    )


def absent(name, database="distribution", allow_drop=False):
    """Drop the dedicated local distribution configuration with dependency checks."""
    return _apply(
        name, __salt__[_FUNCTION], __opts__, instance_name=name, database=database,
        ensure="absent", allow_drop=allow_drop,
    )
