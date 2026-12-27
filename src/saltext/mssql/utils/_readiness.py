"""Read AG membership and local replica state together; never query a peer."""

from uuid import UUID

from saltext.mssql.utils import _ha


def preflight(caps, instance_name):
    """Classify only known capability checks, never exceptions from SQL transport."""
    if not caps:
        return "read_failed"
    if caps["instance_name"].upper() != instance_name.upper():
        return "identity_mismatch"
    try:
        _ha.check_platform(caps, "database")
    except ValueError:
        return "unsupported"
    except PermissionError:
        return "permission_denied"
    if type(caps["hadr"]) is not int or caps["hadr"] not in (0, 1):
        return "hadr_unknown"
    if not caps["hadr"]:
        return "hadr_disabled"
    if caps["major"] >= 16 and caps["performance_state"] != 1:
        return "permission_denied"
    return None


def snapshot(conn, major, group, database, include_evidence=False):
    primary = ""
    if include_evidence:
        primary = """, (SELECT ags.primary_replica FROM sys.dm_hadr_availability_group_states AS ags
                       WHERE ags.group_id = g.group_id) AS primary_replica"""
    distributed = "g.is_distributed" if major >= 13 else "0"
    cluster = "g.cluster_type" if major >= 14 else "0"
    contained = "g.is_contained" if major >= 16 else "0"
    visibility = ""
    if major >= 16:
        visibility = "AND HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER PERFORMANCE STATE') = 1"
    return _ha.one(
        conn,
        f"""SELECT g.group_id, g.name AS group_name, {distributed} AS is_distributed,
                   {cluster} AS cluster_type, {contained} AS is_contained,
                   s.replica_id, s.role_desc AS local_role, s.connected_state_desc,
                   r.replica_server_name, a.group_database_id,
                   d.database_id, d.name AS database_name, h.database_state_desc,
                   h.synchronization_state_desc, h.synchronization_health_desc, h.is_suspended{primary}
            FROM sys.availability_groups AS g
            JOIN sys.dm_hadr_availability_replica_states AS s
              ON s.group_id = g.group_id AND s.is_local = 1
            JOIN sys.availability_replicas AS r
              ON r.group_id = g.group_id AND r.replica_id = s.replica_id
            JOIN sys.availability_databases_cluster AS a ON a.group_id = g.group_id
            JOIN sys.databases AS d ON d.group_database_id = a.group_database_id
              AND d.replica_id = s.replica_id AND d.name = a.database_name
            JOIN sys.dm_hadr_database_replica_states AS h
              ON h.group_id = g.group_id AND h.replica_id = s.replica_id AND h.is_local = 1
              AND h.group_database_id = a.group_database_id AND h.database_id = d.database_id
            WHERE g.name = ? AND d.name = ? {visibility}""",
        group,
        database,
    )


def result(status, attempts):
    ready = status == "ready"
    return {"result": ready, "ready": ready, "status": status, "attempts": attempts}


_GUID_KEYS = ("group_id", "replica_id", "group_database_id")


def identity(row):
    try:
        ids = tuple(UUID(str(row[key])) for key in _GUID_KEYS)
        db_id = _ha.number(row["database_id"], "database_id", 5, 32767)
    except (ValueError, KeyError):
        return None
    if any(
        not value.int or str(value) != str(row[key]).lower()
        for key, value in zip(_GUID_KEYS, ids)
    ):
        return None
    return (*ids, db_id)


def assess(row, caps, group, database, role, pinned):
    if not row:
        return "not_visible"
    return _local_status(row, caps["server_name"], group, database, role, identity(row), pinned)


def _local_status(row, server_name, group, database, role, current, pinned=None):
    if (
        not current
        or (pinned is not None and current != pinned)
        or row["group_name"] != group
        or row["database_name"] != database
        or row["replica_server_name"].casefold() != server_name.casefold()
    ):
        return "identity_mismatch"
    if row["local_role"] != role:
        return "wrong_role"
    if any(row[key] != 0 for key in ("cluster_type", "is_distributed", "is_contained")):
        return "unsupported"
    if row["connected_state_desc"] != "CONNECTED":
        return "disconnected"
    if row["is_suspended"] != 0 or row["database_state_desc"] != "ONLINE":
        return "unavailable"
    state = row["synchronization_state_desc"]
    health = row["synchronization_health_desc"]
    if state == "SYNCHRONIZED" and health == "HEALTHY":
        return "ready"
    if state == "SYNCHRONIZING" and health in ("HEALTHY", "PARTIALLY_HEALTHY"):
        return "synchronizing"
    return "unavailable"


