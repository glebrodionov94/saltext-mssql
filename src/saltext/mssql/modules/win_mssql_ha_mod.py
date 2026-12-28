"""Local endpoint and WSFC availability group operations."""

import time
from contextlib import closing

from saltext.mssql.utils import _operation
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


_REPLICA = {"endpoint_url", "availability_mode", "failover_mode", "seeding_mode", "backup_priority"}
_FIELDS = {
    "group": _REPLICA | {"basic", "backup_preference", "failure_condition_level", "health_check_timeout"},
    "replica": _REPLICA,
    "listener": {"addresses", "dhcp", "port"},
    "endpoint": {"endpoint_type", "state", "port", "ip_address", "forwarding", "forwarding_size"},
    "database": set(),
}


def _confirmed(resource, plan, after):
    # Only listener edits can partially apply a single field (multiple IPs).
    if not after.changes:
        return plan.changes
    if plan.action == "create" and resource == "listener":
        return {"resource": dict(old=None, new=_availability.settings(resource, after, {}))}
    result = {}
    for key, change in plan.changes.items():
        actual = after.current[key]
        if actual != change["old"]:
            result[key] = dict(old=change["old"], new=actual)
    return result


def __virtual__():
    if not is_windows():
        return False, "win_mssql_ha requires a Windows Minion"
    return __virtualname__


def _inputs(resource, name, group):
    if resource not in _PLANNERS:
        raise _ha.Refusal("Unknown HA resource")
    _ha.identifier(name)
    if resource in ("replica", "database", "listener"):
        _ha.identifier(group, "group")
        return {"group": group}
    if group is not None:
        raise _ha.Refusal("group is valid only for a replica, database or listener")
    return {}


def info(resource, name, group=None, instance_name="MSSQLSERVER"):
    """
    Inspect local metadata. Pass item.settings to manage; parent_exists is local.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_ha.info replica SQL02 group=SalesAG
    """
    try:
        kwargs = _inputs(resource, name, group)
        with closing(connect(instance_name, __pillar__, 10, "master")) as conn:
            caps = _ha.capabilities(conn, resource)
            plan = _PLANNERS[resource](conn, caps, name, "info", **kwargs)
            current = plan.current
            result = {"result": True, "exists": current is not None, "item": None}
            if group is not None:
                result["parent_exists"] = plan.parent is not None
                if current and not plan.parent:
                    raise _ha.Refusal("Inconsistent local group visibility")
            if current:
                fields = (_endpoint.settings(current) if resource == "endpoint"
                          else _availability.settings(resource, plan, caps))
                result["item"] = dict(id=dict(resource=resource, name=name, **kwargs),
                                      scope=dict(instance_name=instance_name),
                                      settings=fields, state=current)
            return result
    except Exception as exc:
        return {"result": False, "error": _ha.message(exc)}


