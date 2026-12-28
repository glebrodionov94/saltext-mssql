"""Idempotent state for SQL Server sp_configure options."""
from __future__ import annotations

from saltext.mssql.utils._instance_operation import apply as _apply

__virtualname__ = "win_mssql_configuration"


def __virtual__():
    if "win_mssql_configuration.set_option" not in __salt__:
        return False, "The win_mssql_configuration execution module is not available"
    return __virtualname__


def managed(name, value, instance_name="MSSQLSERVER"):
    """Manage an integer option under exclusive instance configuration access.

    Test mode previews without writes. An already configured value returns no
    changes; static differences report restart impact without restarting SQL.

    .. code-block:: yaml

        remote_access:
          win_mssql_configuration.managed:
            - name: remote access
            - value: 1
    """
    return _apply(name, __salt__["win_mssql_configuration.set_option"], __opts__,
                  name=name, value=value, instance_name=instance_name)


def settings(name, options, instance_name="MSSQLSERVER"):
    """Manage a nonempty dictionary of SQL Server options under exclusive access.

    ``name`` labels the state. Test mode previews without writes. Matching
    options return no changes, even when a static setting needs a restart.
    Separate writes are not atomic. This state never restarts SQL Server.

    .. code-block:: yaml

        workload:
          win_mssql_configuration.settings:
            - instance_name: MSSQLSERVER
            - options:
                max degree of parallelism: 4
                cost threshold for parallelism: 50
    """
    return _apply(name, __salt__["win_mssql_configuration.settings"], __opts__,
                  options=options, instance_name=instance_name)
