"""Read-only local Always On readiness checks."""

import math
import time
from contextlib import closing

from saltext.mssql.utils import _connection
from saltext.mssql.utils import _ha
from saltext.mssql.utils import _odbc
from saltext.mssql.utils import _readiness
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_readiness"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_readiness requires a Windows Minion"
    return __virtualname__


def _budget(deadline):
    if deadline is None:
        return 10
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return min(10, math.ceil(remaining))


def ag_database(
    group,
    database,
    expected_role,
    instance_name="MSSQLSERVER",
    timeout=0,
    poll_interval=5,
    include_evidence=False,
):
    """
    Check local WSFC database synchronization, never the partner's readiness.
    Return result and ready true only for the requested role and a healthy,
    connected, synchronized local database. No changes or failover.
    Set include_evidence=True to attach an observation to a successful
    result for offline ag_peers comparison. This exposes catalog names and IDs.
    Contradictory primary evidence fails with primary_mismatch. Zero attempts
    means no snapshot was attempted. Check hadr_disabled, hadr_unknown,
    unsupported and permission_denied separately from unexpected read_failed.
    Specify PRIMARY or SECONDARY. Zero timeout checks once; otherwise wait
    up to 600 seconds, polling only SYNCHRONIZING every 1-60 seconds.
    The deadline includes login and reads; driver cancellation may be late.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_readiness.ag_database group=SalesAG database=Sales expected_role=SECONDARY
    """
    try:
        if type(include_evidence) is not bool:
            raise ValueError
        _connection._local_server(instance_name)
        for name in (group, database):
            _ha.identifier(name)
            if not name.isprintable():
                raise ValueError
        role = _ha.choice(expected_role, ("PRIMARY", "SECONDARY"), "expected_role")
        _ha.number(timeout, "timeout", 0, 600)
        _ha.number(poll_interval, "poll_interval", 1, 60)
    except ValueError:
        return _readiness.result("invalid_input", 0)

    attempts = 0
    deadline = time.monotonic() + timeout if timeout else None
    pinned = None
    try:
        with closing(connect(instance_name, __pillar__, _budget(deadline), "master")) as conn:
            conn.timeout = _budget(deadline)
            caps = _ha.capability_row(conn, readiness=True)
            failure = _readiness.preflight(caps, instance_name)
            if failure:
                return _readiness.result(failure, 0)
            while True:
                conn.timeout = _budget(deadline)
                attempts += 1
                # Timestamp before the read so query latency counts against freshness.
                if include_evidence:
                    observed_at_ms = time.time_ns() // 1_000_000
                row = _readiness.snapshot(conn, caps["major"], group, database, include_evidence)
                status = _readiness.assess(row, caps, group, database, role, pinned)
                if deadline is None:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                if status != "synchronizing":
                    break
                pinned = _readiness.identity(row)
                time.sleep(min(remaining, poll_interval))
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError
        if include_evidence and status == "ready":
            return _readiness.evidence_report(row, caps, observed_at_ms, attempts)
        return _readiness.result(status, attempts)
    except TimeoutError:
        return _readiness.result("timeout", attempts)
    except _odbc.ODBCError as exc:
        status = "permission_denied" if exc.classification == "permission_denied" else "read_failed"
        return _readiness.result(status, attempts)
    except Exception:
        return _readiness.result("read_failed", attempts)


def ag_peers(group, database, primary, secondaries, observations, max_age=60):
    """
    Compare independent ag_database reports offline, without opening connections.
    Supply exact group and database names, the primary SQL Server name, a list
    of secondary server names and one full include_evidence=True result per
    expected server. Use trusted reports and synchronized clocks. max_age is
    an integer in seconds (1-600). Return result, ready and status. A ready
    result is a snapshot comparison, never permission to fail over.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_readiness.ag_peers group=SalesAG database=Sales primary=SQL01 secondaries='["SQL02"]' observations="$REPORTS"
    """
    status = _readiness.compare(
        group, database, primary, secondaries, observations, max_age, time.time_ns() // 1_000_000
    )
    ready = status == "ready"
    return {"result": ready, "ready": ready, "status": status}
