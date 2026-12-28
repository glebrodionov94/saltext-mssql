"""Read and compare local Always On routing and failover policies without DDL."""

from contextlib import closing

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
    For comparison pass settings as properties; unset URLs are not a reset request.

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
                snapshot["settings"] = {**fields, "replicas": {
                    name: {key: value for key, value in options.items() if value is not None}
                    for name, options in replicas.items()
                }}
                snapshot["unset_routing_urls"] = [
                    name for name, options in replicas.items() if options["read_only_routing_url"] is None
                ]
            return snapshot
    except Exception:
        return {"result": False, "error": "Cannot read local AG policy metadata"}


def plan(group, properties, instance_name="MSSQLSERVER"):
    """
    Compare requested policies on a local primary. Return matched or drift with
    old/new values, never SQL or an authorization to change the group.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_routing.plan group=SalesAG properties='{"db_failover":true}'
    """
    try:
        wanted = _routing.normalize(properties)
    except (TypeError, ValueError, KeyError):
        return {"result": False, "changes": {}, "error": "Invalid routing properties"}
    snapshot = info(group, instance_name)
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("result") is not True
        or snapshot.get("exists") is not True
        or snapshot.get("local_role") != "PRIMARY"
    ):
        return {"result": False, "changes": {}, "error": "Requires a readable local AG primary"}
    try:
        changes = _routing.compare(snapshot["properties"], wanted)
    except (TypeError, ValueError, KeyError):
        return {"result": False, "changes": {}, "error": "Inconsistent AG routing policy"}
    return {"result": True, "status": "drift" if changes else "matched", "changes": changes}
