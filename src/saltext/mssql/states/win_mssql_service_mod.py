"""Idempotent state for local SQL Server Windows service status."""
from __future__ import annotations

from saltext.mssql.utils._instance_operation import apply as _apply

__virtualname__ = "win_mssql_service"

def __virtual__():
    if "win_mssql_instance.manage_service" not in __salt__:
        return False, "The win_mssql_instance execution module is not available"
    return __virtualname__


def running(name="MSSQLSERVER", timeout=60, instance_name=None):
    """Start the explicit instance_name. Name is a label, timeout is seconds (minimum 5).

    Preview never starts a service. An already running service returns no changes.

    .. code-block:: yaml

        engine_ready:
          win_mssql_service.running:
            - instance_name: REPORTS
    """
    return _apply(name, __salt__["win_mssql_instance.manage_service"], __opts__,
                  instance_name=instance_name, runtime_state="running", timeout=timeout)


def stopped(name="MSSQLSERVER", timeout=60, allow_stop=False, instance_name=None):
    """Stop the explicit instance_name only with explicit consent, even for preview.

    Name is a label, timeout is seconds (minimum 5). Preview never stops a
    service. An already stopped service returns no changes.

    .. code-block:: yaml

        maintenance_window:
          win_mssql_service.stopped:
            - instance_name: REPORTS
            - allow_stop: true
    """
    return _apply(name, __salt__["win_mssql_instance.manage_service"], __opts__,
                  instance_name=instance_name, runtime_state="stopped", timeout=timeout, allow_stop=allow_stop)
