"""Local SQL catalog projection for availability group policies."""

from collections import defaultdict
from collections.abc import Mapping

from saltext.mssql.utils import _availability
from saltext.mssql.utils import _ha


def _catalog(conn, group, major):
    if major >= 16:
        permissions = _ha.one(
            conn,
            "SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER PERFORMANCE STATE') AS performance_state",
        )
        if not permissions or permissions["performance_state"] != 1:
            raise PermissionError
    contained = "g.is_contained" if major >= 16 else "0 AS is_contained"
    # One snapshot, including owners without lists. Resolve target IDs only against
    # the same group's replicas so a dangling reference cannot disappear in a join.
    return _ha.rows(
        conn,
        f"""SELECT g.group_id, g.name, s.role_desc AS local_role, s.replica_id AS local_id,
                   g.basic_features, g.is_distributed, {contained}, g.cluster_type,
                   g.dtc_support, g.db_failover, r.replica_id, r.replica_server_name,
                   r.availability_mode_desc AS availability_mode,
                   r.primary_role_allow_connections_desc AS primary_role_allow_connections,
                   r.secondary_role_allow_connections_desc AS secondary_role_allow_connections,
                   r.read_only_routing_url, l.routing_priority, l.read_only_replica_id
            FROM sys.availability_groups AS g
            LEFT JOIN sys.dm_hadr_availability_replica_states AS s
              ON s.group_id = g.group_id AND s.is_local = 1
            LEFT JOIN sys.availability_replicas AS r ON r.group_id = g.group_id
            LEFT JOIN sys.availability_read_only_routing_lists AS l ON l.replica_id = r.replica_id
            WHERE g.name = ?""",
        group,
    )


_GROUP_FIELDS = (
    "group_id", "name", "local_id", "local_role", "basic_features", "is_distributed",
    "is_contained", "cluster_type", "dtc_support", "db_failover",
)
_PRIMARY = ("ALL", "READ_WRITE")
_SECONDARY = ("NO", "READ_ONLY", "ALL")


def _check_group(rows, group):
    first = rows[0]
    if not first["group_id"] or first["name"] != group or not first["local_id"]:
        raise ValueError("Missing group identity")
    if any(row[k] != first[k] for row in rows for k in _GROUP_FIELDS):
        raise ValueError("Ambiguous group")
    if first["local_role"] not in ("PRIMARY", "SECONDARY"):
        raise ValueError("Missing local role")
    if any(first[k] != 0 for k in ("basic_features", "is_distributed", "is_contained", "cluster_type")):
        raise ValueError("Requires a regular WSFC availability group")
    for key in ("dtc_support", "db_failover"):
        if first[key] not in (0, 1):
            raise ValueError("Unknown group settings")


_REPLICA_FIELDS = (
    "replica_server_name", "availability_mode", "primary_role_allow_connections",
    "secondary_role_allow_connections", "read_only_routing_url",
)


def _routes(rows, names):
    if len(rows) == 1 and rows[0]["routing_priority"] is None and rows[0]["read_only_replica_id"] is None:
        return []
    tiers = defaultdict(list)
    for row in rows:
        priority = _ha.number(row["routing_priority"], "routing priority", 1, len(names))
        tiers[priority].append(names[row["read_only_replica_id"]])
    if sorted(tiers) != list(range(1, len(tiers) + 1)):
        raise ValueError("Missing routing priority")
    return _tiers([tiers[i] for i in sorted(tiers)])


def _replicas(rows, server):
    by_id = defaultdict(list)
    for row in rows:
        if not row["replica_id"]:
            raise ValueError("Missing replica ID")
        by_id[row["replica_id"]].append(row)
    names = {key: items[0]["replica_server_name"] for key, items in by_id.items()}
    if len({name.casefold() for name in names.values()}) != len(names):
        raise ValueError("Ambiguous replica names")
    if names[rows[0]["local_id"]].casefold() != server.casefold():
        raise ValueError("Local replica mismatch")
    policies = {}
    for key, items in by_id.items():
        first = items[0]
        if any(row[k] != first[k] for row in items for k in _REPLICA_FIELDS):
            raise ValueError("Inconsistent replica metadata")
        _ha.identifier(names[key])
        if first["availability_mode"] not in ("SYNCHRONOUS_COMMIT", "ASYNCHRONOUS_COMMIT"):
            raise ValueError("Requires data replicas")
        url = first["read_only_routing_url"]
        policies[names[key]] = {
            "primary_role_allow_connections": _ha.choice(
                first["primary_role_allow_connections"], _PRIMARY, "primary connections"
            ),
            "secondary_role_allow_connections": _ha.choice(
                first["secondary_role_allow_connections"], _SECONDARY, "secondary connections"
            ),
            "read_only_routing_url": _availability._url(url) if url is not None else None,
            "read_only_routing_list": _routes(items, names),
        }
    return dict(sorted(policies.items()))