def manage(
    resource,
    name,
    group=None,
    settings={},
    ensure="present",
    instance_name="MSSQLSERVER",
    allow_drop=False,
    allow_disruption=False,
    confirm=False,
    test=False,
):
    """
    Preview or apply changes on the local instance only. HA DDL uses autocommit.
    progress distinguishes attempted, completed and verified statement numbers.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_ha.manage endpoint HADR settings='{"port":5022}' test=True
    """
    confirmed = {}
    stage = "preflight"
    completed = 0
    progress = dict(planned=[], attempted=[], completed=[], verified=[])
    try:
        kwargs = _inputs(resource, name, group)
        if ensure not in ("present", "absent", "joined"):
            raise _ha.Refusal("ensure must be present, absent or joined")
        if ensure == "joined" and resource not in ("group", "database"):
            raise _ha.Refusal("Only groups and databases support joined")
        if ensure == "absent" and allow_drop is not True:
            raise _ha.Refusal("Removal requires allow_drop=True")
        if type(confirm) is not bool or type(allow_drop) is not bool:
            raise _ha.Refusal("confirm and allow_drop must be booleans")
        if type(test) is not bool or (not test and confirm is not True):
            raise _ha.Refusal("Use test=True or confirm=True to manage HA configuration")
        if (not isinstance(settings, dict) or settings.keys() - _FIELDS[resource]
                or any(value is None for value in settings.values())):
            raise _ha.Refusal("Invalid HA settings")
        if ensure != "present" and settings and not (
            resource == "endpoint" and set(settings) == {"endpoint_type"}
        ):
            raise _ha.Refusal("Only present accepts resource configuration")
        if type(allow_disruption) is not bool or (allow_disruption and resource != "endpoint"):
            raise _ha.Refusal("allow_disruption is an endpoint-only boolean")
        if resource == "endpoint":
            _endpoint.options(**settings)
            kwargs["allow_disruption"] = allow_disruption
        elif resource == "listener":
            _availability.listener_options(**settings)
        elif resource in ("group", "replica"):
            _availability.replica_options(**{k: settings[k] for k in settings.keys() & _REPLICA})
            if resource == "group":
                _availability.group_options(**{k: settings[k] for k in settings.keys() - _REPLICA})
        kwargs.update(settings)
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            caps = _ha.capabilities(conn, resource)
            planner = _PLANNERS[resource]
            plan = planner(conn, caps, name, ensure, **kwargs)
            progress.update(identity=dict(resource=resource, name=name, group=group,
                                          instance_name=instance_name),
                            planned=list(range(1, len(plan.statements) + 1)), delta=plan.changes)
            if not plan.changes:
                return _operation.outcome("noop", f"No {resource} changes required", progress=progress)
            _ha.authorize(conn, caps, resource, plan.action)
            if resource != "endpoint":
                _availability.guard(resource, name, group, plan)
            if test:
                return _operation.outcome("planned", f"Would {plan.action} {resource} on the local instance",
                                          plan.changes, progress=progress)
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
            before = plan
            for index, sql in enumerate(plan.statements):
                stage = "guard"
                if resource != "endpoint":
                    fresh = planner(conn, caps, name, ensure, **(verify if index else kwargs))
                    if fresh != before or fresh.statements != plan.statements[index:]:
                        raise _ha.Refusal("HA identity, role or remaining plan changed")
                    sql = _availability.guard(resource, name, group, fresh) + sql
                with closing(conn.cursor()) as cursor:
                    stage = "apply"
                    progress["attempted"].append(index + 1)
                    cursor.execute(sql)
                    while cursor.nextset():
                        pass
                    completed += 1
                    progress["completed"].append(completed)
                # Retry only propagation of WSFC metadata, never a write or an ID mismatch.
                stage = "readback"
                for attempt in range(6):
                    try:
                        after = planner(conn, caps, name, ensure, **verify)
                    except _ha.Pending:
                        if attempt == 5:
                            raise
                    else:
                        if resource != "endpoint" and (after.current or before.action == "drop"):
                            _availability.verify_step(resource, before, after)
                        expected = plan.statements[index + 1:]
                        if resource in ("group", "replica") and plan.action == "alter":
                            # Each ALTER changes one field in insertion order. Identical
                            # remaining SQL does not prove its input values are unchanged.
                            if after.current and after.changes != before.changes:
                                pending = dict(before.changes)
                                key = next(iter(pending))
                                change = pending.pop(key)
                                if key not in after.changes:
                                    confirmed[key] = change
                                    progress["verified"].append(completed)
                                if after.changes != pending or after.statements != expected:
                                    raise _ha.Refusal("Unexpected HA settings after write")
                                before = after
                                break
                        elif after.statements == expected and (after.statements or not after.changes):
                            progress["verified"].append(completed)
                            confirmed = _confirmed(resource, plan, after)
                            before = after
                            break
                    if attempt < 5:
                        time.sleep(1)
                else:
                    raise _ha.Refusal("Post-write verification did not converge")
            return _operation.outcome("applied", f"Verified SQL Server {resource}", confirmed,
                                      progress=progress)
    except Exception as exc:
        message = _ha.message(exc)
        if completed:
            message += f". {completed} DDL statement(s) completed. Inspect state before retrying."
        status = "partial" if confirmed else "uncertain" if progress["attempted"] else "failed"
        return _operation.outcome(status, message, confirmed, progress=progress,
                                  code="unknown_outcome" if progress["attempted"] else "preflight_failed",
                                  stage=stage)
