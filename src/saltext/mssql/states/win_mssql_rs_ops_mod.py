"""Manage local report service status, never an implicit restart."""

__virtualname__ = "win_mssql_rs_ops"


def __virtual__():
    if "win_mssql_rs_ops.service" not in __salt__:
        return False, "Local Windows report service execution module unavailable"
    return __virtualname__


def _manage(name, function, *args, **kwargs):
    try:
        result = __salt__[f"win_mssql_rs_ops.{function}"](
            name, *args, test=__opts__.get("test", False), **kwargs
        )
        return {"name": name, **result}
    except Exception:
        return {
            "name": name,
            "result": False,
            "changes": {},
            "comment": "Inspect local report service status and Minion rights",
        }


def running(name, timeout=60):
    """
    Ensure the local Windows report service is running, without a restart.

    No changes if running. Test mode checks prerequisites without starting.

    .. code-block:: yaml

        SSRS:
          win_mssql_rs_ops.running:
            - timeout: 60
    """
    return _manage(name, "service", "running", timeout=timeout, confirm=False)


def stopped(name, timeout=60, confirm=False):
    """
    Ensure the local Windows report service is stopped with explicit consent.

    No changes if stopped. Test mode checks prerequisites without stopping.

    .. code-block:: yaml

        PBIRS:
          win_mssql_rs_ops.stopped:
            - confirm: true
            - timeout: 60
    """
    return _manage(name, "service", "stopped", timeout=timeout, confirm=confirm)


def web_service(name, enabled, confirm=False):
    """
    Ensure the Web service flag without managing the Windows service.

    A matching setting is unchanged. Test mode reads without calling the setter.
    Both modes require a running, initialized local report server and consent.

    .. code-block:: yaml

        SSRS:
          win_mssql_rs_ops.web_service:
            - enabled: true
            - confirm: true
    """
    return _manage(name, "web_service", enabled, confirm=confirm)