def inventory(conn, group, instance_name):
    caps = _ha.capabilities(conn, "always_on")
    if caps["instance_name"].casefold() != instance_name.casefold() or caps["major"] not in range(14, 18):
        raise ValueError("Unsupported local instance")
    if not caps["hadr"]:
        return {"result": True, "exists": False, "status": "disabled"}
    if caps["engine"] != 3 or not caps["edition"].startswith(("Enterprise", "Developer", "Evaluation")):
        raise ValueError("Requires an Enterprise engine")
    rows = _catalog(conn, group, caps["major"])
    if not rows:
        return {"result": True, "exists": False, "status": "absent"}
    _check_group(rows, group)
    first = rows[0]
    return {
        "result": True,
        "exists": True,
        "local_role": first["local_role"],
        "properties": {
            "dtc_support": "PER_DB" if first["dtc_support"] else "NONE",
            "db_failover": bool(first["db_failover"]),
            "replicas": _replicas(rows, caps["server_name"]),
        },
    }


def _tiers(value):
    if not isinstance(value, list):
        raise ValueError("Requires a routing list")
    seen = set()
    result = []
    for tier in value:
        names = tier if isinstance(tier, list) else [tier]
        if not names:
            raise ValueError("Empty routing tier")
        for name in names:
            _ha.identifier(name)
            if name.casefold() in seen:
                raise ValueError("Duplicate target")
            seen.add(name.casefold())
        result.append(sorted(names))
    return result


def normalize(properties):
    if not isinstance(properties, Mapping) or not properties or set(properties) - {
        "dtc_support", "db_failover", "replicas"
    }:
        raise ValueError("Unsupported group options")
    wanted = {}
    if "dtc_support" in properties:
        wanted["dtc_support"] = _ha.choice(properties["dtc_support"], ("NONE", "PER_DB"), "DTC")
    if "db_failover" in properties:
        if type(properties["db_failover"]) is not bool:
            raise ValueError("db_failover must be boolean")
        wanted["db_failover"] = properties["db_failover"]
    if "replicas" not in properties:
        return wanted
    source = properties["replicas"]
    if not isinstance(source, Mapping) or not source:
        raise ValueError("Requires a non-empty replica mapping")
    replicas = {}
    for name, options in sorted(source.items()):
        _ha.identifier(name)
        if not isinstance(options, Mapping) or not options:
            raise ValueError("Expected replica options")
        fields = {}
        for field, value in sorted(options.items()):
            if field == "primary_role_allow_connections":
                fields[field] = _ha.choice(value, _PRIMARY, field)
            elif field == "secondary_role_allow_connections":
                fields[field] = _ha.choice(value, _SECONDARY, field)
            elif field == "read_only_routing_url":
                fields[field] = _availability._url(value)
            elif field == "read_only_routing_list":
                fields[field] = _tiers(value)
            else:
                raise ValueError("Unsupported replica option")
        replicas[name] = fields
    wanted["replicas"] = replicas
    return wanted


def _diff(current, requested):
    return {
        k: {"old": current[k], "new": v}
        for k, v in requested.items() if k != "replicas" and current[k] != v
    }


def compare(current, wanted):
    # Validate all lists after overlaying the entire request, including routes
    # on unmanaged owners that could be broken by changes to a target.
    effective = {
        name: {**policy, **wanted.get("replicas", {}).get(name, {})}
        for name, policy in current["replicas"].items()
    }
    for owner, policy in effective.items():
        for tier in policy["read_only_routing_list"]:
            for name in tier:
                target = effective[name]
                if not target["read_only_routing_url"]:
                    raise ValueError("Missing routing URL")
                if name == owner:
                    if target["primary_role_allow_connections"] != "ALL":
                        raise ValueError("Primary cannot accept read-only connections")
                elif target["secondary_role_allow_connections"] == "NO":
                    raise ValueError("Target is not readable")
    changes = _diff(current, wanted)
    replicas = {}
    for name, fields in wanted.get("replicas", {}).items():
        diff = _diff(current["replicas"][name], fields)
        if diff:
            replicas[name] = diff
    if replicas:
        changes["replicas"] = replicas
    return changes
