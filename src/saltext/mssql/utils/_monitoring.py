"""Bounded local SQL Server samples for Salt beacons."""
import math
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from threading import BoundedSemaphore
from time import perf_counter

from saltext.mssql.utils._sql import execute_query

from saltext.mssql.utils import _connection, _health

# Metric name, unit, default inclusive incident threshold.
_METRICS = {
    "instance": ("user_sessions", "sessions", 500),
    "database": ("not_online", "flag", 1),
    "storage": ("allocated", "MiB", 10240),
    "performance": ("runnable_tasks", "tasks", 10),
    "blocking": ("max_blocked_wait", "ms", 30000),
    "transaction_log": ("active_log", "MiB", 1024),
}
_PER_DB = {"database", "storage", "transaction_log"}


def _policy(name, config, defaults):
    opts = dict(instance_name="MSSQLSERVER", beacon_module=name, _beacon_name=name,
                interval=30, **defaults)
    if not isinstance(config, list):
        raise ValueError("Expected a list")
    seen = set()
    for item in config:
        if not isinstance(item, dict) or item.keys() - opts.keys() or seen.intersection(item):
            raise ValueError("Unknown or duplicate beacon option")
        seen.update(item)
        opts.update(item)
    if opts["beacon_module"] != name:
        raise ValueError("Invalid beacon module")
    _connection._local_server(opts["instance_name"])
    label = opts["_beacon_name"]
    if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", label):
        raise ValueError("Invalid _beacon_name")
    if type(opts["interval"]) is not int or not 1 <= opts["interval"] <= 86400:
        raise ValueError("Invalid interval")
    return opts


def history_options(name, config, **defaults):
    """Validate Salt metadata and policy for background probes."""
    defaults.update(timeout=5)
    opts = _policy(name, config, defaults)
    for key, default in defaults.items():
        value = opts[key]
        if type(default) is bool and type(value) is not bool:
            raise ValueError(f"Expected boolean {key}")
        if type(default) is int and (type(value) is not int or value < 1):
            raise ValueError(f"Expected positive integer {key}")
    if opts["timeout"] > 30:
        raise ValueError("Invalid timeout")
    database = opts.get("database_name")
    if database is not None and (not isinstance(database, str) or not database.strip()
                                 or len(database) > 128 or "\0" in database):
        raise ValueError("Invalid database name")
    return opts