_FIELDS = (
    "group_name",
    "database_name",
    "group_id",
    "group_database_id",
    "database_id",
    "replica_id",
    "replica_server_name",
    "local_role",
    "primary_replica",
    "cluster_type",
    "is_distributed",
    "is_contained",
    "is_suspended",
    "connected_state_desc",
    "database_state_desc",
    "synchronization_state_desc",
    "synchronization_health_desc",
)


def evidence_report(row, caps, observed_at_ms, attempts):
    """Export only the fields needed to repeat local checks and compare peers."""
    report = result("ready", attempts)
    report["observation"] = {
        **{key: row[key] for key in _FIELDS},
        "server_name": caps["server_name"],
        "observed_at_ms": observed_at_ms,
    }
    if not _complete(report):
        return result("incomplete", attempts)
    primary = row["primary_replica"]
    try:
        for name in (primary, caps["server_name"]):
            _ha.identifier(name)
            if not name.isprintable():
                return result("incomplete", attempts)
    except ValueError:
        return result("incomplete", attempts)
    local_primary = primary.casefold() == caps["server_name"].casefold()
    if local_primary != (row["local_role"] == "PRIMARY"):
        return result("primary_mismatch", attempts)
    return report


def _complete(report):
    if not isinstance(report, dict):
        return False
    row = report.get("observation")
    return (
        report.get("result") is True
        and report.get("ready") is True
        and report.get("status") == "ready"
        and type(report.get("attempts")) is int
        and report["attempts"] > 0
        and isinstance(row, dict)
        and all(key in row for key in _FIELDS)
        and all(isinstance(row[k], str) for k in _GUID_KEYS)
        and all(
            type(row[k]) in (int, bool)
            for k in ("cluster_type", "is_distributed", "is_contained", "is_suspended")
        )
        and isinstance(row.get("server_name"), str)
        and isinstance(row["replica_server_name"], str)
        and isinstance(row["primary_replica"], str)
        and type(row.get("observed_at_ms")) is int
        and row["observed_at_ms"] > 0
    )


def _roles(group, database, primary, secondaries):
    if not isinstance(secondaries, list) or not secondaries:
        raise ValueError
    for name in (group, database, primary, *secondaries):
        _ha.identifier(name)
        if not name.isprintable():
            raise ValueError
    expected = {primary.casefold(): "PRIMARY"}
    for node in secondaries:
        if node.casefold() in expected:
            raise ValueError
        expected[node.casefold()] = "SECONDARY"
    return expected


def compare(group, database, primary, secondaries, observations, max_age, now_ms):
    """Require a one-to-one match with the caller's independent roster."""
    try:
        _ha.number(max_age, "max_age", 1, 600)
        expected = _roles(group, database, primary, secondaries)
    except ValueError:
        return "invalid_input"
    if not isinstance(observations, list) or len(observations) != len(expected):
        return "incomplete"

    seen = set()
    replicas = set()
    membership = None
    for report in observations:
        if not _complete(report):
            return "incomplete"
        row = report["observation"]
        age = now_ms - row["observed_at_ms"]
        if age < 0:
            return "future"
        if age > max_age * 1000:
            return "stale"
        server = row["server_name"].casefold()
        if server not in expected:
            return "identity_mismatch"
        if server in seen:
            return "duplicate"
        seen.add(server)
        current = identity(row)
        status = _local_status(row, server, group, database, expected[server], current)
        if status != "ready":
            return status
        if row["primary_replica"].casefold() != primary.casefold():
            return "primary_mismatch"
        # The local database_id can legitimately differ across replicas.
        group_id, replica_id, group_database_id, _ = current
        if replica_id in replicas:
            return "duplicate"
        replicas.add(replica_id)
        if membership is not None and membership != (group_id, group_database_id):
            return "identity_mismatch"
        membership = (group_id, group_database_id)
    return "ready"
