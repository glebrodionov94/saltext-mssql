"""Read and compare local Always On routing and failover policies without DDL."""

from contextlib import closing

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _ha
from saltext.mssql.utils import _routing
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_routing"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_routing requires a Windows Minion"
    return __virtualname__


def info(group, instance_name="MSSQLSERVER"):
    """
    Return local AG policy inventory, or disabled/absent status. Never contact peers.
    For comparison pass item.settings to plan; unset URLs are not a reset request.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_routing.info group=SalesAG instance_name=MSSQLSERVER
    """
    try:
        _ha.identifier(group, "group")
        with closing(connect(instance_name, __pillar__, 10, "master")) as conn:
            conn.timeout = 10
            snapshot = _routing.inventory(conn, group, instance_name)
            if snapshot.get("exists"):
                fields = snapshot["properties"]
                replicas = fields["replicas"]
                settings = {**fields, "replicas": {
                    name: {key: value for key, value in options.items() if value is not None}
                    for name, options in replicas.items()
                }}
                unset = [
                    name for name, options in replicas.items() if options["read_only_routing_url"] is None
                ]
                item = dict(id=dict(group=group), scope=dict(instance_name=instance_name),
                            settings=settings, state=dict(local_role=snapshot["local_role"],
                                                          properties=fields, unset_routing_urls=unset))
                return dict(result=True, exists=True, item=item)
            return dict(snapshot, item=None)
    except Exception:
        return {"result": False, "error": "Cannot read local AG policy metadata"}


def plan(group, settings, instance_name="MSSQLSERVER"):
    """
    Compare requested policies on a local primary. Return noop or planned with
    old/new values, never SQL or an authorization to change the group.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_routing.plan group=SalesAG settings='{"db_failover":true}'
    """
    try:
        wanted = _routing.normalize(settings)
    except (TypeError, ValueError, KeyError):
        return _operation.outcome("failed", "Invalid routing properties", code="comparison_failed", stage="plan")
    snapshot = info(group, instance_name)
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("result") is not True
        or snapshot.get("exists") is not True
        or not isinstance(snapshot.get("item"), dict)
        or snapshot["item"].get("id") != {"group": group}
        or snapshot["item"].get("scope") != {"instance_name": instance_name}
        or not isinstance(snapshot["item"].get("state"), dict)
        or snapshot["item"]["state"].get("local_role") != "PRIMARY"
    ):
        return _operation.outcome("failed", "Requires a readable local AG primary", code="comparison_failed", stage="plan")
    try:
        changes = _routing.compare(snapshot["item"]["state"]["properties"], wanted)
    except (TypeError, ValueError, KeyError):
        return _operation.outcome("failed", "Inconsistent AG routing policy", code="comparison_failed", stage="plan")
    if changes:
        return _operation.outcome("planned", "Routing policy differs", changes)
    return _operation.outcome("noop", "Routing policy matches")
