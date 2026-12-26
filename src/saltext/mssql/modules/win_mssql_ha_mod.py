"""Local endpoint and WSFC availability group operations."""

import time
from collections.abc import Mapping
from contextlib import closing

from saltext.mssql.utils import _availability
from saltext.mssql.utils import _endpoint
from saltext.mssql.utils import _ha
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_ha"
_PLANNERS = {
    "endpoint": _endpoint.plan,
    "group": _availability.group,
    "replica": _availability.replica,
    "database": _availability.database,
    "listener": _availability.listener,
}


def __virtual__():
    if not is_windows():
        return False, "win_mssql_ha requires a Windows Minion"
    return __virtualname__


def _inputs(resource, name, group):
    if resource not in _PLANNERS:
        raise ValueError("Unknown HA resource")
    _ha.identifier(name)
    if resource in ("replica", "database", "listener"):
        _ha.identifier(group, "group")
        return {"group": group}
    if group is not None:
        raise ValueError("group is valid only for a replica, database or listener")
    return {}


def info(resource, name, group=None, instance_name="MSSQLSERVER"):
    """
    Inspect a local endpoint, group, replica, database membership or listener.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_ha.info replica SQL02 group=SalesAG
    """
    try:
        kwargs = _inputs(resource, name, group)
        with closing(connect(instance_name, __pillar__, 10, "master")) as conn:
            caps = _ha.capabilities(conn, resource)
            current = _PLANNERS[resource](conn, caps, name, "info", **kwargs).current
            return {"result": True, "exists": current is not None, resource: current}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def manage(
    resource,
    name,
    group=None,
    properties=None,
    ensure="present",
    instance_name="MSSQLSERVER",
    allow_drop=False,
    confirm=False,
    test=False,
):
    """
    Preview or apply changes on the local instance only. HA DDL uses autocommit.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_ha.manage endpoint HADR properties='{"port":5022}' test=True
    """
    completed = 0
    try:
        kwargs = _inputs(resource, name, group)
        if ensure not in ("present", "absent", "joined"):
            raise ValueError("ensure must be present, absent or joined")
        if ensure == "joined" and resource not in ("group", "database"):
            raise ValueError("Only groups and databases support joined")
        if ensure == "absent" and allow_drop is not True:
            raise ValueError("Removal requires allow_drop=True")
        if type(test) is not bool or (not test and confirm is not True):
            raise ValueError("Use test=True or confirm=True to manage HA configuration")
        if properties is not None:
            if not isinstance(properties, Mapping) or "group" in properties:
                raise ValueError("Use a properties mapping and pass group separately")
            if ensure != "present" and properties and not (
                resource == "endpoint" and set(properties) == {"endpoint_type"}
            ):
                raise ValueError("Only present accepts resource configuration")
            kwargs.update(properties)
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            caps = _ha.capabilities(conn, resource)
            planner = _PLANNERS[resource]
            plan = planner(conn, caps, name, ensure, **kwargs)
            if not plan.changes:
                return {"result": True, "changes": {}, "comment": f"No {resource} changes required"}
            _ha.authorize(conn, caps, resource, plan.action)
            if test:
                return {
                    "result": None,
                    "changes": plan.changes,
                    "comment": f"Would {plan.action} {resource} on the local instance",
                }
            for sql in plan.statements:
                # A failover between statements invalidates the plan.
                if resource != "endpoint" and ensure != "joined" and not (
                    resource == "group" and plan.action == "create"
                ):
                    _availability.require_role(_availability.local_group(conn, caps, group or name))
                with closing(conn.cursor()) as cursor:
                    cursor.execute(sql)
                    while cursor.nextset():
                        pass
                completed += 1
            # Include creation defaults in verification without managing them on
            # later runs where the caller left these properties unspecified.
            verify = dict(kwargs)
            if plan.action == "create":
                created = plan.changes["resource"]["new"]
                if resource in ("endpoint", "replica", "listener"):
                    verify.update(created)
                    if resource == "listener" and verify.get("dhcp"):
                        verify.pop("addresses")
                elif resource == "group":
                    verify.update(created["replica"])
                    verify["basic"] = created["basic"]
            # WSFC metadata is asynchronous. Retry reads only, never replay a write.
            for attempt in range(6):
                try:
                    after = planner(conn, caps, name, ensure, **verify)
                    if not after.changes:
                        return {
                            "result": True,
                            "changes": plan.changes,
                            "comment": f"Verified SQL Server {resource}",
                        }
                except ValueError:
                    if attempt == 5:
                        raise
                if attempt < 5:
                    time.sleep(1)
            raise RuntimeError("Post-write verification did not converge")
    except Exception as exc:
        message = str(exc)
        if completed:
            message += f". {completed} DDL statement(s) completed. Inspect state before retrying."
        return {
            "result": False,
            "changes": {"completed_statements": completed} if completed else {},
            "error": message,
        }