def _options(kind, config):
    name = "win_mssql_" + kind
    defaults = dict(timeout=5, tag=kind, emit_recovery=True)
    if kind in _health.CHECKS:
        defaults.update(_health.defaults(kind))
    if kind in _PER_DB:
        defaults["databases"] = None
    if kind in _METRICS and kind != "database":
        defaults["threshold"] = _METRICS[kind][2]
    opts = _policy(name, config, defaults)
    if type(opts["emit_recovery"]) is not bool:
        raise ValueError("Invalid recovery flag")
    if not isinstance(opts["tag"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", opts["tag"]):
        raise ValueError("Invalid tag")
    for key, limit in (("timeout", 30), ("threshold", 2147483647)):
        value = opts.get(key, 1)
        if type(value) is not int or not 1 <= value <= limit:
            raise ValueError(f"Invalid {key}")
    if kind in _PER_DB:
        dbs = opts["databases"]
        if not isinstance(dbs, list) or not 1 <= len(dbs) <= 32 or any(
            not isinstance(db, str) or not db.strip() or len(db) > 128 or "\0" in db
            for db in dbs
        ) or len(set(dbs)) != len(dbs):
            raise ValueError("Expected 1-32 unique database names")
        opts["databases"] = tuple(sorted(dbs))
    if kind in _health.CHECKS:
        _health.validate(kind, opts)
    return opts


def validate(kind, config):
    try:
        _options(kind, config)
    except ValueError as exc:
        return False, str(exc)
    return True, "Valid monitoring policy"


_QUERIES = {
    "instance": "SELECT 'instance', COUNT_BIG(*) FROM sys.dm_exec_sessions WHERE is_user_process=1",
    "performance": """SELECT 'instance', SUM(CONVERT(bigint, runnable_tasks_count))
                      FROM sys.dm_os_schedulers WHERE status='VISIBLE ONLINE'""",
    "blocking": """SELECT 'instance', COALESCE(MAX(wait_time), 0)
                   FROM sys.dm_exec_requests WHERE blocking_session_id <> 0""",
    "database": "SELECT d.name, CASE WHEN d.state=0 THEN 0 ELSE 1 END FROM sys.databases d",
    "storage": """SELECT d.name, (SELECT SUM(CONVERT(bigint, f.size))/128.0
                  FROM sys.master_files f WHERE f.database_id=d.database_id AND f.type IN (0,1))
                  FROM sys.databases d""",
    "transaction_log": """SELECT d.name, l.active_log_size_mb FROM sys.databases d
                          OUTER APPLY sys.dm_db_log_stats(d.database_id) l""",
}
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mssql-monitor")
_SLOTS = BoundedSemaphore(16)


_FRESHNESS = """
        SELECT d.name AS database_name, d.recovery_model_desc AS recovery_model,
               CASE WHEN d.state_desc = 'ONLINE' AND r.database_guid IS NULL
                    THEN 'UNKNOWN' ELSE d.state_desc END AS state,
               h.full_finish, h.log_finish,
               DATEDIFF_BIG(second, h.full_finish, GETDATE()) AS full_age,
               DATEDIFF_BIG(second, h.log_finish, GETDATE()) AS log_age
        FROM sys.databases AS d
        LEFT JOIN sys.database_recovery_status AS r ON r.database_id = d.database_id
        OUTER APPLY (
            SELECT MAX(CASE WHEN b.type = 'D' THEN b.backup_finish_date END) AS full_finish,
                   MAX(CASE WHEN b.type = 'L' THEN b.backup_finish_date END) AS log_finish
            FROM msdb.dbo.backupset AS b
            WHERE b.database_guid = r.database_guid AND b.database_name = d.name
              AND b.type IN ('D', 'L') AND b.backup_finish_date IS NOT NULL
              AND b.is_copy_only = 0 AND b.is_damaged = 0
        ) AS h
        WHERE d.database_id > 4 AND d.source_database_id IS NULL
"""
_S3 = """
    SELECT TOP (1000) bs.backup_finish_date, LEFT(bmf.physical_device_name, 5) AS device_prefix
    FROM msdb.dbo.backupset AS bs
    LEFT JOIN msdb.dbo.backupmediafamily AS bmf ON bs.media_set_id = bmf.media_set_id
"""


def _read_probe(conn, kind, opts, started):
    if kind == "connection":
        rows = execute_query(conn, "SELECT CAST(1 AS int) AS connected")["rows"]
        return {"result": True, "connected": rows == [{"connected": 1}],
                "latency_ms": round((perf_counter() - started) * 1000, 2)}
    database = opts["database_name"]
    params = () if database is None else (database,)
    if kind == "backup":
        clause = " AND d.name = ?" if params else ""
        rows = execute_query(conn, _FRESHNESS + clause + " ORDER BY d.name", params)["rows"]
        return {"result": True, "databases": rows}
    clause = " WHERE bs.database_name = ?" if params else ""
    rows = execute_query(conn, _S3 + clause + " ORDER BY bs.backup_finish_date DESC", params)["rows"]
    return {"result": True, "backups": rows}


def read_sample(kind, opts, context, salt):
    """Return (ready, observation); failed reads never expose provider exceptions."""
    key = f"mssql.probe:{kind}:{opts['_beacon_name']}:{opts['instance_name']}"
    entry = context.setdefault(key, {})
    if entry.get("policy") != opts:
        entry.clear()
        entry["policy"] = opts
    future = entry.get("future")
    if future is not None and not future.done():
        return False, None
    ready = "future" in entry
    result = {}
    if future is not None:
        try:
            result = future.result()
        except Exception:
            pass  # Never log driver or connection details.
    entry["future"] = _submit(kind, opts, salt)
    return ready or entry["future"] is None, result


def _sample(kind, opts, pillar):
    sql = _QUERIES.get(kind)
    names = opts.get("databases", ())
    if names:
        sql += " WHERE d.name IN (" + ",".join("?" for _ in names) + ")"
    # Session/request DMVs silently return only this session without server rights.
    if kind == "storage":
        sql = """IF COALESCE(HAS_PERMS_BY_NAME(NULL,NULL,'VIEW ANY DEFINITION'),0) <> 1
                 THROW 50000, 'Metadata permission required', 1;
                 """ + sql
    elif kind in _METRICS and kind != "database":
        sql = """IF COALESCE(HAS_PERMS_BY_NAME(NULL,NULL,CASE WHEN
                 CONVERT(int,SERVERPROPERTY('ProductMajorVersion')) >= 16
                 THEN 'VIEW SERVER PERFORMANCE STATE' ELSE 'VIEW SERVER STATE' END),0) <> 1
                 THROW 50000, 'Monitoring permission required', 1;
                 """ + sql
    timeout = opts["timeout"]
    started = perf_counter()
    with closing(_connection.connect(instance_name=opts["instance_name"], pillar=pillar,
                                     timeout=timeout)) as conn:
        conn.timeout = timeout
        if kind in ("connection", "backup", "s3"):
            return _read_probe(conn, kind, opts, started)
        with closing(conn.cursor()) as cursor:
            if kind in _health.CHECKS:
                return {"instance": _health.read(cursor, kind, opts)}
            cursor.execute(sql, *names)
            values = {}
            for key, value in cursor.fetchmany(33):
                # Ambiguous observations are not evidence of recovery.
                values[key] = None if key in values else value
            return values


def _metric_value(kind, value):
    if type(value) not in (int, float, Decimal):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    if kind == "database" and number not in (0, 1):
        return None
    return number


def _submit(kind, opts, salt):
    if not _SLOTS.acquire(blocking=False):
        return None
    try:
        name = opts["instance_name"]
        from functools import partial
        from inspect import signature

        get = salt["pillar.get"]
        # Salt 3008 masks even the authentication mode in a beacon context.
        # Only the internal connection resolver may see the resolved profile.
        if "unmask" in signature(get).parameters:
            get = partial(get, unmask=True)
        root = _connection.read_root(get)
        pillar = _connection.profile_snapshot(root, name)
        future = _POOL.submit(_sample, kind, opts, pillar)
    except Exception:
        _SLOTS.release()
        return None
    future.add_done_callback(lambda _: _SLOTS.release())
    return future


def _events(kind, opts, states, sample):
    if kind in _health.CHECKS:
        return _health.events(kind, opts, states, sample.get("instance"))
    metric, unit, default = _METRICS[kind]
    threshold = opts.get("threshold", default)
    instance = opts["instance_name"]
    events = []
    for resource in opts.get("databases", ("instance",)):
        value = _metric_value(kind, sample.get(resource))
        incident, unavailable = states.get(resource, (False, False))
        if value is None:
            states[resource] = (incident, True)
            if unavailable:
                continue
            status = "unavailable"
        elif value >= threshold:
            states[resource] = (True, False)
            if incident:
                continue
            status = "incident"
        else:
            states[resource] = (False, False)
            if not (incident or unavailable) or not opts["emit_recovery"]:
                continue
            status = "recovery"
        events.append({"tag": f"{opts['tag']}/{instance}/{status}", "status": status,
                       "instance_name": instance, "resource": resource, "metric": metric,
                       "unit": unit, "threshold": threshold, "value": value})
    return events


def poll(kind, config, context, salt):
    """Only the minion thread accesses Salt objects or updates transition state."""
    try:
        opts = _options(kind, config)
    except ValueError:
        return []
    key = f"mssql.monitor:{kind}:{opts['_beacon_name']}:{opts['instance_name']}"
    entry = context.setdefault(key, {})
    if entry.get("policy") != opts:
        entry.clear()  # Never attribute an old in-flight read to a new filter.
        entry.update(policy=opts, states={})
    future = entry.get("future")
    events = []
    if future is not None:
        if not future.done():
            return []
        try:
            sample = future.result()
        except Exception:
            sample = {}
        events = _events(kind, opts, entry["states"], sample)
    elif "future" in entry:
        # A previous dispatch failed. Its outage may have been deferred to avoid
        # combining the completed sample and the next failed read in one poll.
        events = _events(kind, opts, entry["states"], {})
    entry["future"] = _submit(kind, opts, salt)
    if entry["future"] is None and not events:
        return _events(kind, opts, entry["states"], {})
    return events
