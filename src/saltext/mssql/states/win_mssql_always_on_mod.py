"""Configure the local Always On service setting without restarting SQL Server."""

from saltext.mssql.utils._ha_state import run as _run

__virtualname__ = "win_mssql_always_on"


def __virtual__():
    if "win_mssql.always_on" not in __salt__:
        return False, "win_mssql.always_on is unavailable"
    return __virtualname__


def managed(name, enabled=True, allow_disable=False, instance_name="MSSQLSERVER"):
    """Use a separate instance selector. Preview or report pending restart even on no-op."""
    if type(enabled) is not bool:
        return dict(name=name, result=False, changes={}, comment="enabled must be a boolean")
    return _run(name, __salt__.get("win_mssql.always_on"), __opts__, instance_name=instance_name,
                enabled=enabled, allow_disable=allow_disable)
