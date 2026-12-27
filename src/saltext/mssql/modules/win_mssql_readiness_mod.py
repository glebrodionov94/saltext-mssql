"""Read-only local Always On readiness checks."""

import math
import time
from contextlib import closing

from saltext.mssql.utils import _connection
from saltext.mssql.utils import _ha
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
    group, database, expected_role, instance_name="MSSQLSERVER", timeout=0, poll_interval=5
):
    """
    Check local WSFC database synchronization, never the partner's readiness.
    Return result and ready true only for the requested role and a healthy,
    connected, synchronized local database. No changes or failover.
    Specify PRIMARY or SECONDARY. Zero timeout checks once; otherwise wait
    up to 600 seconds, polling only SYNCHRONIZING every 1-60 seconds.
    The deadline includes login and reads; driver cancellation may be late.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_readiness.ag_database group=SalesAG database=Sales expected_role=SECONDARY
    """
    try:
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
            caps = _ha.capabilities(conn, "database")
            if caps["instance_name"].upper() != instance_name.upper():
                return _readiness.result("identity_mismatch", 0)
            while True:
                conn.timeout = _budget(deadline)
                attempts += 1
                row = _readiness.snapshot(conn, caps["major"], group, database)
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
        return _readiness.result(status, attempts)
    except TimeoutError:
        return _readiness.result("timeout", attempts)
    except Exception:
        return _readiness.result("read_failed", attempts)
